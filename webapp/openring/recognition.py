"""Recognize visitors once per visit, independently of notification delivery."""

import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from fastapi import HTTPException

from openring import (
    clip_faces,
    event_store,
    faces,
    replies,
    settings_store,
    talk,
    thumbnails,
    ws_hub,
)

log = logging.getLogger(__name__)

SAMPLE_GAP = 3.0
REPLY_COOLDOWN = 60
MAX_REPLY_AGE = 60
# Only the event loop touches these. A ring can arrive while motion is being
# processed, or later, when a ring-only rule gets a second chance to run.
_running: dict[str, asyncio.Future[None]] = {}
_last_reply: dict[str, float] = {}


@dataclass
class Matches:
    scores: dict[str, float] = field(default_factory=dict)
    detected: bool = False
    ambiguous: bool = False
    samples: int = 0

    def inspect(self, image: bytes, library: faces.Library) -> None:
        self.samples += 1
        vectors = faces.embeddings(image)
        if vectors:
            self.detected = True
        if len(vectors) > 1:
            self.ambiguous = True
        for vector in vectors:
            if pair := faces.match(vector, library):
                person, score = pair
                self.scores[person.id] = max(score, self.scores.get(person.id, 0))
            else:
                self.ambiguous = True

    def candidate(self) -> str | None:
        if not self.ambiguous and len(self.scores) == 1:
            ident, score = next(iter(self.scores.items()))
            if score >= faces.REPLY_THRESHOLD:
                return ident
        return None


def _active(event: dict[str, Any]) -> bool:
    return any(item is event for item in list(event_store.events)) and event["device_id"] not in (
        settings_store.load_settings().get("disabled_cameras") or []
    )


async def _publish(event: dict[str, Any]) -> None:
    event_store.save_events()
    await ws_hub.broadcast({"type": "event_update", "data": event})


async def _reply(event: dict[str, Any], person: faces.Person) -> None:
    rule = person.rule
    device_id = event["device_id"]
    if (
        rule is None
        or (rule.ring_only and event["kind"] != "ding")
        or (rule.device_id is not None and rule.device_id != device_id)
        or event.get("auto_reply")
        or time.time() - thumbnails.event_time(event) > MAX_REPLY_AGE
        or time.monotonic() - _last_reply.get(device_id, -REPLY_COOLDOWN) < REPLY_COOLDOWN
    ):
        return
    _last_reply[device_id] = time.monotonic()
    try:
        path, _ = await asyncio.to_thread(replies.audio_path, rule.reply_id)
        sent = await talk.play_saved_reply(device_id, path.name)
        event["auto_reply"] = "sent" if sent else "unavailable"
    except Exception as exc:  # noqa: BLE001 - do not log Ring credentials or replay on failure
        log.warning("Could not send automatic reply (%s)", type(exc).__name__)
        event["auto_reply"] = "failed"
    await _publish(event)


async def _inspect(matches: Matches, image: bytes | None, library: faces.Library) -> None:
    if not image or len(image) > faces.MAX_PHOTO_BYTES:
        return
    try:
        await asyncio.to_thread(matches.inspect, image, library)
    except HTTPException as exc:
        if exc.status_code != 400:
            raise
        # An unreadable first frame should not rule out a later one.


async def _sample(
    event: dict[str, Any], library: faces.Library, thumbnail: asyncio.Future[bool], *, merged: bool
) -> Matches:
    matches = Matches()
    if event.get("face_samples", 0) >= 2:
        return matches
    await asyncio.wait({thumbnail})
    if not _active(event) or not (await asyncio.to_thread(faces.load)).enabled:
        return matches
    started = time.time()
    clock = time.monotonic()
    first = None
    if not merged and thumbnails.captured(thumbnail):
        path = thumbnails.thumb_path(event["id"])
        with contextlib.suppress(OSError):
            first = await asyncio.to_thread(path.read_bytes)
        await _inspect(matches, first, library)
    if not merged:
        await asyncio.sleep(max(0, SAMPLE_GAP - (time.monotonic() - clock)))
    if _active(event) and (await asyncio.to_thread(faces.load)).enabled:
        second = await thumbnails.additional_frame(
            event["device_id"],
            started - (SAMPLE_GAP if merged else 0),
            wait_for_ring=merged and not event.get("face_detected"),
        )
        if second != first:
            await _inspect(matches, second, library)
    return matches


def start_visit(
    event: dict[str, Any], thumbnail: asyncio.Future[bool], *, merged: bool
) -> tuple[asyncio.Future[None], asyncio.Task[None] | None]:
    """Share the match signal with any alert that joins this visit."""
    ident = event["id"]
    if ident in _running:
        return _running[ident], None
    ready = _running[ident] = asyncio.get_running_loop().create_future()
    return ready, asyncio.create_task(_process_visit(event, thumbnail, ready, merged=merged))


async def visitor_names(event: dict[str, Any]) -> list[str]:
    """Resolve only current matches, including on a ring after earlier motion."""
    if not event.get("face_ids"):
        return []
    try:
        library = await asyncio.to_thread(faces.load)
    except HTTPException:
        return []
    if not library.enabled or not _active(event):
        return []
    names = {person.id: person.name for person in library.people}
    return [names[key] for key in event["face_ids"] if key in names]


async def _process_visit(
    event: dict[str, Any],
    thumbnail: asyncio.Future[bool],
    ready: asyncio.Future[None],
    *,
    merged: bool,
) -> None:
    ident = event["id"]
    try:
        if not _active(event) or (merged and event["kind"] != "ding"):
            return
        library = await asyncio.to_thread(faces.load)
        if not library.enabled or not library.people:
            return
        found = await _sample(event, library, thumbnail, merged=merged)
        # Re-read after camera wake-up and inference. A person or their rule
        # could have been removed while this visit was in progress.
        current = await asyncio.to_thread(faces.load)
        if not current.enabled or not _active(event):
            return
        known = {person.id: person for person in current.people}
        event["face_samples"] = event.get("face_samples", 0) + found.samples
        if found.detected:
            matched = dict.fromkeys([*event.get("face_ids", []), *found.scores])
            event["face_detected"] = True
            event["face_ids"] = [key for key in matched if key in known]
            event["face_reply_eligible"] = len(matched) == 1 and found.candidate() in known
        # A slow dashboard socket or saved reply must not hold up the alert.
        ready.set_result(None)
        if found.detected:
            await _publish(event)
        if event.get("face_ids"):
            await asyncio.to_thread(clip_faces.remember, event.copy())
        if event.get("face_reply_eligible") and not event.get("auto_reply"):
            await _apply_rule(event, known)
    except Exception as exc:  # noqa: BLE001 - recognition must never interrupt an alert
        log.warning("Face recognition failed (%s)", type(exc).__name__)
    finally:
        if not ready.done():
            ready.set_result(None)
        del _running[ident]


async def _apply_rule(event: dict[str, Any], known: dict[str, faces.Person]) -> None:
    # A slow dashboard socket may have held up the update. Check that the
    # same rule is still enabled before starting an audible action.
    ident = event["face_ids"][0]
    person = known.get(ident)
    if person is None or person.rule is None:
        return
    current = await asyncio.to_thread(faces.load)
    if current.enabled and _active(event) and person in current.people:
        await _reply(event, person)
