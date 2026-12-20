"""Recorded clips on disk."""

import os
import re
from datetime import UTC, datetime
from pathlib import Path

from fastapi import HTTPException

from openring import clip_faces, config


def list_recordings() -> list[dict]:
    clips = []
    scanned: set[str] = set()
    try:
        device_dirs = sorted(os.scandir(config.VIDEO_PATH), key=lambda e: e.name)
    except OSError:
        return []
    for device_dir in device_dirs:
        try:
            if not device_dir.is_dir():
                continue
            entries = list(os.scandir(device_dir.path))
            scanned.add(device_dir.name)
            found = [e for e in entries if e.name.endswith(".mp4")]
            markers = {e.name for e in entries if e.name.endswith(".bookmark")}
        except OSError:
            continue
        for clip in sorted(found, key=lambda e: e.name, reverse=True):
            try:
                stat = clip.stat()
            except OSError:
                scanned.discard(device_dir.name)
                # Removed by the recorder's retention sweep since it was
                # listed; that used to fail the whole request.
                continue
            clips.append(
                {
                    "device_id": device_dir.name,
                    "filename": clip.name,
                    "path": f"{device_dir.name}/{clip.name}",
                    "size": stat.st_size,
                    "bookmarked": clip.name + ".bookmark" in markers,
                    "created": datetime.fromtimestamp(stat.st_mtime, tz=UTC).isoformat(),
                    "started": clip_started(clip.name),
                    "kind": "ding" if "_ding" in clip.name[:-4] else "motion",
                }
            )
    clip_faces.attach(clips, scanned)
    return clips


_CLIP_STAMP = re.compile(r"^(\d{8}_\d{6})_")


def clip_started(filename: str) -> str | None:
    """When recording began, from the recorder's local-time file name.

    `created` is the file's mtime, i.e. when the clip *ended*; the dashboard
    matches clips to the events that triggered them, which needs the start.
    The recorder and this container share TZ (docker-compose.yml), so the name
    is read in local time and returned with its offset.
    """
    m = _CLIP_STAMP.match(filename)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y%m%d_%H%M%S").astimezone().isoformat()
    except ValueError:
        return None


def safe_clip_path(device_id: str, filename: str) -> Path:
    """Resolve a clip inside VIDEO_PATH, or raise. Only .mp4 files qualify."""
    for part in (device_id, filename):
        if (
            not part
            or part in (".", "..")
            or ".." in part
            or "/" in part
            or "\\" in part
            or part.startswith(".")
        ):
            raise HTTPException(400, "Invalid path")
    clip_path = config.VIDEO_PATH / device_id / filename
    if clip_path.suffix != ".mp4" or not clip_path.is_file():
        raise HTTPException(404, "Clip not found")
    return clip_path


CLIP_CHUNK_SIZE = 512 * 1024
