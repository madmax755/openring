"""Visitor matching, label lifetime and saved reply rules."""

import asyncio
import math
import stat
import time
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from openring import (
    alerts,
    config,
    event_store,
    faces,
    recognition,
    recordings,
    replies,
    settings_store,
    storage,
    talk,
    thumbnails,
    ws_hub,
)


def vector(x: float) -> list[float]:
    return [x, math.sqrt(1 - x * x), *([0.0] * 126)]


BEN = vector(1)
OTHER = vector(0)


@pytest.fixture
def client(app, monkeypatch):
    monkeypatch.setattr(recognition, "_last_reply", {})
    monkeypatch.setattr(recognition, "SAMPLE_GAP", 0)
    monkeypatch.setattr(alerts, "alert_due", lambda event: False)
    monkeypatch.setattr(faces, "embeddings", lambda data: [BEN])
    return TestClient(app)


def enroll(client):
    assert client.post("/api/faces/recognition", json={"enabled": True}).is_success
    response = client.post("/api/faces", headers={"X-Face-Name": "Ben"}, content=b"photo")
    assert response.is_success
    return response.json()["people"][0]["id"]


def link_reply(client, ident, **options):
    clip = replies.create_reply("Hello", b"\x1a\x45\xdf\xa3test", "audio/webm", 3000)
    rule = {"reply_id": clip["id"], **options}
    res = client.patch(f"/api/faces/{ident}", json={"name": "Ben", "rule": rule})
    assert res.is_success
    return clip["id"]


def visit(kind="motion", device="front"):
    stamp = datetime.now(UTC).isoformat()
    event = {
        "id": f"visit-{len(event_store.events)}",
        "device_id": device,
        "timestamp": stamp,
        "kind": kind,
        "thumbnail": False,
    }
    event_store.events.insert(0, event)
    return event


def snapshot(payload=b"picture", device="front"):
    event_store.snapshots[device] = payload
    thumbnails.snapshot_times[device] = time.time()
    settings_store.save_settings({"record_ding": False, "record_motion": False})


def test_private_enrollment_and_management(client):
    assert client.get("/api/faces").json() == {"enabled": False, "people": []}
    ident = enroll(client)
    path = config.SETTINGS_FILE.parent / "faces.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert b"photo" not in path.read_bytes()
    assert "samples" not in client.get("/api/faces").text
    assert "faces" not in client.get("/api/settings").text
    assert (
        client.post("/api/faces", content=b"x", headers={"X-Face-Name": "Sam"}).status_code == 409
    )
    added = client.post(f"/api/faces/{ident}/photos", content=b"another").json()
    assert added["people"][0]["photo_count"] == 2
    assert faces.match(BEN, faces.load())
    with client.websocket_connect("/ws/events") as ws:
        assert ws.receive_json()["face_names"] == {ident: "Ben"}
        assert ws.receive_json()["type"] == "device_states"
        assert client.patch(f"/api/faces/{ident}", json={"name": "Alex", "rule": None}).is_success
        assert ws.receive_json() == {"type": "face_names", "data": {ident: "Alex"}}
        assert client.delete(f"/api/faces/{ident}").is_success
        assert ws.receive_json() == {"type": "face_names", "data": {}}
    assert not faces.load().people


def test_face_routes_follow_dashboard_auth(client):
    settings_store.save_settings({"app_password_hash": "set"})
    assert client.get("/api/faces").status_code == 401
    assert client.post("/api/faces/recognition", json={"enabled": True}).status_code == 401


def test_invalid_photo(app):
    response = TestClient(app).post("/api/faces", headers={"X-Face-Name": "Ben"}, content=b"broken")
    assert response.status_code == 400
    assert not faces.load().people


@pytest.mark.parametrize("vectors", [[], [BEN, OTHER]])
def test_exactly_one_face_and_limited_upload(client, monkeypatch, vectors):
    monkeypatch.setattr(faces, "embeddings", lambda data: vectors)
    headers = {"X-Face-Name": "Ben"}
    assert client.post("/api/faces", headers=headers, content=b"photo").status_code == 400
    monkeypatch.setattr(faces, "MAX_PHOTO_BYTES", 3)
    assert client.post("/api/faces", headers=headers, content=b"photo").status_code == 413
    assert not faces.load().people


