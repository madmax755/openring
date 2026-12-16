"""MQTT topic handling and the WebSocket broadcast it feeds."""

import asyncio
import json
from openring import alerts as alerts_mod
from openring import background
from openring import event_store
from openring import go2rtc
from openring import mqtt_bridge
from openring import push as push_mod
from openring import stream_holds
from openring import ws_hub


# ── Event topics ──────────────────────────────────────────────────────────────


def test_motion_event_is_recorded(app, mqtt_handler):
    mqtt_handler("ring/loc1/camera/abc123/motion/state", "ON")
    assert len(event_store.events) == 1
    event = event_store.events[0]
    assert event["kind"] == "motion"
    assert event["device_id"] == "abc123"
    assert event["location_id"] == "loc1"
    assert event["person_detected"] is False


def test_ding_event_is_recorded(app, mqtt_handler):
    mqtt_handler("ring/loc1/camera/abc123/ding/state", "ON")
    assert event_store.events[0]["kind"] == "ding"


def test_off_state_is_not_an_event(app, mqtt_handler):
    mqtt_handler("ring/loc1/camera/abc123/motion/state", "OFF")
    assert event_store.events == []


def test_person_detection_is_read_from_attributes(app, mqtt_handler):
    mqtt_handler("ring/loc1/camera/abc123/motion/attributes", json.dumps({"personDetected": True}))
    mqtt_handler("ring/loc1/camera/abc123/motion/state", "ON")
    assert event_store.events[0]["person_detected"] is True


def test_a_ding_is_never_marked_as_a_person(app, mqtt_handler):
    mqtt_handler("ring/loc1/camera/abc123/motion/attributes", json.dumps({"personDetected": True}))
    mqtt_handler("ring/loc1/camera/abc123/ding/state", "ON")
    assert event_store.events[0]["person_detected"] is False


def test_event_history_is_capped(app, mqtt_handler):
    for i in range(event_store.MAX_EVENTS + 20):
        mqtt_handler(f"ring/loc1/camera/cam{i}/motion/state", "ON")
    assert len(event_store.events) == event_store.MAX_EVENTS


def test_newest_event_is_first(app, mqtt_handler):
    mqtt_handler("ring/loc1/camera/first/motion/state", "ON")
    mqtt_handler("ring/loc1/camera/second/motion/state", "ON")
    assert event_store.events[0]["device_id"] == "second"


# ── Device state ──────────────────────────────────────────────────────────────


def test_info_state_populates_device_state(app, mqtt_handler):
    mqtt_handler(
        "ring/loc1/camera/abc123/info/state",
        json.dumps(
            {
                "batteryLevel": 82,
                "wirelessSignal": -55,
                "wirelessNetwork": "wifi",
                "firmwareStatus": "Up to Date",
            }
        ),
    )
    state = event_store.device_states["abc123"]
    assert state["battery_level"] == 82
    assert state["wifi_signal"] == -55
    assert state["type"] == "camera"


def test_cameras_are_discovered_from_info_alone(app, mqtt_handler):
    """Discovery used to run only on motion, so cameras never appeared idle."""
    mqtt_handler("ring/loc1/camera/abc123/info/state", json.dumps({"batteryLevel": 50}))
    assert go2rtc.go2rtc_streams() == {"camera_abc123": "abc123"}


def test_chimes_are_not_added_as_streams(app, mqtt_handler):
    mqtt_handler("ring/loc1/chime/ch1/info/state", json.dumps({"wirelessSignal": -40}))
    assert event_store.device_states["ch1"]["type"] == "chime"
    assert go2rtc.go2rtc_streams() == {}


def test_snapshot_payload_is_kept_as_bytes(app, mqtt_handler):
    """Decoding a JPEG as text would corrupt it."""
    jpeg = b"\xff\xd8\xff\xe0 not text \x00\x01"
    mqtt_handler("ring/loc1/camera/abc123/snapshot/image", jpeg)
    assert event_store.snapshots["abc123"] == jpeg


