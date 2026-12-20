"""Shared fixtures.

The webapp's modules read their configuration into `openring.config` at import
time, so tests redirect those settings at runtime rather than relying on the
environment. Module state is reset around every test.
"""

import fcntl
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
    mqtt_bridge,
    push,
    ring_auth,
    security,
    settings_store,
    storage,
    thumbnails,
    webrtc,
    ws_hub,
)
from openring.app import app as fastapi_app  # noqa: E402

# Containers emptied before every test.
_CLEARED = [
    event_store.events,
    event_store.device_states,
    event_store.snapshots,
    event_store.motion_attrs,
    event_store._snapshot_etags,
    ws_hub.ws_clients,
    security.app_sessions,
    security.login_attempts,
    ring_auth.pending_auth,
    discovery.discovered_devices,
    alerts.low_battery_notified,
    alerts.device_availability,
    thumbnails.snapshot_times,
    thumbnails._frame_errors_logged,
    alert_rules._last_motion_alert,
    alerts.alert_rank,
    alerts.active_alerts,
    alerts.thumb_tasks,
    event_store.stream_statuses,
]

# Lazily created values reset to "not yet created".
_UNSET = [
    (settings_store._cache, "settings"),
    (settings_store._cache, "mtime"),
    (background, "loop"),
    (thumbnails._state, "secret"),
    (push._state, "vapid"),
    (push._state, "subs"),
    (go2rtc.state, "config_cache"),
    (go2rtc.state, "runtime_cache"),
    (go2rtc.state, "credentials_synced"),
    (go2rtc.state, "credentials_task"),
    (go2rtc.state, "runtime_task"),
    (httpclient._state, "client"),
    (webrtc.state, "unresolved_hosts"),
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
        "REPLIES_DIR": tmp_path / "webapp" / "replies",
    }
    for name, path in paths.items():
        monkeypatch.setattr(config, name, path)
    monkeypatch.setattr(config, "RTSP_USER", "")
    monkeypatch.setattr(config, "RTSP_PASS", "")

    # Never touch the network or a real go2rtc from a test.
    monkeypatch.setattr(go2rtc, "put_stream", lambda name, src: True)
    monkeypatch.setattr(go2rtc, "delete_stream", lambda name: True)

    for container in _CLEARED:
        container.clear()
    for module, name in _UNSET:
        monkeypatch.setattr(module, name, None)
    # Events and snapshots reach the disk a moment after they arrive. Nothing
    # queued by one test may be written into the next one's directory.
    storage.writer.discard()

    yield fastapi_app

    storage.writer.discard()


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

    on_message = client.on_message
    assert on_message is not None

    def deliver(topic, payload):
        on_message(client, None, Msg(topic, payload))

    return deliver


@pytest.fixture
def nfs_locks(monkeypatch):
    """Enforce the NFS exclusive lock requirement on local test files."""
    flock = fcntl.flock

    def lock(file, operation):
        if operation & fcntl.LOCK_EX and not file.writable():
            raise OSError("NFS requires write access for exclusive locks")
        return flock(file, operation)

    monkeypatch.setattr(fcntl, "flock", lock)
