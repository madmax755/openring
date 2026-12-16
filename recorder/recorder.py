"""
recorder.py — records Ring RTSP streams to disk on motion/ding events.

Settings are read from a shared JSON file (written by the webapp) on each event,
so changes take effect immediately without restarting the container.

On an event the recorder first opens an RTSP hold on ring-mqtt, which starts
the camera's wake-up within milliseconds, then records through go2rtc's HTTP
MP4 endpoint — go2rtc is already running, while a freshly spawned ffmpeg takes
up to 10 s just to load on a swapping Pi Zero. ffmpeg is the fallback when
go2rtc is not there.

Clips are written under a hidden temporary name and renamed once ffmpeg has
finished them, so the recordings browser (which lists *.mp4) never shows a
half-written or broken file.
"""

import base64
import fcntl
import heapq
import http.client
import io
import json
import logging
import math
import os
import queue
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from types import FrameType
from typing import IO, Literal, Self, TypedDict
from urllib.parse import quote, unquote, urlencode, urlsplit

import paho.mqtt.client as mqtt
from paho.mqtt.properties import Properties
from paho.mqtt.reasoncodes import ReasonCode

log = logging.getLogger("openring.recorder")

MQTT_HOST = os.getenv("MQTT_HOST", "mosquitto")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
RTSP_HOST = os.getenv("RTSP_HOST", "ring-mqtt")
RTSP_PORT = int(os.getenv("RTSP_PORT", "8554"))
RTSP_USER_ENV = os.getenv("RTSP_USER", "")
RTSP_PASS_ENV = os.getenv("RTSP_PASS", "")
RING_MQTT_CONFIG = Path(os.getenv("RING_MQTT_CONFIG", "/ring-mqtt-data/config.json"))
VIDEO_PATH = Path(os.getenv("VIDEO_PATH", "/videos"))
SETTINGS_FILE = Path(os.getenv("SETTINGS_FILE", "/app/data/settings.json"))
GO2RTC_URL = os.getenv("GO2RTC_URL", "http://go2rtc:1984")
GO2RTC_CONFIG = Path(os.getenv("GO2RTC_CONFIG", "/config/go2rtc.yaml"))


def rtsp_credentials() -> tuple[str, str]:
    """Read livestream credentials from ring-mqtt config (preferred) or env vars.

    ring-mqtt owns these credentials and runs its RTSP server unauthenticated
    when they are unset — they are not the Ring account login.
    """
    if RING_MQTT_CONFIG.exists():
        try:
            cfg = json.loads(RING_MQTT_CONFIG.read_text())
        except OSError, ValueError:  # unreadable, or not JSON / not UTF-8
            cfg = None
        if isinstance(cfg, dict):
            user = cfg.get("livestream_user", "")
            passwd = cfg.get("livestream_pass", "")
            if user and passwd and isinstance(user, str) and isinstance(passwd, str):
                return user, passwd
    return RTSP_USER_ENV, RTSP_PASS_ENV


@dataclass
class _State:
    """What the recorder learns while it runs, in one place rather than in
    module globals rebound from functions."""

    # Set once a reservation turned out too small; from then on clips use
    # +faststart, which cannot overflow. See _mux_args.
    reserve_overflowed: bool = False
    # (mtime_ns, size, inode) of go2rtc.yaml and the device_id → stream it gave.
    streams_cache: tuple[tuple[int, int, int], dict[str, str]] | None = None
    remux_started: bool = False
    # The broker was unreachable: say so once per outage, not once per retry.
    connect_failed: bool = False
    # Number of the signal that asked us to stop, 0 while none has.
    shutdown_signal: int = 0


_state = _State()

# Running ffmpeg per device — what a shutdown has to stop.
_active: dict[str, subprocess.Popen[bytes]] = {}
# Devices with a recording job in flight, from the moment it is accepted until
# its last retry ends. _active alone left gaps — before the worker thread had
# started ffmpeg, and during the sleep between retries — in which a second
# event (motion and ding arrive together on a doorbell press) started a second
# ffmpeg on the same stream.
_busy: set[str] = set()
# Latest event that arrived while its device was already recording:
# device_id → (arrival on _clock, kind). The worker turns it into a follow-up
# clip when the running one ends before that event's own duration is covered.
_pending: dict[str, tuple[float, str]] = {}
# device_id → when (on _clock) the visit its running clips belong to began.
_visit_start: dict[str, float] = {}
_lock = threading.Lock()
# Set on SIGTERM/SIGINT: no new recordings, no retries, running clips are
# finalised.
_stopping = threading.Event()
# Indirection so tests can move time without patching the time module.
_clock: Callable[[], float] = time.monotonic


class Settings(TypedDict):
    """The settings the recorder reads from the webapp's settings file."""

    record_motion: bool
    record_ding: bool
    record_duration: int
    retention_days: int
    disabled_cameras: list[str]


SETTINGS_DEFAULTS: Settings = {
    "record_motion": True,
    "record_ding": True,
    "record_duration": 60,
    "retention_days": 30,
    "disabled_cameras": [],
}


def load_settings() -> dict[str, object]:
    """The defaults, overlaid with the settings file.

    The file is JSON the user can edit by hand, so the values are whatever it
    holds; readers check what they use (see _int_setting).
    """
    try:
        stored = json.loads(SETTINGS_FILE.read_text()) if SETTINGS_FILE.exists() else {}
    except OSError, ValueError:  # unreadable, or not JSON / not UTF-8
        stored = {}
    if not isinstance(stored, dict):
        stored = {}
    return {**SETTINGS_DEFAULTS, **stored}


def _int_setting(
    settings: Mapping[str, object],
    key: Literal["record_duration", "retention_days"],
    lo: int,
    hi: int,
) -> int:
    """A numeric setting, clamped. A hand-edited "60s" or null used to raise
    out of record() and stop every recording until the file was fixed."""
    raw = settings.get(key)
    value = SETTINGS_DEFAULTS[key]
    if isinstance(raw, (str, int, float)):
        with suppress(ValueError, OverflowError):  # "1 min", NaN, Infinity
            value = int(raw)
    return max(lo, min(hi, value))


def rtsp_url(device_id: str) -> str:
    """Build the RTSP URL, percent-encoding the credentials.

    An unescaped '@' (as in an email address) or ':' in the userinfo yields a
    URL ffmpeg cannot parse.
    """
    user, passwd = rtsp_credentials()
    userinfo = f"{quote(user, safe='')}:{quote(passwd, safe='')}@" if user or passwd else ""
    return f"rtsp://{userinfo}{RTSP_HOST}:{RTSP_PORT}/{device_id}_live"