def test_rejects_uncertain_matches_and_bad_rule(client):
    ident = enroll(client)
    assert faces.match(vector(0.4), faces.load()) is None
    library = faces.load()
    library.people.append(faces.Person(name="Someone", samples=[vector(0.95)]))
    assert faces.match(BEN, library) is None
    assert (
        client.patch(
            f"/api/faces/{ident}", json={"name": "Ben", "rule": {"reply_id": "a" * 32}}
        ).status_code
        == 404
    )
    assert faces.load().person(ident).rule is None


def test_off_empty_or_hidden_skips_sampling(client, monkeypatch):
    extra = AsyncMock()
    monkeypatch.setattr(thumbnails, "additional_frame", extra)
    snapshot()
    asyncio.run(alerts.process_event(visit()))
    enroll(client)
    settings_store.save_settings({"disabled_cameras": ["front"]})
    asyncio.run(alerts.process_event(visit()))
    client.post("/api/faces/recognition", json={"enabled": False})
    snapshot()
    asyncio.run(alerts.process_event(visit()))
    extra.assert_not_awaited()


def test_samples_spaced_frames_and_labels_clip_after_restart(client, monkeypatch):
    ident = enroll(client)
    event = visit("ding")
    frame = AsyncMock(side_effect=[b"first", b"second"])
    monkeypatch.setattr(thumbnails, "fetch_frame", frame)
    monkeypatch.setattr(thumbnails, "_stream_name_for", lambda d: "front_door")
    event_store.stream_statuses["front"] = "active"
    monkeypatch.setattr(recognition, "SAMPLE_GAP", 0.03)
    seen = []

    def inspect(data):
        seen.append((data, time.monotonic()))
        return [BEN] if data == b"second" else []

    monkeypatch.setattr(faces, "embeddings", inspect)
    broadcast = AsyncMock()
    monkeypatch.setattr(ws_hub, "broadcast", broadcast)
    asyncio.run(alerts.process_event(event))
    assert [data for data, _ in seen] == [b"first", b"second"]
    assert seen[1][1] - seen[0][1] >= 0.02
    assert event["face_ids"] == [ident]
    assert event["kind"] == "ding"
    assert thumbnails.thumb_path(event["id"]).read_bytes() == b"first"
    broadcast.assert_awaited_with({"type": "event_update", "data": event})
    storage.flush_pending_writes()
    event_store.events.clear()
    event_store.load_events()
    assert event_store.events[0]["face_ids"] == [ident]
    event_store.events.clear()
    filename = (
        datetime.fromisoformat(event["timestamp"]).astimezone().strftime("%Y%m%d_%H%M%S_ding.mp4")
    )
    for device in ("front", "back"):
        folder = config.VIDEO_PATH / device
        folder.mkdir(parents=True)
        (folder / filename).touch()
    clips = {clip["device_id"]: clip for clip in recordings.list_recordings()}
    assert clips["front"]["face_ids"] == [ident]
    assert "face_ids" not in clips["back"]
    assert client.delete(f"/api/faces/{ident}").is_success
    assert all("face_ids" not in clip for clip in recordings.list_recordings())


def test_motion_reply_no_extra_wake_and_no_replay_on_merged_ring(client, monkeypatch):
    ident = enroll(client)
    reply = link_reply(client, ident)
    snapshot()
    play = AsyncMock(return_value=True)
    frame = AsyncMock()
    monkeypatch.setattr(talk, "play_saved_reply", play)
    monkeypatch.setattr(thumbnails, "fetch_frame", frame)
    event = visit()
    asyncio.run(alerts.process_event(event))
    assert event["auto_reply"] == "sent"
    event["kind"] = "ding"
    asyncio.run(alerts.process_event(event, merged=True))
    asyncio.run(alerts.process_event(visit("ding")))
    play.assert_awaited_once_with("front", reply + ".webm")
    frame.assert_not_awaited()
    assert client.delete(f"/api/replies/{reply}").is_success
    assert faces.load().person(ident).rule is None


