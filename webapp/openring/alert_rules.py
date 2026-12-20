"""Who gets told about an event, and when: rules, quiet hours, links."""

import re
from datetime import datetime
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from openring import settings_store

HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

# What ZoneInfo() raises for a name that is no usable zone: unknown names,
# malformed ones ("../x", "Europe/") and unreadable zone files.
ZONE_ERRORS = (ZoneInfoNotFoundError, ValueError, OSError)


def _minutes_of(hhmm: object) -> int | None:
    m = HHMM.match(str(hhmm or ""))
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def quiet_hours_zone(settings: dict[str, Any]) -> ZoneInfo | None:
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
    except ZONE_ERRORS:
        return None


def in_quiet_hours(settings: dict[str, Any], now: datetime) -> bool:
    """True inside the configured quiet period, which may wrap midnight
    (22:00 to 07:00). Equal or unparsable times mean no quiet period at all.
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


def _number(value: object, default: float) -> float:
    if not isinstance(value, (str, int, float)):
        return default
    try:
        return float(value)
    except ValueError:
        return default


# kind → the settings that switch its alerts on; any one of them will do, and
# all of them default to on.
_KIND_SWITCHES = {
    "ding": ("notify_on_ding",),
    "motion": ("notify_on_motion",),
    # A person is still motion: switching person alerts off must not
    # silence what motion alerts would have reported anyway.
    "person": ("notify_on_person", "notify_on_motion"),
    "battery": ("notify_on_low_battery",),
    "offline": ("notify_on_connection_lost",),
}


def _kind_enabled(kind: str, settings: dict[str, Any]) -> bool:
    return any(settings.get(key, True) for key in _KIND_SWITCHES.get(kind, ()))


def _silenced(device_id: str | None, settings: dict[str, Any], ts: float) -> bool:
    """Snoozed, or this camera muted."""
    # Snooze silences everything, the doorbell included: that is what the
    # button is for ("I'm in a meeting").
    if ts < _number(settings.get("notify_snooze_until"), 0):
        return True
    return bool(device_id and device_id in (settings.get("notify_muted_cameras") or []))


def _cooling_down(
    kind: str, settings: dict[str, Any], ts: float, last_motion_alert: float | None
) -> bool:
    """Whether this camera raised a motion or person alert too recently."""
    if kind not in ("motion", "person") or last_motion_alert is None:
        return False
    cooldown = max(0.0, _number(settings.get("notify_motion_cooldown"), 5)) * 60
    return bool(cooldown) and 0 <= ts - last_motion_alert < cooldown


def alert_allowed(
    kind: str,
    device_id: str | None,
    settings: dict[str, Any],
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
    if _silenced(device_id, settings, ts) or not _kind_enabled(kind, settings):
        return False
    if in_quiet_hours(settings, now) and not (
        kind == "ding" and settings.get("quiet_hours_allow_ding", True)
    ):
        return False
    return not _cooling_down(kind, settings, ts, last_motion_alert)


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


def event_body(kind: str, visitors: list[str] | None) -> str:
    if not visitors:
        return ALERT_BODIES[kind]
    # Keep the names readable on a lock screen, even for a group.
    if len(visitors) > 2:
        who = f"{visitors[0]} and {len(visitors) - 1} others"
    else:
        who = " and ".join(visitors)
    if kind == "ding":
        return f"Looks like {who} rang the doorbell"
    verb = "is" if len(visitors) == 1 else "are"
    return f"Looks like {who} {verb} at the door"


NTFY_TAGS = {
    "ding": "bell",
    "motion": "walking",
    "person": "bust_in_silhouette",
    "battery": "battery",
    "offline": "warning",
    "test": "white_check_mark",
}


def event_kind(event: dict[str, Any]) -> str:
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


def absolute_url(path: str, settings: dict[str, Any] | None = None) -> str | None:
    """`path` on the dashboard's public address, for links followed outside
    the app (ntfy, Gotify). None when no dashboard_url is configured."""
    base = str((settings or settings_store.load_settings()).get("dashboard_url") or "").rstrip("/")
    return f"{base}{path}" if base else None