def test_availability_is_tracked(app, mqtt_handler):
    """ring-mqtt publishes availability to `${deviceTopic}/status` — five
    segments ending in "status". Matching "availability" over six segments
    meant the connection-lost alert never fired once."""
    mqtt_handler("ring/loc1/camera/abc123/status", "offline")
    assert alerts_mod._device_availability["abc123"] == "offline"


def test_going_offline_is_reported_once(app, mqtt_handler, monkeypatch):
    alerts = []
    # monkeypatch, not assignment: a plain assignment leaked the stub into
    # every later test of the run.
    monkeypatch.setattr(alerts_mod, "send_device_alert", lambda *a: alerts.append(a))
    monkeypatch.setattr(background, "schedule", lambda coro: None)
    mqtt_handler("ring/loc1/camera/abc123/status", "offline")
    mqtt_handler("ring/loc1/camera/abc123/status", "offline")
    assert alerts_mod._device_availability["abc123"] == "offline"
    assert alerts == [("offline", "abc123", "camera")]


def test_coming_back_online_is_tracked(app, mqtt_handler):
    mqtt_handler("ring/loc1/camera/abc123/status", "offline")
    mqtt_handler("ring/loc1/camera/abc123/status", "online")
    assert alerts_mod._device_availability["abc123"] == "online"


def _run_alerts(app, monkeypatch, deliver):
    """Run what the handler schedules, as the event loop would, one message
    at a time; returns the alert bodies pushed."""
    sent = []

    async def push(payload, endpoint=None):
        sent.append(payload["body"])
        return {"sent": 1, "failed": 0, "errors": []}

    monkeypatch.setattr(push_mod, "send_push", push)
    pending = []
    monkeypatch.setattr(background, "schedule", pending.append)

    def handle(topic, payload):
        deliver(topic, payload)
        for coro in pending:
            if coro.__name__ == "send_device_alert":
                asyncio.run(coro)
            else:
                coro.close()
        pending.clear()

    return handle, sent


def test_low_battery_alerts_only_once(app, mqtt_handler, monkeypatch):
    handle, sent = _run_alerts(app, monkeypatch, mqtt_handler)
    for _ in range(3):
        handle("ring/loc1/camera/abc123/info/state", json.dumps({"batteryLevel": 5}))
    assert alerts_mod._low_battery_notified == {"abc123"}
    assert sent == ["Battery at 5%"]


def test_low_battery_rearms_after_recovery(app, mqtt_handler, monkeypatch):
    handle, sent = _run_alerts(app, monkeypatch, mqtt_handler)
    handle("ring/loc1/camera/abc/info/state", json.dumps({"batteryLevel": 5}))
    handle("ring/loc1/camera/abc/info/state", json.dumps({"batteryLevel": 90}))
    assert alerts_mod._low_battery_notified == set()
    handle("ring/loc1/camera/abc/info/state", json.dumps({"batteryLevel": 4}))
    assert sent == ["Battery at 5%", "Battery at 4%"]


def test_malformed_payload_does_not_raise(app, mqtt_handler):
    mqtt_handler("ring/loc1/camera/abc123/info/state", "{not json")


# ── Broadcast ─────────────────────────────────────────────────────────────────


class FakeWS:
    def __init__(self, alive=True):
        self.alive, self.sent = alive, []

    async def send_json(self, message):
        if not self.alive:
            raise RuntimeError("closed")
        self.sent.append(message)


def test_broadcast_delivers_and_prunes(app):
    """`ws_clients -= dead` made the name function-local: UnboundLocalError
    on every call, swallowed by an unawaited future, so no live event ever
    reached a browser."""
    live, dead = FakeWS(), FakeWS(alive=False)
    ws_hub.ws_clients.update({live, dead})

    asyncio.run(ws_hub.broadcast({"type": "event", "data": {"id": "x"}}))

    assert live.sent == [{"type": "event", "data": {"id": "x"}}]
    assert ws_hub.ws_clients == {live}


