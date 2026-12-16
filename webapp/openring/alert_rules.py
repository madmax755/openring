"""Who gets told about an event, and when: rules, quiet hours, links."""

import re
from datetime import datetime
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo
from openring import settings_store

_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _minutes_of(hhmm: Any) -> int | None:
    m = _HHMM.match(str(hhmm or ""))
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def quiet_hours_zone(settings: dict) -> ZoneInfo | None:
    """The zone quiet hours are meant in, or None for the server's own.

    The container usually runs on UTC (docker-compose defaults TZ to it), so
    "22:00" meant 23:00 or midnight to a user in Berlin; the browser now says
    which zone the user had in mind.
    """
    name = str(settings.get("quiet_hours_tz") or "")
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except Exception:
        return None


def in_quiet_hours(settings: dict, now: datetime) -> bool:
    """True inside the configured quiet period, which may wrap midnight
    (22:00–07:00). Equal or unparsable times mean no quiet period at all.
    `now` must be timezone-aware; it is read in the quiet-hours zone."""
    if not settings.get("quiet_hours_enabled"):
        return False
    start = _minutes_of(settings.get("quiet_hours_start"))
    end = _minutes_of(settings.get("quiet_hours_end"))
    if start is None or end is None or start == end:
        return False
    zone = quiet_hours_zone(settings)
    if zone is not None:
        # Wall-clock time there, daylight saving included.
        now = now.astimezone(zone)
    minute = now.hour * 60 + now.minute
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end


def _number(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def alert_allowed(
    kind: str,
    device_id: str | None,
    settings: dict,
    now: datetime,
    last_motion_alert: float | None = None,
) -> bool:
    """The one rule deciding whether to alert, for Web Push and ntfy/Gotify alike.

    `kind` is ding, motion, person, battery, offline or test; `now` is local,
    timezone-aware time; `last_motion_alert` is when this camera last raised
    a motion or person alert (unix seconds), for the cooldown.
    """
    if kind == "test":
        return True
    ts = now.timestamp()
    # Snooze silences everything, the doorbell included: that is what the
    # button is for ("I'm in a meeting").
    if ts < _number(settings.get("notify_snooze_until"), 0):
        return False
    if device_id and device_id in (settings.get("notify_muted_cameras") or []):
        return False

    if kind == "ding":
        enabled = settings.get("notify_on_ding", True)
    elif kind == "motion":
        enabled = settings.get("notify_on_motion", True)
    elif kind == "person":
        # A person is still motion: switching person alerts off must not
        # silence what motion alerts would have reported anyway.
        enabled = settings.get("notify_on_person", True) or settings.get("notify_on_motion", True)
    elif kind == "battery":
        enabled = settings.get("notify_on_low_battery", True)
    elif kind == "offline":
        enabled = settings.get("notify_on_connection_lost", True)
    else:
        return False
    if not enabled:
        return False

    if in_quiet_hours(settings, now) and not (
        kind == "ding" and settings.get("quiet_hours_allow_ding", True)
    ):
        return False

    if kind in ("motion", "person") and last_motion_alert is not None:
        cooldown = max(0.0, _number(settings.get("notify_motion_cooldown"), 5)) * 60
        if cooldown and 0 <= ts - last_motion_alert < cooldown:
            return False
    return True


# device_id → when it last raised a motion/person alert. Bounded by the number
# of cameras; only touched on the event loop.
_last_motion_alert: dict[str, float] = {}


def should_alert(kind: str, device_id: str | None, now: datetime | None = None) -> bool:
    """alert_allowed() with the current settings, starting the camera's
    cooldown when a motion alert goes out."""
    now = now or datetime.now().astimezone()
    allowed = alert_allowed(
        kind,
        device_id,
        settings_store.load_settings(),
        now,
        _last_motion_alert.get(device_id) if device_id else None,
    )
    if allowed and device_id and kind in ("motion", "person"):
        _last_motion_alert[device_id] = now.timestamp()
    return allowed


ALERT_BODIES = {
    "ding": "Someone rang the doorbell",
    "person": "Person at the door",
    "motion": "Motion detected",
}


NTFY_TAGS = {
    "ding": "bell",
    "motion": "walking",
    "person": "bust_in_silhouette",
    "battery": "battery",
    "offline": "warning",
    "test": "white_check_mark",
}


def event_kind(event: dict) -> str:
    if event.get("kind") == "ding":
        return "ding"
    return "person" if event.get("person_detected") else "motion"


def device_title(device_id: str, device_type: str = "camera") -> str:
    """The name a notification is titled with: what the user called the
    camera, else the same fallback the dashboard shows."""
    name = (settings_store.load_settings().get("camera_names") or {}).get(device_id)
    return name or f"{(device_type or 'camera').title()} {device_id[-6:].upper()}"


def live_link(device_id: str) -> str:
    return f"/#/live/{quote(device_id, safe='')}"


def event_link(event_id: str) -> str:
    return f"/#/event/{quote(event_id, safe='')}"


def absolute_url(path: str, settings: dict | None = None) -> str | None:
    """`path` on the dashboard's public address, for links followed outside
    the app (ntfy, Gotify). None when no dashboard_url is configured."""
    base = str((settings or settings_store.load_settings()).get("dashboard_url") or "").rstrip("/")
    return f"{base}{path}" if base else None