RECORD_ATTEMPTS = 3
WAKE_TIMEOUT = int(os.getenv("STREAM_WAKE_TIMEOUT", "60"))  # seconds
RETRY_DELAY = 4  # Ring needs a moment to bring the stream up
MIN_CLIP_BYTES = 32 * 1024  # smaller than this is not real video
MIN_FREE_BYTES = 512 * 1024 * 1024  # refuse to fill the disk completely
MAX_EVICT_CLIPS = 50  # most clips one event may delete to make room
STDERR_TAIL = 4096  # bytes of ffmpeg output kept for the log
PART_SUFFIX = ".part"
STALE_AFTER = 15 * 60  # untouched this long = not being written
SWEEP_INTERVAL = 3600
MAX_FOLLOW_UPS = 2  # extra clips one chain of events may add
MIN_FOLLOW_UP = 5  # seconds; less is not worth waking the camera
# One doorbell visit: motion as the visitor walks up, the ding seconds later.
# The webapp merges both into one event within the same window (its
# EVENT_MERGE_WINDOW); here an event within it of the visit's first one is
# part of the visit the running clip is recording.
try:
    VISIT_WINDOW = max(0, int(os.getenv("EVENT_MERGE_WINDOW", "") or 60))
except ValueError:
    VISIT_WINDOW = 60
# A clip that ran on for this long after an event of the same visit has shown
# the visitor at the door: that event gets no clip of its own. Capped at the
# clip length, so short clips still follow up a late ding.
VISIT_COVERAGE = 30
STOP_GRACE = 6  # seconds for ffmpeg to finalise on shutdown;
# docker stop sends SIGKILL after 10

# Space reserved at the front of each clip for its index (moov), see _mux_args.
# Measured with ffmpeg 7.0: 0.6 KB/s for 20 fps H.264 + AAC, 2.1 KB/s for a
# deliberately bad case (60 fps with B-frames, 10 ms Opus, every timestamp
# jittered). The unused remainder stays in the file as padding.
MOOV_RESERVE_BASE = 32 * 1024
MOOV_RESERVE_PER_SEC = 4 * 1024

_DEVICE_ID = re.compile(r"[A-Za-z0-9_-]+")
_USERINFO = re.compile(r"(rtsp://)[^/@\s]+@")


def free_bytes(path: Path) -> int:
    """Free space on the recordings volume, or -1 if it cannot be determined."""
    try:
        stat = os.statvfs(path)
        return stat.f_bavail * stat.f_frsize
    except OSError:
        return -1


def _delete_unbookmarked(path: Path) -> bool:
    # The webapp locks the same clip when changing its bookmark.
    # NFS requires a writable descriptor for LOCK_EX. r+b preserves the video.
    with path.open("r+b") as clip:
        fcntl.flock(clip, fcntl.LOCK_EX)
        # Only a confirmed missing marker permits deletion, even on a flaky NAS.
        try:
            path.with_suffix(".mp4.bookmark").lstat()
        except FileNotFoundError:
            path.unlink()
            return True
        return False


def _all_clips() -> Iterator[tuple[float, int, Path]]:
    """Yield (mtime, size, path) for every evictable finished clip."""
    try:
        device_dirs = [d for d in os.scandir(VIDEO_PATH) if d.is_dir()]
    except OSError:
        return
    for device_dir in device_dirs:
        try:
            with os.scandir(device_dir.path) as entries:
                for entry in entries:
                    if not entry.name.endswith(".mp4") or entry.name.startswith("."):
                        continue
                    try:
                        stat = entry.stat()
                    except OSError:
                        continue
                    if not Path(entry.path + ".bookmark").exists():
                        yield stat.st_mtime, stat.st_size, Path(entry.path)
        except OSError:
            continue


_room_lock = threading.Lock()