def test_ring_only_rule_for_one_camera(client, monkeypatch):
    config.GO2RTC_CONFIG.parent.mkdir(parents=True)
    config.GO2RTC_CONFIG.write_text("streams:\n  door: rtsp://ring-mqtt:8554/front_live\n")
    ident = enroll(client)
    link_reply(client, ident, ring_only=True, device_id="front")
    play = AsyncMock(return_value=False)
    monkeypatch.setattr(talk, "play_saved_reply", play)
    snapshot(device="back")
    asyncio.run(alerts.process_event(visit("ding", "back")))
    snapshot()
    event = visit()
    asyncio.run(alerts.process_event(event))
    play.assert_not_awaited()
    event["kind"] = "ding"
    asyncio.run(alerts.process_event(event, merged=True))
    play.assert_awaited_once()
    assert event["auto_reply"] == "unavailable"


@pytest.mark.parametrize("vectors", [[vector(0.49)], [BEN, OTHER], [OTHER]])
def test_group_weak_and_unknown_do_not_play(client, monkeypatch, vectors):
    ident = enroll(client)
    link_reply(client, ident)
    snapshot()
    play = AsyncMock()
    monkeypatch.setattr(talk, "play_saved_reply", play)
    monkeypatch.setattr(faces, "embeddings", lambda data: vectors)
    event = visit()
    asyncio.run(alerts.process_event(event))
    play.assert_not_awaited()
    assert event["face_detected"]
    assert event["face_ids"] == ([] if vectors == [OTHER] else [ident])
    assert not event.get("auto_reply")


def test_change_while_waiting_cancels_automation(client, monkeypatch):
    ident = enroll(client)
    link_reply(client, ident)
    snapshot()
    play = AsyncMock()
    monkeypatch.setattr(talk, "play_saved_reply", play)

    async def disable(device_id, since, *, wait_for_ring):
        await asyncio.to_thread(faces.modify, lambda library: setattr(library, "enabled", False))

    monkeypatch.setattr(thumbnails, "additional_frame", disable)
    event = visit()
    asyncio.run(alerts.process_event(event))
    assert not event.get("face_ids")
    play.assert_not_awaited()


def test_ring_wakes_after_unrecorded_motion(client, monkeypatch):
    ident = enroll(client)
    config.GO2RTC_CONFIG.parent.mkdir(parents=True)
    config.GO2RTC_CONFIG.write_text("streams:\n  door: rtsp://ring-mqtt:8554/front_live\n")
    settings_store.save_settings({"record_motion": False, "record_ding": True})
    monkeypatch.setattr(thumbnails, "THUMB_SNAPSHOT_WAIT", 0)
    monkeypatch.setattr(thumbnails, "THUMB_POLL", 0.01)
    monkeypatch.setattr(config, "STREAM_WAKE_TIMEOUT", 0.5)
    frame = AsyncMock(return_value=b"visitor")
    monkeypatch.setattr(thumbnails, "fetch_frame", frame)
    event = visit()

    async def run():
        await alerts.process_event(event)
        frame.assert_not_awaited()
        event["kind"] = "ding"
        asyncio.get_running_loop().call_later(
            0.03, event_store.stream_statuses.update, {"front": "active"}
        )
        await alerts.process_event(event, merged=True)

    asyncio.run(run())
    frame.assert_awaited_once_with("door")
    assert event["face_ids"] == [ident]


def test_second_frame_conflict_prevents_automatic_reply(client, monkeypatch):
    ident = enroll(client)
    link_reply(client, ident)
    snapshot()
    play = AsyncMock()
    extra = AsyncMock(return_value=b"different")
    monkeypatch.setattr(talk, "play_saved_reply", play)
    monkeypatch.setattr(thumbnails, "additional_frame", extra)
    monkeypatch.setattr(
        faces, "embeddings", lambda data: [OTHER] if data == b"different" else [BEN]
    )
    event = visit()
    asyncio.run(alerts.process_event(event))
    event["kind"] = "ding"
    asyncio.run(alerts.process_event(event, merged=True))
    assert event["face_ids"] == [ident]
    play.assert_not_awaited()
    extra.assert_awaited_once()


def test_playback_failure_keeps_match_and_does_not_retry(client, monkeypatch):
    ident = enroll(client)
    link_reply(client, ident)
    snapshot()
    play = AsyncMock(side_effect=talk.TalkError("failed"))
    monkeypatch.setattr(talk, "play_saved_reply", play)
    event = visit()
    asyncio.run(alerts.process_event(event))
    event["kind"] = "ding"
    asyncio.run(alerts.process_event(event, merged=True))
    assert event["face_ids"] == [ident]
    assert event["auto_reply"] == "failed"
    play.assert_awaited_once()
