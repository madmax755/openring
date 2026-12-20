"""Event pictures: capture, storage and signed public URLs."""

import asyncio
import hashlib
import hmac
import logging
import os
import re
import secrets
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from openring import (
    config,
    event_store,
    go2rtc,
    httpclient,
    settings_store,
    storage,
    ws_hub,
)

log = logging.getLogger(__name__)

# go2rtc's single-frame endpoint has to wait for a keyframe after connecting.
THUMB_FRAME_TIMEOUT = 15


THUMB_FRAME_ATTEMPTS = 3


# Without a wake-up, how long to wait for ring-mqtt's own event snapshot.
THUMB_SNAPSHOT_WAIT = 15


# A snapshot taken this long before the event still shows it.
SNAPSHOT_FRESHNESS = 10


THUMB_POLL = 0.25


THUMB_MAX_BYTES = 8 * 1024 * 1024


EVENT_ID = re.compile(r"^[A-Za-z0-9-]{1,64}$")


class _State:
    def __init__(self) -> None:
        self.secret: bytes | None = None


_state = _State()


_secret_lock = threading.Lock()


# device_id → when its current snapshot arrived (unix seconds).
snapshot_times: dict[str, float] = {}


def server_secret() -> bytes:
    """32 random bytes, generated once, that sign public thumbnail URLs."""
    with _secret_lock:
        if _state.secret is not None:
            return _state.secret
        try:
            stored = config.SECRET_FILE.read_bytes()
        except OSError:
            stored = b""
        if len(stored) != 32:
            stored = secrets.token_bytes(32)
            storage.atomic_write(config.SECRET_FILE, stored, mode=0o600)
        _state.secret = stored
        return stored


def thumb_signature(event_id: str) -> str:
    return hmac.new(server_secret(), event_id.encode(), hashlib.sha256).hexdigest()[:32]


def thumbnail_url(event_id: str) -> str:
    """Where a device without a session (a phone's notification shade) can
    fetch the picture: only with this signature, only for this event."""
    return f"/public/thumb/{event_id}.jpg?sig={thumb_signature(event_id)}"


def thumb_path(event_id: str) -> Path:
    return config.THUMB_DIR / f"{event_id}.jpg"


def prune_thumbnails() -> None:
    """Delete pictures of events that have left the feed (or never made it)."""
    keep = {str(e.get("id")) for e in list(event_store.events)}
    try:
        entries = list(os.scandir(config.THUMB_DIR))
    except OSError:
        return
    now = time.time()
    for entry in entries:
        name = entry.name
        try:
            if name.startswith("."):
                # A temp file from an interrupted write; a fresh one may be
                # in progress right now.
                if now - entry.stat().st_mtime > 3600:
                    Path(entry.path).unlink()
            elif name.endswith(".jpg") and name[:-4] not in keep:
                Path(entry.path).unlink()
        except OSError:
            pass


def _store_thumbnail(event_id: str, image: bytes) -> bool:
    target = thumb_path(event_id)
    try:
        config.THUMB_DIR.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.{threading.get_ident()}.tmp")
        tmp.write_bytes(image)
        tmp.replace(target)
    except OSError as e:
        log.warning("Could not store thumbnail for event %s: %s", event_id, e)
        return False
    return True


def _stream_name_for(device_id: str) -> str | None:
    return next((name for name, d in go2rtc.go2rtc_streams().items() if d == device_id), None)


def stream_will_be_up(device_id: str, kind: str) -> bool:
    """Whether someone other than the thumbnail is bringing the stream up.

    Fetching a frame makes go2rtc open ring-mqtt's stream, which wakes a
    battery camera. That is free when the recorder wakes it anyway, and a
    needless drain on the battery otherwise. (The live view runs on its own
    Ring session through go2rtc's Ring source and does not count.)
    """
    if event_store.stream_statuses.get(device_id) in ("activating", "active"):
        return True
    return bool(
        settings_store.load_settings().get(
            "record_ding" if kind == "ding" else "record_motion", True
        )
    )


async def _wait_stream_active(device_id: str, deadline: float) -> bool:
    loop = asyncio.get_running_loop()
    while event_store.stream_statuses.get(device_id) != "active":
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(THUMB_POLL)
    return True


_frame_errors_logged: set[str] = set()