def make_room(device_id: str) -> bool:
    """Ensure MIN_FREE_BYTES are free, deleting the oldest clips if necessary.

    A doorbell recorder that silently stops recording when the disk fills up is
    worse than one that drops its oldest clip. Nothing is deleted unless the
    deletion is enough to get back above the limit: when something other than
    recordings has filled the disk, wiping clips would lose them and still not
    record.
    """
    with _room_lock:
        free = free_bytes(VIDEO_PATH)
        if free < 0 or free >= MIN_FREE_BYTES:
            return True
        needed = MIN_FREE_BYTES - free
        # nsmallest keeps only the candidates in memory, not every clip.
        oldest = heapq.nsmallest(MAX_EVICT_CLIPS, _all_clips(), key=lambda c: c[0])
        plan, reclaim = [], 0
        for _, size, path in oldest:
            plan.append(path)
            reclaim += size
            if reclaim >= needed:
                break
        if reclaim < needed:
            log.error(
                "[%s] only %s MB free and the %s oldest clips would free just %s MB"
                " — not recording",
                device_id,
                free // 1024 // 1024,
                len(plan),
                reclaim // 1024 // 1024,
            )
            return False
        deleted = 0
        for path in plan:
            try:
                deleted += _delete_unbookmarked(path)
            except OSError as exc:
                log.warning("[%s] could not delete %s: %s", device_id, path.name, exc)
        log.warning(
            "[%s] only %s MB free — deleted the %s oldest clips (%s MB), oldest was %s/%s",
            device_id,
            free // 1024 // 1024,
            deleted,
            reclaim // 1024 // 1024,
            plan[0].parent.name,
            plan[0].name,
        )
        free = free_bytes(VIDEO_PATH)
        if 0 <= free < MIN_FREE_BYTES:
            log.error("[%s] still only %s MB free — not recording", device_id, free // 1024 // 1024)
            return False
        return True


def _part_path(out: Path) -> Path:
    """Where a clip lives while ffmpeg writes it.

    Hidden and not *.mp4, so the webapp neither lists nor serves it.
    """
    return out.with_name(f".{out.name}{PART_SUFFIX}")


def _has_front_index(path: Path) -> bool:
    """True if the MP4's index (moov) is complete and precedes the media.

    That is what lets a browser start playing and seek with Range requests. A
    killed ffmpeg leaves the reserved space empty, which fails this check.
    """
    try:
        with path.open("rb") as f:
            size_on_disk = os.fstat(f.fileno()).st_size
            pos = 0
            for _ in range(8):  # ftyp, moov, … — never many
                f.seek(pos)
                header = f.read(16)
                if len(header) < 8:
                    return False
                size, kind = int.from_bytes(header[:4], "big"), header[4:8]
                if size == 1 and len(header) == 16:  # 64-bit size follows
                    size = int.from_bytes(header[8:16], "big")
                if kind == b"moov":
                    return size >= 8 and pos + size <= size_on_disk
                if kind == b"mdat" or size < 8:
                    return False
                pos += size
    except OSError:
        pass
    return False


def _mux_args(duration: int) -> list[str]:
    """Options that put the index (moov) at the front of the file.

    Without it the browser player shows the first frame and stalls, because the
    index sits behind all the media. "+faststart" gets there by rewriting the
    whole clip once recording ends — measured: 23 MB written and 12 MB read
    back for a 12 MB clip, which hurts on an SD card or USB disk. Reserving
    space up front gives the same layout (ftyp, moov, padding, mdat) in a
    single pass.
    """
    if _state.reserve_overflowed:
        return ["-movflags", "+faststart"]
    return ["-moov_size", str(MOOV_RESERVE_BASE + duration * MOOV_RESERVE_PER_SEC)]


def _input_args(device_id: str) -> list[str]:
    return [
        "-rtsp_transport",
        "tcp",
        # Socket timeout. It also bounds the wait for ring-mqtt's DESCRIBE
        # answer, which comes only once the camera sends video — over 20 s for
        # a waking battery doorbell, so 15 s made every attempt fail.
        "-timeout",
        str(WAKE_TIMEOUT * 1_000_000),
        "-i",
        rtsp_url(device_id),
    ]


def _drain(stream: IO[bytes] | None, tail: bytearray) -> None:
    """Read ffmpeg's stderr to EOF, keeping only the last STDERR_TAIL bytes.

    communicate() buffered all of it: a stream with broken timestamps logs a
    warning per packet, megabytes over a long clip, on a host with 463 MB.
    """
    if stream is None:
        return
    # read1 returns what has arrived instead of waiting for a full chunk.
    read = stream.read1 if isinstance(stream, io.BufferedIOBase) else stream.read
    with suppress(OSError, ValueError):
        while True:
            chunk = read(4096)
            if not chunk:
                return
            tail += chunk
            if len(tail) > STDERR_TAIL:
                del tail[:-STDERR_TAIL]


def _start_drain(proc: subprocess.Popen[bytes]) -> tuple[threading.Thread, bytearray]:
    """Drain the process's stderr on a thread; the bytearray gets its tail."""
    tail = bytearray()
    drain = threading.Thread(target=_drain, args=(proc.stderr, tail), daemon=True)
    drain.start()
    return drain, tail


def _discard(path: Path) -> None:
    with suppress(OSError):
        path.unlink(missing_ok=True)


def _note_overflow(stderr: str, device_id: str) -> None:
    if "reserved_moov_size is too small" in stderr and not _state.reserve_overflowed:
        _state.reserve_overflowed = True
        log.warning(
            "[%s] index did not fit the reserved space — switching to +faststart", device_id
        )


def _fsync(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _finish(part: Path, out: Path) -> tuple[bool, str]:
    """Validate a temporary clip and move it to its final name."""
    # A zero-exit ffmpeg can still leave an empty file when the stream drops
    # immediately — that used to be logged as "saved".
    try:
        size = part.stat().st_size
    except OSError:
        return False, "no file was written"
    if size < MIN_CLIP_BYTES:
        _discard(part)
        return False, "clip was empty"
    if not _has_front_index(part):
        _discard(part)
        return False, "clip has no index"
    try:
        # Flush before the rename: after a power cut a renamed but unflushed
        # file can come back empty under its final name.
        _fsync(part)
        part.replace(out)
    except OSError as exc:
        _discard(part)
        return False, f"could not save clip: {exc}"
    return True, ""


# device_id → monotonic time the running ffmpeg's file first had data, for the
# latency log. A side channel so run_ffmpeg keeps its signature.
_first_byte: dict[str, float] = {}


def _wait_for_ffmpeg(
    proc: subprocess.Popen[bytes], device_id: str, part: Path, deadline: float
) -> bool:
    """Wait for ffmpeg to exit; False if it is still running at the deadline."""
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        if device_id in _first_byte:
            try:
                proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                return False
            return True
        # Until data arrives, look at the file twice a second — that moment
        # is what the latency log reports.
        try:
            proc.wait(timeout=min(0.5, remaining))
        except subprocess.TimeoutExpired:
            with suppress(OSError):
                if part.stat().st_size > 0:
                    _first_byte[device_id] = time.monotonic()
        else:
            return True


def run_ffmpeg(device_id: str, out: Path, duration: int) -> tuple[bool, str]:
    """Record one clip. Returns (ok, reason) — the reason is empty on success."""
    part = _part_path(out)
    cmd = [
        "ffmpeg",
        "-loglevel",
        "warning",
        *_input_args(device_id),
        "-t",
        str(duration),
        "-c",
        "copy",
        *_mux_args(duration),
        # The temporary name has no extension ffmpeg could pick a format from.
        "-f",
        "mp4",
        "-y",
        str(part),
    ]
    try:
        # stdin is /dev/null rather than "-nostdin": ffmpeg 7.0 only notices
        # SIGTERM while it polls stdin, and with -nostdin records on to the end.
        proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
        )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return False, f"could not start ffmpeg: {exc}"

    drain, tail = _start_drain(proc)
    with _lock:
        _active[device_id] = proc
        # A shutdown that began before this was registered has not seen it.
        if _stopping.is_set():
            proc.terminate()
    timed_out = False
    # Wall-clock bound: -t alone does not save us if the input never opens.
    deadline = time.monotonic() + duration + WAKE_TIMEOUT + 15
    try:
        if not _wait_for_ffmpeg(proc, device_id, part, deadline):
            timed_out = True
            proc.kill()
            proc.wait()
    finally:
        with _lock:
            _active.pop(device_id, None)
    drain.join(timeout=5)
    stderr = bytes(tail).decode(errors="replace")

    if timed_out:
        _discard(part)
        return False, "ffmpeg overran its time limit and was killed"

    # ffmpeg exits 255 when stopped by SIGTERM but still finalises the file, so
    # on shutdown the clip is judged by its content rather than the exit code.
    if proc.returncode != 0 and not _stopping.is_set():
        _note_overflow(stderr, device_id)
        _discard(part)
        detail = stderr.strip().splitlines()
        # ffmpeg quotes the input URL, password included, in its errors.
        reason = _USERINFO.sub(r"\1***@", detail[-1]) if detail else ""
        return False, reason or f"exit code {proc.returncode}"
    return _finish(part, out)


# ── go2rtc ────────────────────────────────────────────────────────────────────

_STREAM_KEY = re.compile(r"""^(\s+)(?:"([^"]+)"|'([^']+)'|([^\s#:'"][^\s#:]*))\s*:(.*)$""")
_RING_SOURCE = re.compile(r"/([A-Za-z0-9_-]+)_live\b")


def go2rtc_streams() -> dict[str, str]:
    """device_id → go2rtc stream name, from go2rtc.yaml.

    The webapp writes one line per camera, "  <name>: rtsp://…:8554/<id>_live".
    Parsed by hand: the recorder has no YAML library, and the subset the
    webapp writes (plus a source given as a list) is all it needs. Cached until
    the file changes, as this is consulted on every event.
    """
    try:
        st = GO2RTC_CONFIG.stat()
    except OSError:
        return {}
    key = (st.st_mtime_ns, st.st_size, st.st_ino)
    cached = _state.streams_cache
    if cached is not None and cached[0] == key:
        return cached[1]
    try:
        text = GO2RTC_CONFIG.read_text()
    except OSError, UnicodeDecodeError:
        return {}  # not cached: the next event tries again

    found: dict[str, str] = {}
    in_streams, indent, name = False, None, None
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not line[0].isspace():  # a top-level key
            in_streams = re.match(r"streams\s*:\s*(#.*)?$", line) is not None
            indent = name = None
            continue
        if not in_streams:
            continue
        m = _STREAM_KEY.match(line)
        if m and (indent is None or len(m.group(1)) == indent):
            indent = len(m.group(1))
            name = m.group(2) or m.group(3) or m.group(4)
            value = m.group(5)
        elif indent is not None and len(line) - len(line.lstrip()) > indent:
            value = line  # a list item of `name`
        else:
            continue
        src = _RING_SOURCE.search(value.split(" #")[0])
        if name and src and src.group(1) not in found:
            found[src.group(1)] = name
    _state.streams_cache = (key, found)
    return found


class RtspHold:
    """A DESCRIBE-only RTSP session on ring-mqtt that wakes a camera and keeps
    its stream up for the length of a recording.

    The same technique as the webapp's RtspHold, with blocking sockets on a
    thread instead of asyncio. ring-mqtt starts the camera on DESCRIBE and
    answers only once video flows, counting the connection as a viewer until
    it closes. Opening it straight from the MQTT event lets Ring's wake-up run
    while everything else (disk checks, go2rtc, or a cold ffmpeg) gets ready;
    go2rtc on its own gives ring-mqtt only 5 s, too little for a sleeping
    battery camera.
    """

    KEEPALIVE_INTERVAL = 2.0  # ring-mqtt drops a client idle for 5 s
    RETRY_BACKOFF = 1.0
    RETRY_BACKOFF_MAX = 5.0

    def __init__(self, device_id: str) -> None:
        self.device_id = device_id
        self.up_at: float | None = None  # time.monotonic() of the 200 answer
        self.problem = ""
        self._sock: socket.socket | None = None
        self._closed = False
        self._settled = threading.Event()  # up, or given up
        self._ended = threading.Event()  # the connection is gone
        self._sock_lock = threading.Lock()

    def start(self) -> Self:
        with _lock:
            _holds.add(self)
        threading.Thread(target=self._run, daemon=True).start()
        return self

    @property
    def is_open(self) -> bool:
        return self.up_at is not None and not self._ended.is_set()

    @property
    def ended(self) -> bool:
        """The connection is gone (or never came up)."""
        return self._ended.is_set()

    @property
    def failed(self) -> bool:
        return self._settled.is_set() and self.up_at is None

    def wait(self, timeout: float) -> bool:
        """True once the stream is up; False on failure, timeout or shutdown."""
        deadline = time.monotonic() + timeout
        while not self._settled.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0 or _stopping.is_set():
                return False
            self._settled.wait(min(0.2, remaining))
        return self.is_open

    def close(self) -> None:
        with self._sock_lock:
            self._closed = True
            sock, self._sock = self._sock, None
        if sock is not None:
            with suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)  # wakes the thread's recv
            sock.close()
        self._settled.set()
        with _lock:
            _holds.discard(self)

    def _request(self, method: str, url: str, cseq: int, auth: str) -> bytes:
        extra = "Accept: application/sdp\r\n" if method == "DESCRIBE" else ""
        return (
            f"{method} {url} RTSP/1.0\r\nCSeq: {cseq}\r\n"
            f"User-Agent: ring-off-recorder\r\n{extra}{auth}\r\n"
        ).encode()

    def _run(self) -> None:
        try:
            self._hold()
        except OSError as exc:  # the connection broke, or close() pulled it away
            self.problem = f"{exc!r}"
        except Exception as exc:  # never kill the thread silently
            log.exception("[%s] stream hold failed", self.device_id)
            self.problem = f"{exc!r}"
        finally:
            self._ended.set()
            self.close()

    def _hold(self) -> None:
        parts = urlsplit(rtsp_url(self.device_id))
        host, port = parts.hostname or RTSP_HOST, parts.port or 554
        url = f"rtsp://{host}:{port}{parts.path}"
        auth = ""
        if parts.username or parts.password:
            pair = f"{unquote(parts.username or '')}:{unquote(parts.password or '')}"
            auth = f"Authorization: Basic {base64.b64encode(pair.encode()).decode()}\r\n"

        started = time.monotonic()
        deadline = started + WAKE_TIMEOUT
        attempt = 0
        while True:
            problem, retry = self._describe(host, port, url, auth, deadline)
            if not problem:
                break
            attempt += 1
            delay = min(attempt * self.RETRY_BACKOFF, self.RETRY_BACKOFF_MAX)
            if (
                not retry
                or self._closed
                or _stopping.is_set()
                or time.monotonic() + delay >= deadline
            ):
                self.problem = problem
                return
            # ring-mqtt answers 404 when its stream source failed to start,
            # typically while the previous stream is still being torn down.
            if _stopping.wait(delay):
                return

        self.up_at = time.monotonic()
        self._settled.set()
        cseq, last_sent = 2, time.monotonic()
        sock = self._sock
        if sock is None:
            return
        sock.settimeout(self.KEEPALIVE_INTERVAL)
        while not self._closed:
            try:
                # The SDP body and OPTIONS replies are of no interest; reading
                # them keeps the server from blocking on a full socket.
                if not sock.recv(65536):
                    self.problem = "ring-mqtt closed the stream"
                    return
            except TimeoutError:
                pass
            if time.monotonic() - last_sent >= self.KEEPALIVE_INTERVAL:
                sock.sendall(self._request("OPTIONS", url, cseq, auth))
                cseq, last_sent = cseq + 1, time.monotonic()

    def _describe(
        self, host: str, port: int, url: str, auth: str, deadline: float
    ) -> tuple[str, bool]:
        """One DESCRIBE on a fresh connection: ("", _) once the stream is up,
        otherwise (what went wrong, whether trying again could help)."""
        try:
            sock = socket.create_connection(
                (host, port), timeout=max(0.1, min(5, deadline - time.monotonic()))
            )
        except OSError as exc:
            # ring-mqtt itself is not there; waiting will not change that.
            return f"cannot connect: {exc}", False
        with self._sock_lock:
            if self._closed:
                sock.close()
                return "closed", False
            self._sock = sock
        try:
            status = self._status_line(sock, url, auth, deadline)
        except TimeoutError:
            return f"no answer within {WAKE_TIMEOUT}s", False
        except OSError as exc:
            return f"connection lost: {exc}", True
        if status.startswith(b"RTSP/1.0 200"):
            return "", False
        with self._sock_lock:
            self._sock = None
        sock.close()
        return self._refusal(status)

    def _status_line(self, sock: socket.socket, url: str, auth: str, deadline: float) -> bytes:
        """Send DESCRIBE; what has arrived once the status line is complete."""
        sock.sendall(self._request("DESCRIBE", url, 1, auth))
        status = b""
        while b"\n" not in status:
            sock.settimeout(max(0.1, deadline - time.monotonic()))
            chunk = sock.recv(1024)
            if not chunk:
                break
            status += chunk
        return status

    @staticmethod
    def _refusal(status: bytes) -> tuple[str, bool]:
        """(what went wrong, whether trying again could help) for a non-200."""
        if not status:
            return "connection closed without an answer", True
        text = status.split(b"\r\n")[0].decode(errors="replace").strip()
        # Wrong credentials do not fix themselves within a minute.
        return text, not status.startswith((b"RTSP/1.0 401", b"RTSP/1.0 403"))


