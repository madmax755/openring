"""One doorbell visit is one event: motion and the ding that follows it merge."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest

from openring import (
    alert_rules,
    alerts,
    background,
    config,
    event_store,
    push,
    settings_store,
    storage,
    thumbnails,
    ws_hub,
)
from openring import visits as visits_mod

MOTION = "ring/loc/camera/cam/motion/state"
DING = "ring/loc/camera/cam/ding/state"


def backdate(event: dict, seconds: float) -> None:
    """Move an event's start (and its parts) into the past."""
    shift = timedelta(seconds=seconds)
    event["timestamp"] = (datetime.fromisoformat(event["timestamp"]) - shift).isoformat()
    event["parts"] = [
        {**p, "timestamp": (datetime.fromisoformat(p["timestamp"]) - shift).isoformat()}
        for p in event["parts"]
    ]


@pytest.fixture
def visits(app, mqtt_handler, monkeypatch):
    """Deliver MQTT messages and run what they schedule on one event loop.

    Returns (deliver, broadcasts, pushes, captures): broadcast messages, Web
    Push payloads, and the events whose thumbnail was captured.
    """
    loop = asyncio.new_event_loop()
    tasks: list[asyncio.Task] = []
    broadcasts, pushes, captures = [], [], []

    async def broadcast(message):
        broadcasts.append(json.loads(json.dumps(message)))

    async def send_push(payload, endpoint=None):
        pushes.append(payload)
        return {"sent": 1, "failed": 0, "errors": []}

    async def capture_thumbnail(event):
        captures.append(event["id"])
        return False

    monkeypatch.setattr(ws_hub, "broadcast", broadcast)
    monkeypatch.setattr(push, "send_push", send_push)
    monkeypatch.setattr(thumbnails, "capture_thumbnail", capture_thumbnail)
    monkeypatch.setattr(background, "schedule", lambda coro: tasks.append(loop.create_task(coro)))

    def deliver(topic, payload="ON"):
        mqtt_handler(topic, payload)
        while tasks:
            loop.run_until_complete(tasks.pop(0))

    yield deliver, broadcasts, pushes, captures
    loop.close()


# ── Merging ───────────────────────────────────────────────────────────────────


def test_motion_then_ding_is_one_event(app, visits):
    deliver, broadcasts, _, _ = visits
    deliver(MOTION)
    event_id = event_store.events[0]["id"]
    deliver(DING)

    assert len(event_store.events) == 1
    event = event_store.events[0]
    assert event["id"] == event_id, "the id stays: thumbnails, deep links and push tags use it"
    assert event["kind"] == "ding"
    assert event["kinds"] == ["motion", "ding"]
    assert [p["kind"] for p in event["parts"]] == ["motion", "ding"]
    assert event["timestamp"] == event["parts"][0]["timestamp"], "the visit starts with the motion"
    assert [m["type"] for m in broadcasts] == ["event", "event_update"]
    assert broadcasts[1]["data"]["kind"] == "ding"
    assert broadcasts[1]["escalated"] is True


def test_ding_then_motion_stays_a_ding(app, visits):
    deliver, broadcasts, _, _ = visits
    deliver(DING)
    deliver(MOTION)
    (event,) = event_store.events
    assert event["kind"] == "ding"
    assert event["kinds"] == ["ding", "motion"]
    assert broadcasts[-1] == {"type": "event_update", "data": event, "escalated": False}


def test_a_person_in_any_part_is_kept(app, visits, mqtt_handler):
    deliver, _, _, _ = visits
    mqtt_handler("ring/loc/camera/cam/motion/attributes", json.dumps({"personDetected": True}))
    deliver(MOTION)
    deliver(DING)
    (event,) = event_store.events
    assert event["kind"] == "ding"
    assert event["person_detected"] is True
    assert alert_rules.event_kind(event) == "ding", "a ding outranks a person"


def test_motion_that_finds_a_person_raises_the_event(app, visits, mqtt_handler):
    deliver, broadcasts, _, _ = visits
    deliver(MOTION)
    mqtt_handler("ring/loc/camera/cam/motion/attributes", json.dumps({"personDetected": True}))
    deliver(MOTION)
    (event,) = event_store.events
    assert alert_rules.event_kind(event) == "person"
    assert broadcasts[-1]["escalated"] is True


