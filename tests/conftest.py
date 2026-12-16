"""Shared fixtures.

The webapp's modules read their configuration into `openring.config` at import
time, so tests redirect those settings at runtime rather than relying on the
environment. Module state is reset around every test.
"""

import json
import sys
from pathlib import Path

import paho.mqtt.client as mqtt
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "recorder"))

from openring import (  # noqa: E402 - needs the sys.path entries above
    alert_rules,
    alerts,
    background,
    config,
    discovery,
    event_store,
    go2rtc,
    httpclient,
    mjpeg,
    mqtt_bridge,
    push,
    ring_auth,
    security,
    settings_store,
    storage,
    stream_holds,
    thumbnails,
    webrtc,
    ws_hub,
)
from openring.app import app as fastapi_app  # noqa: E402
from openring.routes import stream as stream_routes  # noqa: E402

# Containers emptied before every test.
_CLEARED = [
    event_store.events,
    event_store.device_states,
    event_store.snapshots,
    event_store.motion_attrs,
    event_store._snapshot_etags,
    ws_hub.ws_clients,
    security.app_sessions,
    security._login_attempts,
    ring_auth.pending_auth,
    discovery._discovered_devices,
    alerts._low_battery_notified,
    alerts._device_availability,
    thumbnails._snapshot_times,
    thumbnails._frame_errors_logged,
    alert_rules._last_motion_alert,
    stream_routes._script_cache,
    mjpeg._mjpeg_viewers,
    stream_holds._stream_statuses,
    stream_holds._holds,
]

# Lazily created values reset to "not yet created".
_UNSET = [
    (settings_store, "_settings_cache"),
    (settings_store, "_settings_mtime"),
    (background, "_loop"),
    (thumbnails, "_secret"),
    (push, "_vapid"),
    (push, "_push_subs"),
    (go2rtc, "_go2rtc_cache"),
    (go2rtc, "_go2rtc_runtime"),
    (go2rtc, "_credentials_synced"),
    (go2rtc, "_credentials_task"),
    (go2rtc, "_go2rtc_runtime_task"),
    (httpclient, "_http_client"),
    (webrtc, "_webrtc_unresolved"),
]


@pytest.fixture
def app(tmp_path, monkeypatch):
    """The FastAPI app, with every path pointed at a scratch directory."""
    paths = {
        "GO2RTC_CONFIG": tmp_path / "config" / "go2rtc.yaml",
        "RING_MQTT_CONFIG": tmp_path / "ring" / "config.json",
        "RING_MQTT_STATE": tmp_path / "ring" / "ring-state.json",
        "SETTINGS_FILE": tmp_path / "webapp" / "settings.json",
        "VIDEO_PATH": tmp_path / "videos",
        "EVENTS_FILE": tmp_path / "webapp" / "events.json",
        "SNAPSHOT_DIR": tmp_path / "webapp" / "snapshots",
        "SESSIONS_FILE": tmp_path / "webapp" / "sessions.json",
        "THUMB_DIR": tmp_path / "webapp" / "thumbnails",
        "SECRET_FILE": tmp_path / "webapp" / "secret.key",
        "VAPID_FILE": tmp_path / "webapp" / "vapid.json",
        "PUSH_FILE": tmp_path / "webapp" / "push_subscriptions.json",
    }
    for name, path in paths.items():
        monkeypatch.setattr(config, name, path)
    monkeypatch.setattr(config, "RTSP_USER", "")
    monkeypatch.setattr(config, "RTSP_PASS", "")

    # Never touch the network or a real go2rtc from a test.
    monkeypatch.setattr(go2rtc, "_go2rtc_put_stream", lambda name, src: True)
    monkeypatch.setattr(go2rtc, "_go2rtc_delete_stream", lambda name: True)

    for container in _CLEARED:
        container.clear()
    for module, name in _UNSET:
        monkeypatch.setattr(module, name, None)
    # Events and snapshots reach the disk a moment after they arrive. Nothing
    # queued by one test may be written into the next one's directory.
    storage._writer.discard()

    yield fastapi_app

    storage._writer.discard()


@pytest.fixture
def ring_config(app):
    """Writes ring-mqtt's config.json, creating the directory."""

    def write(**values):
        config.RING_MQTT_CONFIG.parent.mkdir(parents=True, exist_ok=True)
        config.RING_MQTT_CONFIG.write_text(json.dumps(values))

    return write


@pytest.fixture
def mqtt_handler(app, monkeypatch):
    """The on_message callback from setup_mqtt, without a broker connection."""

    def refuse(self, *a, **kw):
        raise OSError("no broker in tests")

    monkeypatch.setattr(mqtt.Client, "connect", refuse)
    monkeypatch.setattr(mqtt.Client, "connect_async", refuse)
    monkeypatch.setattr(mqtt.Client, "loop_start", lambda self: None)
    client = mqtt_bridge.setup_mqtt()

    class Msg:
        def __init__(self, topic, payload):
            self.topic = topic
            self.payload = payload if isinstance(payload, bytes) else payload.encode()

    def deliver(topic, payload):
        client.on_message(client, None, Msg(topic, payload))

    return deliver