def test_schedule_without_a_loop_is_safe(app):
    background.schedule(ws_hub.broadcast({"type": "noop"}))


def test_schedule_reports_failures(app, capsys):
    async def boom():
        raise ValueError("boom")

    async def drive():
        background._loop = asyncio.get_running_loop()
        background.schedule(boom())
        await asyncio.sleep(0.05)

    asyncio.run(drive())
    background._loop = None
    assert "Background task failed" in capsys.readouterr().out


def test_mqtt_keeps_retrying_when_the_broker_is_down_at_startup(app, monkeypatch):
    """A failed first connect used to skip loop_start(), so no events ever arrived."""
    import paho.mqtt.client as mqtt

    calls = []
    monkeypatch.setattr(
        mqtt.Client, "connect_async", lambda self, *a, **kw: calls.append("connect_async")
    )
    monkeypatch.setattr(
        mqtt.Client, "connect", lambda self, *a, **kw: (_ for _ in ()).throw(OSError("down"))
    )
    monkeypatch.setattr(mqtt.Client, "loop_start", lambda self: calls.append("loop_start"))

    mqtt_bridge.setup_mqtt()

    assert calls == ["connect_async", "loop_start"]


# ── Live stream progress ──────────────────────────────────────────────────────


def _status(mqtt_handler, device_id, status):
    mqtt_handler(f"ring/loc1/camera/{device_id}/stream/attributes", json.dumps({"status": status}))


def test_stream_status_changes_are_broadcast(app, mqtt_handler, monkeypatch):
    sent = []
    monkeypatch.setattr(ws_hub, "broadcast", lambda message: sent.append(message))
    monkeypatch.setattr(background, "schedule", lambda coro: None)

    for status in ("activating", "activating", "active", "inactive"):
        _status(mqtt_handler, "abc123", status)

    assert sent == [
        {"type": "stream_status", "device_id": "abc123", "status": "activating"},
        {"type": "stream_status", "device_id": "abc123", "status": "active"},
        {"type": "stream_status", "device_id": "abc123", "status": "inactive"},
    ]
    assert stream_holds._stream_statuses == {"abc123": "inactive"}


def test_malformed_stream_attributes_are_ignored(app, mqtt_handler):
    mqtt_handler("ring/loc1/camera/abc123/stream/attributes", "{not json")
    mqtt_handler("ring/loc1/camera/abc123/stream/attributes", json.dumps({"other": 1}))
    mqtt_handler("ring/loc1/camera/abc123/stream/attributes", json.dumps({"status": 5}))
    assert stream_holds._stream_statuses == {}


def test_stream_statuses_are_sent_to_new_browsers(app, mqtt_handler):
    from fastapi.testclient import TestClient

    _status(mqtt_handler, "abc123", "active")
    _status(mqtt_handler, "def456", "failed")
    with TestClient(app).websocket_connect("/ws/events") as ws:
        assert ws.receive_json()["type"] == "history"
        assert ws.receive_json() == {
            "type": "stream_statuses",
            "data": {"abc123": "active", "def456": "failed"},
        }
        assert ws.receive_json()["type"] == "device_states"


def test_stream_status_reaches_a_connected_browser(app, mqtt_handler):
    from fastapi.testclient import TestClient

    with TestClient(app).websocket_connect("/ws/events") as ws:
        for _ in range(3):
            ws.receive_json()
        background._loop = ws.portal.call(asyncio.get_running_loop)
        try:
            _status(mqtt_handler, "abc123", "activating")
            message = ws.receive_json()
        finally:
            background._loop = None
    assert message == {"type": "stream_status", "device_id": "abc123", "status": "activating"}


def test_forgetting_a_device_drops_its_stream_status(app, mqtt_handler):
    _status(mqtt_handler, "abc123", "active")
    event_store.forget_device("abc123")
    assert stream_holds._stream_statuses == {}
