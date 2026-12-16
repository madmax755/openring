"""Events, device state and snapshots: in memory, persisted in the background."""

import contextlib
import functools
import hashlib
import json
import logging
import threading
from typing import Any

from openring import alerts, config, storage, thumbnails

log = logging.getLogger(__name__)

# device_id → ring-mqtt\'s stream status ("activating", "active", …), for the
# event thumbnails, which take a frame only once the recorder\'s stream is up.
stream_statuses: dict[str, str] = {}

events: list[dict[str, Any]] = []


device_states: dict[str, dict[str, Any]] = {}  # device_id → device info


snapshots: dict[str, bytes] = {}  # device_id → latest JPEG bytes


motion_attrs: dict[str, Any] = {}  # device_id → latest motion/attributes payload


MAX_EVENTS = 200


_snapshot_lock = threading.Lock()


def load_events() -> None:
    """Restore the event feed from disk.

    Events lived only in memory, so every container update emptied the feed and
    made it look like nothing had ever happened.
    """
    try:
        stored = json.loads(config.EVENTS_FILE.read_text())
    except (OSError, ValueError):  # none yet, or not JSON
        return
    if isinstance(stored, list):
        events.clear()
        events.extend(stored[:MAX_EVENTS])
        log.info("Restored %s events", len(events))


def _write_events() -> None:
    try:
        storage.atomic_write(config.EVENTS_FILE, json.dumps(events[:MAX_EVENTS]))
    except OSError as e:
        log.warning("Could not persist events: %s", e)
    # The feed is capped at MAX_EVENTS; pictures of events that fell out of
    # it go with them. Here, on the writer thread, rather than on the MQTT one.
    thumbnails.prune_thumbnails()


def save_events() -> None:
    """Queue the event feed for writing; see DeferredWriter."""
    storage.writer.submit("events", _write_events)


def load_snapshots() -> None:
    """Restore the last JPEG per camera, so thumbnails survive a restart."""
    with contextlib.suppress(OSError):
        for image in config.SNAPSHOT_DIR.glob("*.jpg"):
            snapshots[image.stem] = image.read_bytes()
            thumbnails.snapshot_times[image.stem] = image.stat().st_mtime
    if snapshots:
        log.info("Restored %s snapshots", len(snapshots))


def _write_snapshot(device_id: str) -> None:
    # The lock covers lookup *and* write, so forget_device() cannot remove the
    # file in between and have it reappear.
    with _snapshot_lock:
        payload = snapshots.get(device_id)
        if payload is None:
            return
        try:
            config.SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
            # Via a temp file: load_snapshots() after a crash mid-write would
            # otherwise restore half a JPEG.
            target = config.SNAPSHOT_DIR / f"{device_id}.jpg"
            tmp = target.with_name(f".{target.name}.tmp")
            tmp.write_bytes(payload)
            tmp.replace(target)
        except OSError as e:
            log.warning("Could not persist snapshot for %s: %s", device_id, e)


def save_snapshot(device_id: str) -> None:
    """Queue the camera's current snapshot for writing; see DeferredWriter."""
    storage.writer.submit(f"snapshot:{device_id}", functools.partial(_write_snapshot, device_id))


# device_id → (the bytes object the tag was computed for, tag). Comparing by
# identity means a replaced snapshot can never be served with a stale tag, and
# the entry holds no second copy of the image.
_snapshot_etags: dict[str, tuple[bytes, str]] = {}


def snapshot_etag(device_id: str, data: bytes) -> str:
    cached = _snapshot_etags.get(device_id)
    if cached is not None and cached[0] is data:
        return cached[1]
    tag = f'"{hashlib.blake2s(data, digest_size=12).hexdigest()}"'
    _snapshot_etags[device_id] = (data, tag)
    return tag


def forget_device(device_id: str) -> None:
    """Drop every trace of a device the user has switched off."""
    device_states.pop(device_id, None)
    motion_attrs.pop(device_id, None)
    alerts.device_availability.pop(device_id, None)
    stream_statuses.pop(device_id, None)
    alerts.low_battery_notified.discard(device_id)
    with _snapshot_lock:
        snapshots.pop(device_id, None)
        thumbnails.snapshot_times.pop(device_id, None)
        _snapshot_etags.pop(device_id, None)
        (config.SNAPSHOT_DIR / f"{device_id}.jpg").unlink(missing_ok=True)