# Open holds and go2rtc downloads — what a shutdown has to close.
_holds: set[RtspHold] = set()
_downloads: dict[str, socket.socket] = {}
GO2RTC_CHUNK = 256 * 1024  # few, large writes: kinder to an SD card


@dataclass
class Timing:
    """How one recording attempt went, for the latency log."""

    via: str = "?"  # "go2rtc" or "ffmpeg"
    first_byte: float | None = None  # time.monotonic() of the clip's first data
    fragmented: bool = False  # go2rtc's fragmented MP4, worth a remux


@dataclass
class Job:
    """One recording job: a clip and its follow-ups, sharing a hold."""

    hold: RtspHold
    event_at: float  # time.monotonic() of the event the current clip is for
    timing: Timing = field(default_factory=Timing)  # of the latest attempt


def _trim_to_complete_boxes(path: Path) -> None:
    """Cut a fragmented MP4 after its last complete top-level box.

    A download that ends early (dropped connection, shutdown, time limit)
    stops mid-fragment. Players mostly cope, but a clean end is cheap: only
    the box headers are read.
    """
    with suppress(OSError), path.open("r+b") as f:
        size = os.fstat(f.fileno()).st_size
        pos = 0
        while pos + 8 <= size:
            f.seek(pos)
            header = f.read(16)
            box = int.from_bytes(header[:4], "big")
            if box == 1 and len(header) == 16:
                box = int.from_bytes(header[8:16], "big")
            if box < 8 or pos + box > size:
                break
            pos += box
        if pos < size:
            f.truncate(pos)


