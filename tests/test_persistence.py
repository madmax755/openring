"""Event and snapshot persistence, and the recorder's failure handling."""

import json
from openring import alerts
from openring import config
from openring import event_store
from openring import storage


# ── Events ────────────────────────────────────────────────────────────────────


def test_events_survive_a_restart(app, mqtt_handler):
    """The feed was memory-only, so every container update emptied it."""
    mqtt_handler("ring/loc/camera/cam1/motion/state", "ON")
    storage.flush_pending_writes()  # what a clean shutdown does
    assert config.EVENTS_FILE.exists()

    event_store.events.clear()
    event_store.load_events()

    assert len(event_store.events) == 1
    assert event_store.events[0]["device_id"] == "cam1"


def test_the_stored_feed_is_capped(app, mqtt_handler):
    for i in range(event_store.MAX_EVENTS + 25):
        mqtt_handler(f"ring/loc/camera/cam{i}/motion/state", "ON")
    storage.flush_pending_writes()
    assert len(json.loads(config.EVENTS_FILE.read_text())) == event_store.MAX_EVENTS


def test_a_corrupt_event_file_is_ignored(app):
    config.EVENTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    config.EVENTS_FILE.write_text("{not json")
    event_store.load_events()
    assert event_store.events == []


def test_loading_events_without_a_file_is_harmless(app):
    event_store.load_events()
    assert event_store.events == []


# ── Snapshots ─────────────────────────────────────────────────────────────────


def test_snapshots_survive_a_restart(app, mqtt_handler):
    """Thumbnails 404'd after a restart until MQTT happened to republish."""
    jpeg = b"\xff\xd8\xff\xe0 image data"
    mqtt_handler("ring/loc/camera/cam1/snapshot/image", jpeg)
    storage.flush_pending_writes()

    event_store.snapshots.clear()
    event_store.load_snapshots()

    assert event_store.snapshots["cam1"] == jpeg


def test_a_newer_snapshot_replaces_the_stored_one(app, mqtt_handler):
    mqtt_handler("ring/loc/camera/cam1/snapshot/image", b"\xff\xd8old")
    mqtt_handler("ring/loc/camera/cam1/snapshot/image", b"\xff\xd8new")
    storage.flush_pending_writes()

    event_store.snapshots.clear()
    event_store.load_snapshots()

    assert event_store.snapshots["cam1"] == b"\xff\xd8new"


# ── Forgetting a device ───────────────────────────────────────────────────────


def test_disabling_a_camera_clears_its_state(app, mqtt_handler):
    mqtt_handler("ring/loc/camera/cam1/info/state", json.dumps({"batteryLevel": 10}))
    mqtt_handler("ring/loc/camera/cam1/snapshot/image", b"\xff\xd8jpeg")
    mqtt_handler("ring/loc/camera/cam1/status", "offline")
    storage.flush_pending_writes()
    assert (config.SNAPSHOT_DIR / "cam1.jpg").exists()
    assert "cam1" in event_store.device_states

    event_store.forget_device("cam1")

    assert "cam1" not in event_store.device_states
    assert "cam1" not in event_store.snapshots
    assert "cam1" not in alerts._device_availability
    assert "cam1" not in alerts._low_battery_notified
    assert not (config.SNAPSHOT_DIR / "cam1.jpg").exists()