def test_visits_further_apart_than_the_window_are_separate(app, visits):
    deliver, _, _, _ = visits
    deliver(MOTION)
    backdate(event_store.events[0], config.EVENT_MERGE_WINDOW + 1)
    deliver(DING)
    assert [e["kind"] for e in event_store.events] == ["ding", "motion"]


def test_the_window_runs_from_the_start_not_the_latest_part(app, visits):
    """Continuous motion must not stretch one event forever."""
    deliver, _, _, _ = visits
    deliver(MOTION)
    backdate(event_store.events[0], config.EVENT_MERGE_WINDOW - 10)
    deliver(MOTION)  # merged: 50 s after the start
    assert len(event_store.events) == 1
    backdate(event_store.events[0], 20)
    deliver(MOTION)  # 70 s after the start, 20 s after the last part
    assert len(event_store.events) == 2


def test_other_cameras_are_never_merged(app, visits):
    deliver, _, _, _ = visits
    deliver(MOTION)
    deliver("ring/loc/camera/other/ding/state")
    assert [e["device_id"] for e in event_store.events] == ["other", "cam"]


def test_only_the_cameras_newest_event_takes_parts(app, visits):
    deliver, _, _, _ = visits
    deliver(MOTION)
    backdate(event_store.events[0], config.EVENT_MERGE_WINDOW + 5)
    deliver(MOTION)
    deliver(DING)
    assert [e["kind"] for e in event_store.events] == ["ding", "motion"]
    assert event_store.events[0]["kinds"] == ["motion", "ding"]


def test_merging_can_be_switched_off(app, visits, monkeypatch):
    monkeypatch.setattr(config, "EVENT_MERGE_WINDOW", 0)
    deliver, _, _, _ = visits
    deliver(MOTION)
    deliver(DING)
    assert len(event_store.events) == 2


def test_an_event_stored_before_parts_existed_can_be_merged(app, visits):
    deliver, _, _, _ = visits
    started = datetime.now(UTC).isoformat()
    event_store.events.append(
        {
            "id": "old",
            "device_id": "cam",
            "location_id": "loc",
            "kind": "motion",
            "timestamp": started,
            "person_detected": False,
            "thumbnail": False,
        }
    )
    deliver(DING)
    (event,) = event_store.events
    assert event["id"] == "old"
    assert event["kind"] == "ding"
    assert event["parts"] == [
        {"kind": "motion", "timestamp": started, "person_detected": False},
        {"kind": "ding", "timestamp": event["parts"][1]["timestamp"], "person_detected": False},
    ]


def test_parts_are_bounded(app, visits):
    deliver, _, _, _ = visits
    for _ in range(visits_mod.MAX_EVENT_PARTS + 10):
        deliver(MOTION)
    deliver(DING)
    (event,) = event_store.events
    assert len(event["parts"]) == visits_mod.MAX_EVENT_PARTS
    assert event["kind"] == "ding"
    assert event["kinds"] == ["motion", "ding"]


def test_a_merged_event_is_persisted(app, visits):
    deliver, _, _, _ = visits
    deliver(MOTION)
    deliver(DING)
    storage.flush_pending_writes()
    event_store.events.clear()
    event_store.load_events()
    (event,) = event_store.events
    assert event["kind"] == "ding"
    assert event["kinds"] == ["motion", "ding"]