def _go2rtc_request(
    device_id: str, stream: str, duration: int
) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse] | None:
    """Ask go2rtc for the clip; None (logged) if go2rtc cannot be reached.

    The socket is registered in _downloads, for the caller to remove.
    """
    target = urlsplit(GO2RTC_URL)
    conn_cls = (
        http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
    )
    path = (
        target.path.rstrip("/")
        + "/api/stream.mp4?"
        + urlencode({"src": stream, "duration": duration})
    )
    conn = conn_cls(target.hostname or "go2rtc", target.port, timeout=5)
    try:
        conn.request("GET", path)
        sock = conn.sock
        # The stream is up (the hold said so), but go2rtc still has to connect
        # to ring-mqtt and wait for a keyframe before its first byte.
        sock.settimeout(WAKE_TIMEOUT)
        with _lock:
            _downloads[device_id] = sock
            if _stopping.is_set():
                sock.shutdown(socket.SHUT_RDWR)
        resp = conn.getresponse()
    except (OSError, http.client.HTTPException) as exc:
        conn.close()
        with _lock:
            _downloads.pop(device_id, None)
        log.warning("[%s] go2rtc not available (%s) — using ffmpeg", device_id, exc)
        return None
    return conn, resp


def _download(resp: http.client.HTTPResponse, part: Path, duration: int, timing: Timing) -> str:
    """Write the response body to `part`. Returns why it ended early, or ""."""
    deadline = time.monotonic() + duration + WAKE_TIMEOUT + 15
    with part.open("wb", buffering=GO2RTC_CHUNK) as f:
        while True:
            if time.monotonic() > deadline:
                return "cut at the time limit"
            try:
                chunk = resp.read1(GO2RTC_CHUNK)
            except TimeoutError:
                return "go2rtc stalled"
            except (OSError, ValueError, http.client.HTTPException) as exc:
                return "stopped" if _stopping.is_set() else f"connection lost: {exc}"
            if not chunk:
                return ""
            if timing.first_byte is None:
                timing.first_byte = time.monotonic()
            f.write(chunk)


def run_go2rtc(
    device_id: str, stream: str, out: Path, duration: int, timing: Timing
) -> tuple[bool, str] | None:
    """Record one clip from go2rtc's MP4 endpoint.

    Returns (ok, reason) like run_ffmpeg, or None when go2rtc cannot serve the
    stream at all (not running, unknown stream, error status) so the caller
    falls back to ffmpeg. http.client rather than urllib.request: shutdown
    needs the socket, to end a download that is blocked in recv.
    """
    opened = _go2rtc_request(device_id, stream, duration)
    if opened is None:
        return None
    conn, resp = opened

    part = _part_path(out)
    try:
        if resp.status != 200:
            body = resp.read(200).decode(errors="replace").strip()
            log.warning(
                "[%s] go2rtc answered %s for '%s' (%s) — using ffmpeg",
                device_id,
                resp.status,
                stream,
                body,
            )
            return None
        note = _download(resp, part, duration, timing)
    except OSError as exc:
        _discard(part)
        return False, f"could not write clip: {exc}"
    finally:
        with _lock:
            _downloads.pop(device_id, None)
        conn.close()

    if note:
        log.warning("[%s] go2rtc download ended early: %s", device_id, note)
        _trim_to_complete_boxes(part)
    ok, reason = _finish(part, out)
    if ok:
        timing.fragmented = True
    return ok, (f"{reason} ({note})" if note and reason else reason)


