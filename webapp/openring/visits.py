"""One event per doorbell visit.

A visit reaches us as motion while the visitor walks up and a ding when they
press, seconds apart. Anything on the same camera within the merge window of
an event's *start* becomes part of that event: the same id, picture and
notification tag. Measured from the start rather than the latest part, so
continuous motion cannot grow one event forever.
"""

import logging
from datetime import datetime
from typing import Any

from openring import alert_rules, config, event_store

log = logging.getLogger(__name__)

# Higher is more important; an event is labelled by its most important part.
KIND_RANK = {"motion": 0, "person": 1, "ding": 2}
# What one event remembers of its parts; motion is rarely more than a few.
MAX_EVENT_PARTS = 20


def _start_of(event: dict[str, Any]) -> float | None:
    try:
        return datetime.fromisoformat(event["timestamp"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return None


def merge_target(device_id: str, now: float) -> dict[str, Any] | None:
    """The camera's newest event, if `now` is still within its merge window."""
    if config.EVENT_MERGE_WINDOW <= 0:
        return None
    for event in list(event_store.events):
        if event.get("device_id") != device_id:
            continue
        started = _start_of(event)
        if started is not None and 0 <= now - started <= config.EVENT_MERGE_WINDOW:
            return event
        return None
    return None


def merge_into(event: dict[str, Any], kind: str, *, person: bool, timestamp: str) -> str | None:
    """Add a motion or ding to an event; the event's new kind if that rose.

    Values are replaced, never added or grown in place: the event dict may be
    serialised on another thread (the deferred writer, a broadcast) meanwhile.
    """
    before = alert_rules.event_kind(event)
    parts = event.get("parts")
    if not isinstance(parts, list) or not parts:
        # Stored before events had parts.
        parts = [
            {
                "kind": event.get("kind"),
                "timestamp": event.get("timestamp"),
                "person_detected": bool(event.get("person_detected")),
            }
        ]
    if len(parts) < MAX_EVENT_PARTS:
        parts = [*parts, {"kind": kind, "timestamp": timestamp, "person_detected": person}]
    event["parts"] = parts
    event["kinds"] = list(dict.fromkeys([*(p.get("kind") for p in parts), kind]))
    if kind == "ding":
        event["kind"] = "ding"
    if person:
        event["person_detected"] = True
    after = alert_rules.event_kind(event)
    return after if KIND_RANK[after] > KIND_RANK[before] else None
