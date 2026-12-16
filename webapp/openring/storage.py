"""Atomic file writes and the deferred writer for events and snapshots."""

import logging
import os
import threading
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)


def atomic_write(path: Path, text: str | bytes, mode: int | None = None) -> None:
    """Write via a temp file and rename, so readers never see a partial file.

    The recorder reads settings.json from another container on every event; a
    plain write_text() truncates first, and a read in that window silently fell
    back to defaults (recording re-enabled, retention reset).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    binary = isinstance(text, bytes)
    if mode is None:
        tmp.write_bytes(text) if binary else tmp.write_text(text)
    else:
        # Created with the final permissions, so the file is never readable
        # by others even for the moment between write and rename.
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        with os.fdopen(fd, "wb" if binary else "w") as f:
            f.write(text)
        tmp.chmod(mode)  # O_CREAT's mode is filtered by the umask
    tmp.replace(path)


class DeferredWriter:
    """Runs disk writes shortly afterwards on a helper thread, newest wins.

    Events and snapshots used to be written on the MQTT network thread for
    every message. On an SD card under memory pressure one write can take
    seconds, during which no further message was handled — the doorbell event
    behind a snapshot simply arrived late. Writes are now queued by key, so a
    burst (several events, a snapshot per camera) costs one write each, and a
    job reads the current state when it runs rather than a copy made earlier.

    The price is that up to `delay` seconds of changes are lost if the process
    is killed outright; a normal shutdown calls flush().
    """

    def __init__(self, delay: float = 1.0) -> None:
        self.delay = delay
        self._pending: dict[str, Callable[[], object]] = {}
        self._lock = threading.Lock()  # guards _pending and _worker
        self._io_lock = threading.Lock()  # one batch of writes at a time
        self._worker: threading.Thread | None = None
        self._cancel = threading.Event()  # ends the current worker's wait

    def submit(self, key: str, job: Callable[[], object]) -> None:
        with self._lock:
            self._pending[key] = job
            if self._worker is None:
                # Started on demand and gone again once idle: no thread (and
                # no stack) is kept around between events.
                self._worker = threading.Thread(
                    target=self._run, args=(self._cancel,), name="deferred-writer", daemon=True
                )
                self._worker.start()

    def _run(self, cancelled: threading.Event) -> None:
        while not cancelled.wait(self.delay):
            self.flush()
            with self._lock:
                if cancelled.is_set():
                    return
                if not self._pending:
                    self._worker = None
                    return

    def flush(self) -> None:
        """Write everything queued so far, on the calling thread."""
        with self._io_lock:
            with self._lock:
                jobs, self._pending = self._pending, {}
            for key, job in jobs.items():
                try:
                    job()
                # Whatever one job raises must neither cost the jobs after it
                # nor end the writer thread.
                except Exception:
                    log.exception("Deferred write '%s' failed", key)

    def discard(self) -> None:
        """Forget what is queued and retire the worker waiting to write it."""
        with self._lock:
            self._pending.clear()
            self._cancel.set()
            self._cancel = threading.Event()
            self._worker = None


writer = DeferredWriter()


def flush_pending_writes() -> None:
    writer.flush()
