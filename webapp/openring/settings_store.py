"""settings.json: defaults, cached reads and atomic saves."""

import json
import threading
from openring import config, storage

SETTINGS_DEFAULTS: dict = {
    "record_motion": True,
    "record_ding": True,
    "record_duration": 60,
    "retention_days": 30,
    "notify_url": "",
    "notify_on_motion": True,
    "notify_on_ding": True,
    "notify_on_low_battery": True,
    "low_battery_threshold": 20,
    "notify_on_connection_lost": True,
    "app_password_hash": "",
    "setup_complete": False,
    "camera_names": {},  # device_id → friendly name
    "disabled_cameras": [],  # device_ids the user chose not to show
    "notify_on_person": True,  # person alerts even with motion alerts off
    "notify_motion_cooldown": 5,  # minutes per camera between motion alerts
    "quiet_hours_enabled": False,
    "quiet_hours_start": "22:00",  # local time, may wrap midnight
    "quiet_hours_end": "07:00",
    "quiet_hours_tz": "",  # IANA zone of the times above; "" = server's
    "quiet_hours_allow_ding": True,
    "notify_muted_cameras": [],  # device_ids that never alert
    "notify_snooze_until": 0,  # unix seconds; nothing alerts before then
    "dashboard_url": "",  # public address, for links in ntfy/Gotify
}


_settings_cache: dict | None = None


_settings_mtime: float | None = None


_settings_lock = threading.Lock()


# Keys from removed features. Dropped on load, so the next save no longer
# writes them (the Home Assistant token in particular) back to disk.
OBSOLETE_SETTINGS = ("ha_url", "ha_token", "ha_entity_filter")


def load_settings() -> dict:
    """Settings, cached until the file changes on disk.

    This is read on every HTTP request by the auth middleware and on every MQTT
    message, so the naive re-read was a synchronous file read and JSON parse per
    MJPEG frame request. The mtime check keeps an external edit of settings.json
    working.
    """
    global _settings_cache, _settings_mtime
    try:
        mtime = config.SETTINGS_FILE.stat().st_mtime
    except OSError:
        return dict(SETTINGS_DEFAULTS)

    with _settings_lock:
        if _settings_cache is None or mtime != _settings_mtime:
            try:
                stored = json.loads(config.SETTINGS_FILE.read_text())
            except Exception:
                return dict(SETTINGS_DEFAULTS)
            for key in OBSOLETE_SETTINGS:
                stored.pop(key, None)
            _settings_cache = {**SETTINGS_DEFAULTS, **stored}
            _settings_mtime = mtime
        # Copy: callers mutate what they get back before saving it again.
        return dict(_settings_cache)


def save_settings(data: dict) -> None:
    global _settings_cache, _settings_mtime
    storage._atomic_write(config.SETTINGS_FILE, json.dumps(data, indent=2))
    with _settings_lock:
        _settings_cache = dict(data)
        try:
            _settings_mtime = config.SETTINGS_FILE.stat().st_mtime
        except OSError:
            _settings_mtime = None
