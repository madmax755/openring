"""settings.json: defaults, cached reads and atomic saves."""

import json
import threading
from dataclasses import dataclass
from typing import Any

from openring import config, storage

SETTINGS_DEFAULTS: dict[str, Any] = {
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
    "live_autostart": True,  # the dashboard starts a live view by itself
}


@dataclass
class _Cache:
    """settings.json as last read or written, and the mtime it had then."""

    settings: dict[str, Any] | None = None
    mtime: float | None = None


_cache = _Cache()


_settings_lock = threading.Lock()


# Keys from removed features. Dropped on load, and from the file at start-up
# (drop_obsolete_settings), so the Home Assistant token does not linger on disk.
OBSOLETE_SETTINGS = ("ha_url", "ha_token", "ha_entity_filter", "live_view_source")


def drop_obsolete_settings() -> None:
    """Rewrite settings.json without keys nothing reads any more."""
    try:
        stored = json.loads(config.SETTINGS_FILE.read_text())
    except (OSError, ValueError):
        return
    if isinstance(stored, dict) and any(key in stored for key in OBSOLETE_SETTINGS):
        # Written from the file itself, not the cache: the cache may still hold
        # the keys this removes.
        kept = {key: value for key, value in stored.items() if key not in OBSOLETE_SETTINGS}
        save_settings(kept)


def load_settings() -> dict[str, Any]:
    """Settings, cached until the file changes on disk.

    This is read on every HTTP request by the auth middleware and on every MQTT
    message, so the naive re-read was a synchronous file read and JSON parse per
    MJPEG frame request. The mtime check keeps an external edit of settings.json
    working.
    """
    try:
        mtime = config.SETTINGS_FILE.stat().st_mtime
    except OSError:
        return dict(SETTINGS_DEFAULTS)

    with _settings_lock:
        cached = _cache.settings
        if cached is None or mtime != _cache.mtime:
            try:
                stored = json.loads(config.SETTINGS_FILE.read_text())
            except (OSError, ValueError):  # gone since the stat, or not JSON
                return dict(SETTINGS_DEFAULTS)
            for key in OBSOLETE_SETTINGS:
                stored.pop(key, None)
            cached = {**SETTINGS_DEFAULTS, **stored}
            _cache.settings, _cache.mtime = cached, mtime
        # Copy: callers mutate what they get back before saving it again.
        return dict(cached)


def save_settings(data: dict[str, Any]) -> None:
    storage.atomic_write(config.SETTINGS_FILE, json.dumps(data, indent=2))
    with _settings_lock:
        _cache.settings = dict(data)
        try:
            _cache.mtime = config.SETTINGS_FILE.stat().st_mtime
        except OSError:
            _cache.mtime = None