async def fetch_frame(stream: str) -> bytes | None:
    """One JPEG from go2rtc's running stream, or None."""
    try:
        resp = await asyncio.wait_for(
            httpclient.http_client().get(
                f"{config.GO2RTC_URL}/api/frame.jpeg",
                params={"src": stream},
                timeout=THUMB_FRAME_TIMEOUT,
            ),
            THUMB_FRAME_TIMEOUT + 1,
        )
    except (httpx.HTTPError, OSError, TimeoutError) as e:
        problem = f"unreachable ({type(e).__name__})"
    else:
        body = resp.content
        if (
            resp.status_code == 200
            and body.startswith(b"\xff\xd8")
            and len(body) <= THUMB_MAX_BYTES
        ):
            return body
        problem = f"HTTP {resp.status_code}, {len(body)} bytes"
    key = f"{stream}:{problem}"
    if key not in _frame_errors_logged and len(_frame_errors_logged) < 100:
        _frame_errors_logged.add(key)  # once per stream and reason
        log.warning("go2rtc frame for '%s' failed: %s", stream, problem)
    return None


async def _fresh_snapshot(device_id: str, event_ts: float, wait: float) -> bytes | None:
    """ring-mqtt's latest snapshot, if it was taken around the event.

    Battery cameras often publish one a few seconds after motion; an older
    one shows the scene minutes ago, which is worse than no picture.
    """
    loop = asyncio.get_running_loop()
    until = loop.time() + wait
    while True:
        data = event_store.snapshots.get(device_id)
        if data and snapshot_times.get(device_id, 0) >= event_ts - SNAPSHOT_FRESHNESS:
            return data
        if loop.time() >= until:
            return None
        await asyncio.sleep(0.5)


def event_time(event: dict[str, Any]) -> float:
    try:
        return datetime.fromisoformat(event["timestamp"]).timestamp()
    except KeyError, TypeError, ValueError, OverflowError, OSError:
        # Missing, not an ISO time, or beyond what the platform can convert.
        return time.time()


def captured(thumbnail: asyncio.Future[bool]) -> bool:
    """Whether a finished capture_thumbnail() got its picture. Its failure,
    if any, is logged by alerts.process_event; here it only means none."""
    return (
        thumbnail.done()
        and not thumbnail.cancelled()
        and thumbnail.exception() is None
        and thumbnail.result()
    )


async def capture_thumbnail(event: dict[str, Any]) -> bool:
    """Give the event a picture of its own; True once it has one.

    Ring battery doorbells cannot snapshot during a ding, and the last
    snapshot is often minutes old. So once the stream is up (the recorder
    wakes the camera for every event it records) one frame is taken from
    go2rtc; failing that, a snapshot from around the event will do.
    """
    event_id = str(event.get("id", ""))
    device_id = str(event.get("device_id", ""))
    if not EVENT_ID.match(event_id):
        return False
    loop = asyncio.get_running_loop()
    deadline = loop.time() + config.STREAM_WAKE_TIMEOUT
    kind = "ding" if event.get("kind") == "ding" else "motion"

    image = None
    tried_stream = False
    stream = _stream_name_for(device_id)
    if stream and stream_will_be_up(device_id, kind):
        tried_stream = True
        for _attempt in range(THUMB_FRAME_ATTEMPTS):
            if not await _wait_stream_active(device_id, deadline):
                break
            image = await fetch_frame(stream)
            if image is not None or loop.time() + 1 >= deadline:
                break
            await asyncio.sleep(1)
    if image is None:
        image = await _fresh_snapshot(
            device_id, event_time(event), 0 if tried_stream else THUMB_SNAPSHOT_WAIT
        )
    if image is None:
        return False

    if not await asyncio.to_thread(_store_thumbnail, event_id, image):
        return False
    # Pushed out of the feed while this was waiting: nothing would ever show
    # or delete the picture.
    if not any(e is event for e in list(event_store.events)):
        await asyncio.to_thread(thumb_path(event_id).unlink, missing_ok=True)
        return False
    event["thumbnail"] = True
    event["thumbnail_url"] = thumbnail_url(event_id)
    event_store.save_events()
    await ws_hub.broadcast({"type": "event_update", "data": event})
    return True


async def additional_frame(
    device_id: str, since: float, *, wait_for_ring: bool = False
) -> bytes | None:
    """A later frame for recognition, without waking a sleeping camera."""
    stream = _stream_name_for(device_id)
    if stream:
        # Motion recording can be off while ding recording is on. The ring
        # that joined an earlier motion may be what brings this camera up.
        if wait_for_ring and stream_will_be_up(device_id, "ding"):
            deadline = asyncio.get_running_loop().time() + config.STREAM_WAKE_TIMEOUT
            await _wait_stream_active(device_id, deadline)
        if event_store.stream_statuses.get(device_id) == "active":
            image = await fetch_frame(stream)
            if image is not None:
                return image
    if snapshot_times.get(device_id, 0) > since:
        return event_store.snapshots.get(device_id)
    return None