def test_a_merged_event_reaches_a_connected_browser(app, mqtt_handler, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(alerts, "process_event", lambda *a, **k: asyncio.sleep(0))
    with TestClient(app).websocket_connect("/ws/events") as ws:
        for _ in range(2):  # history, device_states
            ws.receive_json()
        background.loop = ws.portal.call(asyncio.get_running_loop)
        try:
            mqtt_handler(MOTION, "ON")
            first = ws.receive_json()
            mqtt_handler(DING, "ON")
            update = ws.receive_json()
        finally:
            background.loop = None
    assert first["type"] == "event"
    assert first["data"]["kind"] == "motion"
    assert update["type"] == "event_update"
    assert update["escalated"] is True
    assert update["data"]["id"] == first["data"]["id"]
    assert update["data"]["kind"] == "ding"


# ── Alerts ────────────────────────────────────────────────────────────────────


def test_motion_then_ding_alerts_twice_with_one_tag(app, visits):
    deliver, _, pushes, captures = visits
    deliver(MOTION)
    deliver(DING)
    event_id = event_store.events[0]["id"]
    assert [(p["kind"], p["tag"], p["renotify"]) for p in pushes] == [
        ("motion", f"event-{event_id}", True),
        ("ding", f"event-{event_id}", True),
    ]
    assert pushes[1]["body"] == "Someone rang the doorbell"
    assert pushes[1]["require_interaction"] is True
    assert captures == [event_id], "the visit's picture is taken once"


def test_ding_then_motion_alerts_once(app, visits):
    deliver, _, pushes, _ = visits
    deliver(DING)
    deliver(MOTION)
    assert [p["kind"] for p in pushes] == ["ding"]


def test_more_motion_in_a_visit_does_not_alert_again_even_without_a_cooldown(app, visits):
    settings_store.save_settings({**settings_store.load_settings(), "notify_motion_cooldown": 0})
    deliver, _, pushes, _ = visits
    deliver(MOTION)
    deliver(MOTION)
    deliver(MOTION)
    assert [p["kind"] for p in pushes] == ["motion"]


def test_a_second_ring_in_the_same_visit_does_not_alert_again(app, visits):
    deliver, _, pushes, _ = visits
    deliver(MOTION)
    deliver(DING)
    deliver(DING)
    deliver(MOTION)
    assert [p["kind"] for p in pushes] == ["motion", "ding"]


def test_separate_visits_alert_separately(app, visits):
    deliver, _, pushes, _ = visits
    deliver(DING)
    backdate(event_store.events[0], config.EVENT_MERGE_WINDOW + 1)
    deliver(DING)
    assert len(pushes) == 2
    assert pushes[0]["tag"] != pushes[1]["tag"]


def test_the_ding_alerts_even_when_the_motion_did_not(app, visits):
    """Motion alerts off (or in cooldown) must not swallow the ring."""
    settings_store.save_settings({**settings_store.load_settings(), "notify_on_motion": False})
    deliver, _, pushes, _ = visits
    deliver(MOTION)
    deliver(DING)
    assert [p["kind"] for p in pushes] == ["ding"]


def test_the_cooldown_still_applies_to_a_person_found_later(app, visits, mqtt_handler):
    """motion → person in one visit: the motion alert started the cooldown."""
    deliver, _, pushes, _ = visits
    deliver(MOTION)
    mqtt_handler("ring/loc/camera/cam/motion/attributes", json.dumps({"personDetected": True}))
    deliver(MOTION)
    assert [p["kind"] for p in pushes] == ["motion"]


def test_a_merged_ding_carries_the_picture_the_visit_already_has(app, visits):
    deliver, _, pushes, captures = visits
    deliver(MOTION)
    event = event_store.events[0]
    event["thumbnail"] = True
    event["thumbnail_url"] = thumbnails.thumbnail_url(event["id"])
    deliver(DING)
    assert pushes[-1]["kind"] == "ding"
    assert pushes[-1]["image"] == event["thumbnail_url"]
    assert pushes[-1]["renotify"] is True
    assert len(captures) == 1


def test_a_ding_during_the_motions_picture_updates_once(app, mqtt_handler, monkeypatch):
    """The picture lands after both alerts: one silent update, with the ding's text."""
    pushes = []

    async def send_push(payload, endpoint=None):
        pushes.append(payload)
        return {"sent": 1, "failed": 0, "errors": []}

    async def broadcast(message):
        pass

    async def run():
        picture = asyncio.Event()

        async def capture_thumbnail(event):
            await picture.wait()
            event["thumbnail"] = True
            event["thumbnail_url"] = thumbnails.thumbnail_url(event["id"])
            return True

        tasks = []
        monkeypatch.setattr(push, "send_push", send_push)
        monkeypatch.setattr(ws_hub, "broadcast", broadcast)
        monkeypatch.setattr(thumbnails, "capture_thumbnail", capture_thumbnail)
        monkeypatch.setattr(
            background, "schedule", lambda coro: tasks.append(asyncio.create_task(coro))
        )
        mqtt_handler(MOTION, "ON")
        await asyncio.sleep(0.01)
        mqtt_handler(DING, "ON")
        await asyncio.sleep(0.01)
        picture.set()
        await asyncio.gather(*tasks)

    asyncio.run(run())
    assert [(p["kind"], p["renotify"], bool(p["image"])) for p in pushes] == [
        ("motion", True, False),
        ("ding", True, False),
        ("ding", False, True),
    ]
    assert alerts.active_alerts == {}
    assert alerts.thumb_tasks == {}
