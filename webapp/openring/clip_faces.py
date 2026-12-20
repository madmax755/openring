"""Keep recording labels after a visit leaves the bounded activity feed.

The recorder names a clip when the event arrives, before the camera wakes.
Index that moment, since the MP4 may still be an invisible .part file (or
not exist yet) when recognition finishes. Store IDs only, never images.
"""

import logging
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

from openring import config, settings_store

log = logging.getLogger(__name__)


def _path() -> Path:
    return config.SETTINGS_FILE.parent / "clip-faces.sqlite3"


def remember(event: dict[str, Any]) -> None:
    if not event.get("face_ids"):
        return
    settings = settings_store.load_settings()
    parts = event.get("parts") or [event]
    rows = [
        (event["device_id"], int(datetime.fromisoformat(part["timestamp"]).timestamp()), ident)
        for part in parts
        if settings.get("record_ding" if part["kind"] == "ding" else "record_motion", True)
        for ident in event["face_ids"]
    ]
    if not rows:
        return
    try:
        path = _path()
        if not path.exists():
            path.touch(mode=0o600)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS labels (device TEXT, moment INTEGER, person TEXT,"
                " PRIMARY KEY (device, moment, person))"
            )
            db.executemany("INSERT OR IGNORE INTO labels VALUES (?, ?, ?)", rows)
    except OSError, sqlite3.Error:
        log.warning("Could not save recording labels")


def forget(ident: str) -> None:
    if _path().is_file():
        with closing(sqlite3.connect(_path())) as db, db:
            db.execute("DELETE FROM labels WHERE person = ?", (ident,))


def attach(clips: list[dict], scanned: set[str]) -> None:
    if not _path().is_file():
        return
    try:
        with closing(sqlite3.connect(_path())) as db, db:
            labels: dict[tuple[str, int], list[str]] = {}
            for device, moment, person in db.execute("SELECT device, moment, person FROM labels"):
                labels.setdefault((device, moment), []).append(person)
            unused = set(labels)
            for clip in clips:
                if not clip["started"]:
                    continue
                start = int(datetime.fromisoformat(clip["started"]).timestamp())
                # Match only near-simultaneous triggers on this camera. An
                # older standalone clip has no visit to disambiguate a wider window.
                for delta in (0, -1, 1, -2, 2, -3, -4, -5):
                    key = (clip["device_id"], start + delta)
                    if key in labels:
                        clip.update(face_ids=labels[key], face_detected=True)
                        unused.discard(key)
                        break
            # Retention and manual deletion remove the MP4. Allow ample time
            # for clips still being written or remuxed before pruning labels.
            cutoff = time.time() - 3600
            db.executemany(
                "DELETE FROM labels WHERE device = ? AND moment = ?",
                [key for key in unused if key[0] in scanned and key[1] < cutoff],
            )
    except OSError, sqlite3.Error:
        log.warning("Could not load recording labels")
