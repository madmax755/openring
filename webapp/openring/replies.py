"""Named doorbell replies recorded in the dashboard.

Stored under REPLIES_DIR (audio plus an index) so a reply recorded on one
device can be played from another. Manual playback uses the browser's
live view. Face rules send the same recordings to go2rtc directly.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from openring import config, storage

log = logging.getLogger(__name__)

MAX_REPLIES = 30
MAX_NAME_LEN = 40
MAX_AUDIO_BYTES = 512 * 1024
MAX_DURATION_MS = 20_000

_ID = re.compile(r"^[0-9a-f]{32}$")
_INDEX = "index.json"

_MIME_EXT = {
    "audio/webm": ".webm",
    "audio/ogg": ".ogg",
    "audio/mp4": ".m4a",
    "audio/mpeg": ".mp3",
    "audio/wav": ".wav",
    "audio/aac": ".aac",
}

_lock = threading.Lock()


@dataclass(frozen=True)
class Reply:
    id: str
    name: str
    filename: str
    mime: str
    size: int
    duration_ms: int
    created: str

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "mime": self.mime,
            "size": self.size,
            "duration_ms": self.duration_ms,
            "created": self.created,
        }


def replies_dir() -> Path:
    return config.REPLIES_DIR


def _index_path() -> Path:
    return replies_dir() / _INDEX


def _audio_path(filename: str) -> Path:
    return replies_dir() / filename


def normalise_name(name: str) -> str:
    cleaned = " ".join(name.split())
    if not cleaned:
        raise HTTPException(400, "A name is required.")
    if len(cleaned) > MAX_NAME_LEN:
        raise HTTPException(400, f"Keep the name to {MAX_NAME_LEN} characters.")
    return cleaned


def clamp_duration_ms(value: int) -> int:
    return max(0, min(MAX_DURATION_MS, value))


def _base_mime(declared: str) -> str:
    return declared.split(";", 1)[0].strip().lower()


def sniff_audio(data: bytes) -> str | None:
    """The audio MIME type the bytes look like, or None."""
    if len(data) >= 4 and data[:4] == b"\x1a\x45\xdf\xa3":
        kind = "audio/webm"
    elif len(data) >= 4 and data[:4] == b"OggS":
        kind = "audio/ogg"
    elif len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        kind = "audio/wav"
    elif len(data) >= 8 and data[4:8] == b"ftyp":
        kind = "audio/mp4"
    elif data.startswith(b"ID3") or (len(data) >= 2 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0):
        kind = "audio/mpeg"
    else:
        kind = None
    return kind


def resolve_kind(data: bytes, declared: str) -> tuple[str, str]:
    """MIME type and file extension, or 400 if this is not audio we accept."""
    sniffed = sniff_audio(data)
    declared_mime = _base_mime(declared)
    # AAC/ADTS has no distinctive header we can trust, so the declared type is
    # enough there. Everything else must look like the format it claims to be.
    if sniffed in _MIME_EXT:
        mime = sniffed
    elif declared_mime == "audio/aac":
        mime = declared_mime
    else:
        raise HTTPException(400, "That audio format is not supported.")
    return mime, _MIME_EXT[mime]


def _parse_reply(raw: object) -> Reply | None:
    if not isinstance(raw, dict):
        return None
    ident = raw.get("id")
    name = raw.get("name")
    filename = raw.get("filename")
    mime = raw.get("mime")
    size = raw.get("size")
    duration_ms = raw.get("duration_ms")
    created = raw.get("created")
    if not (
        isinstance(ident, str)
        and _ID.match(ident)
        and isinstance(name, str)
        and isinstance(filename, str)
        and filename == Path(filename).name
        and ".." not in filename
        and isinstance(mime, str)
        and isinstance(size, int)
        and isinstance(duration_ms, int)
        and isinstance(created, str)
    ):
        return None
    return Reply(
        id=ident,
        name=name,
        filename=filename,
        mime=mime,
        size=size,
        duration_ms=duration_ms,
        created=created,
    )


def _load() -> list[Reply]:
    path = _index_path()
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        return []
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(500, "Saved replies could not be read.") from exc
    items = raw.get("replies") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        raise HTTPException(500, "Saved replies could not be read.")
    replies: list[Reply] = []
    for item in items:
        parsed = _parse_reply(item)
        if parsed is not None:
            replies.append(parsed)
        else:
            log.warning("Ignoring a malformed saved reply")
    return replies


def _save(replies: list[Reply]) -> None:
    payload = json.dumps(
        {"replies": [reply.__dict__ for reply in replies]},
        indent=2,
    )
    storage.atomic_write(_index_path(), payload, 0o600)


def list_replies() -> list[dict[str, Any]]:
    with _lock:
        return [reply.public() for reply in _load()]


def create_reply(name: str, data: bytes, declared_mime: str, duration_ms: int) -> dict[str, Any]:
    cleaned = normalise_name(name)
    if not data:
        raise HTTPException(400, "The recording was empty.")
    if len(data) > MAX_AUDIO_BYTES:
        raise HTTPException(413, "That recording is too large.")
    mime, ext = resolve_kind(data, declared_mime)
    ident = uuid.uuid4().hex
    filename = f"{ident}{ext}"
    reply = Reply(
        id=ident,
        name=cleaned,
        filename=filename,
        mime=mime,
        size=len(data),
        duration_ms=clamp_duration_ms(duration_ms),
        created=datetime.now(UTC).isoformat(),
    )
    audio_path = _audio_path(filename)
    with _lock:
        existing = _load()
        if len(existing) >= MAX_REPLIES:
            raise HTTPException(400, f"You already have {MAX_REPLIES} saved replies.")
        storage.atomic_write(audio_path, data, 0o600)
        try:
            _save([*existing, reply])
        except Exception:
            audio_path.unlink(missing_ok=True)
            raise
    return reply.public()


def rename_reply(ident: str, name: str) -> dict[str, Any]:
    if not _ID.match(ident):
        raise HTTPException(400, "Invalid id")
    cleaned = normalise_name(name)
    with _lock:
        replies = _load()
        for i, reply in enumerate(replies):
            if reply.id != ident:
                continue
            updated = Reply(
                id=reply.id,
                name=cleaned,
                filename=reply.filename,
                mime=reply.mime,
                size=reply.size,
                duration_ms=reply.duration_ms,
                created=reply.created,
            )
            replies[i] = updated
            _save(replies)
            return updated.public()
    raise HTTPException(404, "Reply not found")


def delete_reply(ident: str) -> None:
    if not _ID.match(ident):
        raise HTTPException(400, "Invalid id")
    with _lock:
        replies = _load()
        kept = [reply for reply in replies if reply.id != ident]
        if len(kept) == len(replies):
            raise HTTPException(404, "Reply not found")
        removed = next(reply for reply in replies if reply.id == ident)
        _save(kept)
        _audio_path(removed.filename).unlink(missing_ok=True)


def audio_path(ident: str) -> tuple[Path, str]:
    """The on-disk file and MIME type for a reply, or 404."""
    if not _ID.match(ident):
        raise HTTPException(400, "Invalid id")
    with _lock:
        replies = _load()
    reply = next((item for item in replies if item.id == ident), None)
    if reply is None:
        raise HTTPException(404, "Reply not found")
    path = _audio_path(reply.filename)
    if path.name != reply.filename or not path.is_file():
        raise HTTPException(404, "Reply not found")
    try:
        path.resolve().relative_to(replies_dir().resolve())
    except ValueError as exc:
        raise HTTPException(404, "Reply not found") from exc
    return path, reply.mime