def capture(device_id: str, out: Path, duration: int, job: Job) -> tuple[bool, str]:
    """One recording attempt: go2rtc once the camera is awake, else ffmpeg."""
    timing = job.timing = Timing()
    hold = job.hold
    if hold.failed or hold.ended:
        # The stream went away (or never came up): wake it again for this attempt.
        hold.close()
        hold = job.hold = RtspHold(device_id).start()

    stream = go2rtc_streams().get(device_id)
    if stream:
        if hold.wait(WAKE_TIMEOUT):
            result = run_go2rtc(device_id, stream, out, duration, timing)
            if result is not None:
                timing.via = "go2rtc"
                return result
        elif not _stopping.is_set():
            log.warning(
                "[%s] camera did not wake (%s) — trying ffmpeg",
                device_id,
                hold.problem or "timeout",
            )
    if _stopping.is_set():
        return False, "shutting down"
    # No go2rtc stream for this camera: ffmpeg starts at once, so its slow
    # start-up overlaps the wake-up the hold is already driving.
    _first_byte.pop(device_id, None)
    ok, reason = run_ffmpeg(device_id, out, duration)
    timing.via = "ffmpeg"
    if device_id in _first_byte:
        timing.first_byte = _first_byte.pop(device_id)
    return ok, reason


def _log_latency(device_id: str, job: Job) -> None:
    """event → stream up → first byte, so a clip's head start can be judged."""
    event_at, timing = job.event_at, job.timing
    up = job.hold.up_at
    if up is None:
        up_text = "stream up: no"
    elif up < event_at:
        up_text = "stream already up"
    else:
        up_text = f"stream up +{up - event_at:.1f}s"
    first = timing.first_byte
    first_text = "first byte: unknown" if first is None else f"first byte +{first - event_at:.1f}s"
    log.info("[%s] latency from event: %s, %s (%s)", device_id, up_text, first_text, timing.via)


# ── Remux of go2rtc clips ─────────────────────────────────────────────────────

_remux_queue: queue.Queue[tuple[Path, int]] = queue.Queue()
_remuxing: set[subprocess.Popen[bytes]] = set()
REMUX_TIMEOUT = 600


def _low_priority() -> list[str]:
    cmd = ["nice", "-n", "19"] if shutil.which("nice") else []
    # Idle I/O class: the SD card / USB disk is shared with live recordings.
    if shutil.which("ionice"):
        cmd += ["ionice", "-c", "3"]
    return cmd


def remux(out: Path, duration: int) -> bool:
    """Rewrite a fragmented go2rtc clip with a single front index.

    Chromium plays and seeks fragmented MP4 fine; Safari's seeking in it is
    not known to be reliable. The original stays unless the rewrite is
    complete and sound, and the clip keeps its timestamp (the webapp shows the
    mtime as the recording time).
    """
    try:
        before = out.stat()
    except OSError:
        return False  # deleted meanwhile
    tmp = out.with_name(f".{out.name}.remux{PART_SUFFIX}")
    result = _run_remux(out, tmp, duration)
    if result is None:
        return False
    problem = _remux_problem(out, tmp, before.st_size, *result)
    if not problem:
        problem = _swap_in(tmp, out, before)
        if not problem:
            return True
    _discard(tmp)
    if not _stopping.is_set():
        log.warning("remux of %s skipped, keeping the fragmented clip: %s", out.name, problem)
    return False


def _run_remux(out: Path, tmp: Path, duration: int) -> tuple[int, str] | None:
    """Run ffmpeg's rewrite of `out` into `tmp`: (exit code, stderr tail), or
    None (logged) if ffmpeg could not be started."""
    cmd = [
        *_low_priority(),
        "ffmpeg",
        "-loglevel",
        "error",
        "-i",
        str(out),
        "-c",
        "copy",
        *_mux_args(duration),
        "-f",
        "mp4",
        "-y",
        str(tmp),
    ]
    try:
        proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
        )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        log.warning("remux of %s not possible: %s", out.name, exc)
        return None
    drain, tail = _start_drain(proc)
    with _lock:
        _remuxing.add(proc)
        if _stopping.is_set():
            proc.terminate()
    try:
        proc.wait(timeout=REMUX_TIMEOUT)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    finally:
        with _lock:
            _remuxing.discard(proc)
    drain.join(timeout=5)
    return proc.returncode, bytes(tail).decode(errors="replace")


def _remux_problem(out: Path, tmp: Path, original_size: int, returncode: int, stderr: str) -> str:
    """What is wrong with the rewritten clip, or "" if it is sound."""
    if returncode != 0:
        _note_overflow(stderr, out.parent.name)
        return (stderr.strip().splitlines() or [f"exit code {returncode}"])[-1]
    try:
        size = tmp.stat().st_size
    except OSError:
        size = 0
    # Same packets, one index instead of one per fragment: a much smaller
    # result means something was dropped.
    if size < original_size * 0.9:
        return f"result too small ({size} of {original_size} bytes)"
    if not _has_front_index(tmp):
        return "result has no front index"
    return ""


def _swap_in(tmp: Path, out: Path, before: os.stat_result) -> str:
    """Replace `out` by `tmp`, keeping its timestamp, unless `out` changed
    since `before`. Returns what stopped it, or "" once done."""
    try:
        now = out.stat()
        if (now.st_ino, now.st_size, now.st_mtime_ns) != (
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
        ):
            return "clip changed meanwhile"
        os.utime(tmp, ns=(before.st_atime_ns, before.st_mtime_ns))
        _fsync(tmp)
        tmp.replace(out)
    except OSError as exc:
        return f"clip gone or not replaceable ({exc})"
    return ""


def _remux_worker() -> None:
    while not _stopping.is_set():
        try:
            out, duration = _remux_queue.get(timeout=1)
        except queue.Empty:
            continue
        # Never alongside a live recording: on the Pi the two would fight over
        # memory and the disk, and the recording matters more.
        while not _stopping.is_set():
            with _lock:
                if not _busy:
                    break
            _stopping.wait(2)
        if not _stopping.is_set():
            try:
                remux(out, duration)
            except Exception:  # one bad clip must not end the worker
                log.exception("remux of %s failed", out.name)


def schedule_remux(out: Path, duration: int) -> None:
    _remux_queue.put((out, duration))
    with _lock:
        if _state.remux_started:
            return
        _state.remux_started = True
    threading.Thread(target=_remux_worker, daemon=True).start()


def _release(device_id: str) -> None:
    with _lock:
        _busy.discard(device_id)
        _pending.pop(device_id, None)
        _visit_start.pop(device_id, None)


