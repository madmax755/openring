"""Settings and notification snooze."""

import time
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pydantic import BaseModel, Field

from openring import alert_rules, routing, settings_store

router = routing.router()


class SettingsRequest(BaseModel):
    record_motion: bool = True
    record_ding: bool = True
    record_duration: int = 60
    retention_days: int = 30
    notify_url: str = ""
    notify_on_motion: bool = True
    notify_on_ding: bool = True
    notify_on_low_battery: bool = True
    low_battery_threshold: int = 20
    notify_on_connection_lost: bool = True
    # Notification rules. Optional: a client that does not know them (or an
    # older UI) leaves them unchanged.
    notify_on_person: bool | None = None
    notify_motion_cooldown: int | None = None
    quiet_hours_enabled: bool | None = None
    quiet_hours_start: str | None = Field(None, pattern=alert_rules.HHMM.pattern)
    quiet_hours_end: str | None = Field(None, pattern=alert_rules.HHMM.pattern)
    quiet_hours_allow_ding: bool | None = None
    quiet_hours_tz: str | None = Field(None, max_length=64)
    notify_muted_cameras: list[str] | None = None
    notify_snooze_until: int | None = None
    dashboard_url: str | None = None
    # Live view. Optional like the rules above.
    live_autostart: bool | None = None


class SnoozeRequest(BaseModel):
    minutes: int


@router.get("/api/settings")
async def get_settings() -> dict[str, Any]:
    s = settings_store.load_settings()
    return {
        "record_motion": s.get("record_motion", True),
        "record_ding": s.get("record_ding", True),
        "record_duration": s.get("record_duration", 60),
        "retention_days": s.get("retention_days", 30),
        "notify_url": s.get("notify_url", ""),
        "notify_on_motion": s.get("notify_on_motion", True),
        "notify_on_ding": s.get("notify_on_ding", True),
        "notify_on_low_battery": s.get("notify_on_low_battery", True),
        "low_battery_threshold": s.get("low_battery_threshold", 20),
        "notify_on_connection_lost": s.get("notify_on_connection_lost", True),
        "app_password_set": bool(s.get("app_password_hash")),
        **{key: s.get(key, settings_store.SETTINGS_DEFAULTS[key]) for key in OPTIONAL_SETTING_KEYS},
    }


# Settings a client may leave out of POST /api/settings to keep them unchanged.
OPTIONAL_SETTING_KEYS = (
    "notify_on_person",
    "notify_motion_cooldown",
    "quiet_hours_enabled",
    "quiet_hours_start",
    "quiet_hours_end",
    "quiet_hours_allow_ding",
    "quiet_hours_tz",
    "notify_muted_cameras",
    "notify_snooze_until",
    "dashboard_url",
    "live_autostart",
)


def _time_zone(value: str) -> str:
    value = value.strip()
    if value:
        try:
            ZoneInfo(value)
        except alert_rules.ZONE_ERRORS as e:
            raise HTTPException(422, f"Unknown time zone '{value}'") from e
    return value


def _dashboard_url(value: str) -> str:
    value = value.strip().rstrip("/")
    parts = urlsplit(value)
    if value and (
        parts.scheme not in ("http", "https") or not parts.hostname or parts.query or parts.fragment
    ):
        raise HTTPException(400, "Dashboard URL must look like https://ringoff.example.ts.net")
    return value


@router.post("/api/settings")
async def save_settings_route(req: SettingsRequest) -> dict[str, bool]:
    current = settings_store.load_settings()
    updated = {
        **current,
        "record_motion": req.record_motion,
        "record_ding": req.record_ding,
        "record_duration": max(10, min(300, req.record_duration)),
        "retention_days": max(0, req.retention_days),
        "notify_url": req.notify_url,
        "notify_on_motion": req.notify_on_motion,
        "notify_on_ding": req.notify_on_ding,
        "notify_on_low_battery": req.notify_on_low_battery,
        "low_battery_threshold": max(1, min(100, req.low_battery_threshold)),
        "notify_on_connection_lost": req.notify_on_connection_lost,
    }
    rules = {
        "notify_on_person": req.notify_on_person,
        "notify_motion_cooldown": None
        if req.notify_motion_cooldown is None
        else max(0, min(1440, req.notify_motion_cooldown)),
        "quiet_hours_enabled": req.quiet_hours_enabled,
        "quiet_hours_start": req.quiet_hours_start,
        "quiet_hours_end": req.quiet_hours_end,
        "quiet_hours_allow_ding": req.quiet_hours_allow_ding,
        "quiet_hours_tz": None if req.quiet_hours_tz is None else _time_zone(req.quiet_hours_tz),
        "notify_muted_cameras": None
        if req.notify_muted_cameras is None
        else sorted({c[:64] for c in req.notify_muted_cameras if c})[:200],
        "notify_snooze_until": None
        if req.notify_snooze_until is None
        else max(0, req.notify_snooze_until),
        "dashboard_url": None if req.dashboard_url is None else _dashboard_url(req.dashboard_url),
        "live_autostart": req.live_autostart,
    }
    updated.update({key: value for key, value in rules.items() if value is not None})
    settings_store.save_settings(updated)
    return {"success": True}


@router.post("/api/notify/snooze")
async def snooze_notifications(req: SnoozeRequest) -> dict[str, int]:
    """Silence every alert for a while; 0 minutes ends a snooze."""
    minutes = max(0, min(7 * 24 * 60, req.minutes))
    until = int(time.time()) + minutes * 60 if minutes else 0
    settings = settings_store.load_settings()
    settings["notify_snooze_until"] = until
    settings_store.save_settings(settings)
    return {"snooze_until": until}