def _record_with_retries(device_id: str, out: Path, duration: int, job: Job) -> bool:
    for attempt in range(1, RECORD_ATTEMPTS + 1):
        ok, reason = capture(device_id, out, duration, job)
        if ok:
            # Defensive: a retention sweep or an external tool could have
            # removed it already, and this runs on a daemon thread where an
            # exception would vanish.
            size = out.stat().st_size // 1024 if out.exists() else 0
            log.info("[%s] saved %s (%s KB)", device_id, out.name, size)
            _log_latency(device_id, job)
            if job.timing.fragmented and not _stopping.is_set():
                schedule_remux(out, duration)
            return True
        if _stopping.is_set():
            log.warning("[%s] shutting down, %s not saved (%s)", device_id, out.name, reason)
            return False
        if attempt < RECORD_ATTEMPTS:
            log.warning("[%s] attempt %s failed (%s) — retrying", device_id, attempt, reason)
            if _stopping.wait(RETRY_DELAY):
                return False
        else:
            log.error("[%s] giving up after %s attempts: %s", device_id, RECORD_ATTEMPTS, reason)
    return False


def _follow_up(device_id: str, duration: int, saved: bool, done: int) -> tuple[int, str] | None:
    """Decide what the worker does after a clip: (seconds, kind) for a
    follow-up clip, or None — in which case the device is released.

    ffmpeg's -t is fixed when it starts, so a running clip cannot be extended.
    An event that arrives mid-recording instead gets a second clip covering the
    part of its own record_duration the first one missed. Motion and ding from
    one doorbell press arrive together and leave nothing worth a second clip.

    One visit is one clip where possible: an event of the same visit (within
    VISIT_WINDOW of its start) that the clip already showed for VISIT_COVERAGE
    seconds is covered, as the dashboard shows the visit as one event anyway.
    Only one that came too late for that gets the follow-up.

    Checking and releasing under one lock: an event landing in between would
    otherwise be parked in _pending with no worker left to pick it up.
    """
    with _lock:
        pending = _pending.pop(device_id, None)
        if pending and saved and done < MAX_FOLLOW_UPS and not _stopping.is_set():
            arrived, kind = pending
            now = _clock()
            visit = _visit_start.get(device_id, arrived)
            same_visit = arrived - visit <= VISIT_WINDOW
            covered = now - arrived >= min(VISIT_COVERAGE, duration)
            remaining = math.ceil(arrived + duration - now)
            if same_visit and covered:
                log.info(
                    "[%s] %s %.0fs into the visit is covered by this clip — no follow-up",
                    device_id,
                    kind,
                    arrived - visit,
                )
            elif remaining >= MIN_FOLLOW_UP:
                if not same_visit:
                    _visit_start[device_id] = arrived  # a visit of its own
                return min(remaining, duration), kind
        _busy.discard(device_id)
        _visit_start.pop(device_id, None)
        return None


def _record_job(device_id: str, kind: str, duration: int, hold: RtspHold, event_at: float) -> None:
    """Worker thread: one clip, plus follow-ups for events that arrive meanwhile.

    All disk work happens here rather than in the MQTT callback — a USB disk
    that has to spin up would stall the network loop for seconds. The camera
    is already waking meanwhile: record() opened the hold.
    """
    job = Job(hold=hold, event_at=event_at)
    length, follow_ups = duration, 0
    # _follow_up releases the device itself; releasing again afterwards could
    # clear the claim of a job that a new event has started in the meantime.
    released = False
    try:
        while True:
            cam_dir = VIDEO_PATH / device_id
            try:
                cam_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                log.error("[%s] cannot create %s: %s", device_id, cam_dir, exc)  # noqa: TRY400  expected I/O failure, the message says it all
                return
            if not make_room(device_id):
                return

            # Local time, so filenames line up with what the dashboard shows.
            # Set TZ on the container; without it a container clock is UTC.
            ts = datetime.now().astimezone().strftime("%Y%m%d_%H%M%S")
            out = cam_dir / f"{ts}_{kind}.mp4"
            log.info("[%s] %s → recording %s (%ss)", device_id, kind, out.name, length)
            saved = _record_with_retries(device_id, out, length, job)

            nxt = _follow_up(device_id, duration, saved, follow_ups)
            if nxt is None:
                released = True
                return
            length, kind = nxt
            job.event_at = time.monotonic()
            follow_ups += 1
    finally:
        # Closed before the release, so a new event never finds an old hold.
        job.hold.close()
        if not released:
            _release(device_id)


def record(device_id: str, kind: str) -> None:
    if _stopping.is_set():
        return
    # The id becomes a directory name and part of a URL, and the broker accepts
    # anonymous publishers: "ring/x/camera/../motion/state" must not write
    # outside the recordings folder.
    if kind not in ("motion", "ding") or not _DEVICE_ID.fullmatch(device_id):
        return

    settings = load_settings()

    if kind == "motion" and not settings.get("record_motion", True):
        log.info("[%s] motion recording disabled, skipping", device_id)
        return
    if kind == "ding" and not settings.get("record_ding", True):
        log.info("[%s] ding recording disabled, skipping", device_id)
        return
    # Cameras the user removed from the dashboard: their clips would pile up
    # (and a battery camera be woken) for something nobody looks at.
    disabled = settings.get("disabled_cameras")
    if isinstance(disabled, list) and device_id in disabled:
        log.info("[%s] camera is disabled, skipping", device_id)
        return

    duration = _int_setting(settings, "record_duration", 1, 3600)

    event_at = time.monotonic()
    with _lock:
        if device_id in _busy:
            # A ding outranks motion as the label of a follow-up clip.
            previous = _pending.get(device_id)
            if previous and previous[1] == "ding":
                kind = "ding"
            _pending[device_id] = (_clock(), kind)
            log.info("[%s] already recording, %s noted", device_id, kind)
            return
        _busy.add(device_id)
        _visit_start[device_id] = _clock()

    hold = None
    try:
        # First thing once the event is accepted: Ring's wake-up takes seconds,
        # and it should not wait for anything on this side.
        hold = RtspHold(device_id).start()
        threading.Thread(
            target=_record_job, args=(device_id, kind, duration, hold, event_at), daemon=True
        ).start()
    except Exception:
        if hold is not None:
            hold.close()
        _release(device_id)  # e.g. out of threads/memory: do not stay "busy"
        raise


def sweep_once() -> tuple[int, int]:
    """One retention pass. Returns (expired clips, leftovers) deleted.

    Leftovers are files no recording will ever finish: temporary files of a
    killed ffmpeg, and empty or stub .mp4 files written by versions that
    recorded straight to the final name. They only go once they have been
    untouched for STALE_AFTER and their camera is idle, so a clip in progress
    is never taken.
    """
    retention_days = _int_setting(load_settings(), "retention_days", 0, 36500)
    now = time.time()
    cutoff = now - retention_days * 86400 if retention_days > 0 else None
    stale = now - STALE_AFTER
    expired = leftovers = 0
    for device_dir in VIDEO_PATH.iterdir():
        if not device_dir.is_dir():
            continue
        with _lock:
            idle = device_dir.name not in _busy
        with os.scandir(device_dir) as entries:
            for entry in entries:
                is_part = entry.name.startswith(".") and entry.name.endswith(PART_SUFFIX)
                if not (is_part or entry.name.endswith(".mp4")):
                    continue
                # Per file: one clip the webapp deleted meanwhile used to abort
                # the whole sweep.
                try:
                    stat = entry.stat()
                    if is_part or stat.st_size < MIN_CLIP_BYTES:
                        if idle and stat.st_mtime < stale:
                            if is_part:
                                Path(entry.path).unlink()
                                leftovers += 1
                            else:
                                leftovers += _delete_unbookmarked(Path(entry.path))
                    elif cutoff is not None and stat.st_mtime < cutoff:
                        expired += _delete_unbookmarked(Path(entry.path))
                except OSError:
                    continue
    if expired:
        log.info("Retention cleanup: deleted %s clips older than %s days", expired, retention_days)
    if leftovers:
        log.info("Retention cleanup: removed %s empty or unfinished files", leftovers)
    return expired, leftovers


def cleanup_old_recordings() -> None:
    """Background thread: sweep at start, then hourly.

    Sleeping first meant a container that restarts within the hour — a crash
    loop, a nightly update — never cleaned up at all.
    """
    while True:
        try:
            sweep_once()
        except Exception:  # keep sweeping: the next pass may well succeed
            log.exception("Retention cleanup error")
        if _stopping.wait(SWEEP_INTERVAL):
            return


def stop_recordings(grace: float = STOP_GRACE) -> None:
    """Shutdown: end running clips cleanly, leave nothing half-written behind.

    SIGTERM makes ffmpeg write the index and exit, so what was recorded so far
    is kept. Whatever is still running after the grace period is killed and its
    temporary file removed by the worker.
    """
    _stopping.set()
    with _lock:
        procs = list(_active.values()) + list(_remuxing)
        downloads = list(_downloads.values())
        holds = list(_holds)
    for proc in procs:
        with suppress(OSError):
            proc.terminate()
    # Ends a go2rtc download as if the stream were over; what has arrived is
    # complete fragments and is kept.
    for sock in downloads:
        with suppress(OSError):
            sock.shutdown(socket.SHUT_RDWR)
    for hold in holds:
        hold.close()

    def wait_idle(seconds: float) -> bool:
        deadline = _clock() + seconds
        while _clock() < deadline:
            with _lock:
                if not _busy:
                    return True
            time.sleep(0.05)
        return False

    if wait_idle(grace):
        return
    with _lock:
        procs = list(_active.values()) + list(_remuxing)
    for proc in procs:
        with suppress(OSError):
            proc.kill()
    wait_idle(2)


def on_connect(
    client: mqtt.Client,
    _userdata: object,
    _flags: mqtt.ConnectFlags,
    reason_code: ReasonCode,
    _properties: Properties | None = None,
) -> None:
    _state.connect_failed = False
    if getattr(reason_code, "is_failure", False):
        log.error("MQTT connection refused (%s)", reason_code)
        return
    log.info("MQTT connected (rc=%s)", reason_code)
    # Subscribing here, not once at start: a reconnect starts a new session.
    client.subscribe("ring/+/camera/+/motion/state")
    client.subscribe("ring/+/camera/+/ding/state")


def on_connect_fail(_client: mqtt.Client, _userdata: object) -> None:
    if not _state.connect_failed:  # once per outage, not once per retry
        log.warning("MQTT broker %s:%s not reachable — retrying", MQTT_HOST, MQTT_PORT)
    _state.connect_failed = True


def on_disconnect(
    _client: mqtt.Client,
    _userdata: object,
    _flags: mqtt.DisconnectFlags,
    reason_code: ReasonCode,
    _properties: Properties | None = None,
) -> None:
    if not _stopping.is_set():
        log.warning("MQTT disconnected (%s) — reconnecting", reason_code)


def on_message(_client: mqtt.Client, _userdata: object, msg: mqtt.MQTTMessage) -> None:
    # A retained "ON" is the broker replaying old state on (re)subscribe, not
    # an event happening now.
    if getattr(msg, "retain", False):
        return
    # errors="replace": an exception here propagates out of loop_forever() and
    # takes the whole recorder down.
    if msg.payload.decode("utf-8", errors="replace").strip() != "ON":
        return
    # ring/<loc>/camera/<device_id>/motion|ding/state
    parts = msg.topic.split("/")
    if len(parts) < 6:
        return
    try:
        record(device_id=parts[3], kind=parts[4])
    except Exception:  # raised out of the callback, it would end the network loop
        log.exception("[%s] could not start recording", parts[3])


def build_client() -> mqtt.Client:
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.on_connect = on_connect
    client.on_connect_fail = on_connect_fail
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    # connect_async + retry_first_connection (see main): the network loop keeps
    # trying until the broker answers. The blocking connect() raised when the
    # broker was still starting or its name did not resolve yet, and the
    # recorder died before it had begun.
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    client.connect_async(MQTT_HOST, MQTT_PORT, 60)
    return client


def _on_signal(signum: int, _frame: FrameType | None) -> None:
    # Only a flag: the handler interrupts the main thread at an arbitrary
    # point, where taking a lock could deadlock.
    _state.shutdown_signal = signum


def main() -> None:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        VIDEO_PATH.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        # Keep running: the disk may be mounted later, and every recording
        # creates its folder again.
        log.warning("Cannot create %s: %s", VIDEO_PATH, exc)
    log.info("Recorder starting — saving to %s", VIDEO_PATH)
    log.info("RTSP: %s:%s  |  settings: %s", RTSP_HOST, RTSP_PORT, SETTINGS_FILE)

    # As PID 1 in the container the recorder gets no default SIGTERM action:
    # without a handler "docker stop" waited 10 s and then SIGKILLed ffmpeg
    # mid-clip.
    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    threading.Thread(target=cleanup_old_recordings, daemon=True).start()

    client = build_client()
    # The network loop runs beside the main thread so that the main thread is
    # free to act on a signal.
    loop = threading.Thread(
        target=client.loop_forever, kwargs={"retry_first_connection": True}, daemon=True
    )
    loop.start()

    while not _state.shutdown_signal and loop.is_alive():
        time.sleep(0.5)

    crashed = not _state.shutdown_signal
    if crashed:
        log.error("MQTT loop died — exiting so the container restarts")
    else:
        log.info("Signal %s — stopping", _state.shutdown_signal)
    stop_recordings()
    try:
        client.disconnect()
    except Exception:  # exiting either way; the exit code must not depend on it
        log.exception("MQTT disconnect failed")
    loop.join(timeout=2)
    sys.exit(1 if crashed else 0)


if __name__ == "__main__":
    main()
