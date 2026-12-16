"""
openring — Web App Backend
FastAPI server providing:
- Ring OAuth authentication (with 2FA)
- Real-time event WebSocket
- go2rtc HTTP + WebSocket proxy (camera streams)
- Home Assistant REST API proxy
- Settings persistence
- Snapshot preview (MQTT binary JPEG)
- Person detection (motion/attributes)
- Recordings browser API
- Auto-discovery of Ring cameras → go2rtc config
- Notifications: Web Push, ntfy.sh, Gotify — with per-event thumbnails
- App-level authentication (password + session cookie)
"""

import asyncio
import base64
import functools
import hashlib
import hmac
import ipaddress
import json
import os
import socket
import time
import unicodedata
import re
import secrets
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, unquote, urlsplit
from zoneinfo import ZoneInfo

import bcrypt
import yaml
import httpx
import websockets as ws_lib
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
import paho.mqtt.client as mqtt
from ring_doorbell import Auth, Requires2FAError
from starlette.middleware.gzip import GZipMiddleware
from starlette.requests import HTTPConnection

import talk

# ── Config ────────────────────────────────────────────────────────────────────

RING_MQTT_CONFIG  = Path(os.getenv("RING_MQTT_CONFIG",  "/ring-mqtt-data/config.json"))
# ring-mqtt keeps the Ring refresh token in its state file, not in config.json.
RING_MQTT_STATE   = Path(os.getenv("RING_MQTT_STATE",
                                   str(RING_MQTT_CONFIG.parent / "ring-state.json")))
SETTINGS_FILE     = Path(os.getenv("SETTINGS_FILE",     "/app/data/settings.json"))
GO2RTC_URL        = os.getenv("GO2RTC_URL",             "http://go2rtc:1984")
GO2RTC_WS         = os.getenv("GO2RTC_WS_URL",          "ws://go2rtc:1984")
GO2RTC_CONFIG     = Path(os.getenv("GO2RTC_CONFIG",     "/config/go2rtc.yaml"))
GO2RTC_CONTAINER  = os.getenv("GO2RTC_CONTAINER",       "ring-go2rtc")
MQTT_HOST         = os.getenv("MQTT_HOST",              "mosquitto")
MQTT_PORT         = int(os.getenv("MQTT_PORT",          "1883"))
RING_CONTAINER    = os.getenv("RING_CONTAINER",         "ring-mqtt")
RTSP_HOST         = os.getenv("RTSP_HOST",              "ring-mqtt")
RTSP_PORT         = os.getenv("RTSP_PORT",              "8554")
# ring-mqtt's own web UI. Unlike RTSP it is up before a Ring token exists, which
# is exactly the state the setup wizard runs in.
RING_MQTT_UI_PORT = os.getenv("RING_MQTT_UI_PORT",      "55123")
# How go2rtc reaches ring-mqtt's RTSP server. go2rtc always runs in Docker, so
# this stays a service name even when the backend itself runs on the host for
# development and needs RTSP_HOST=localhost for its own ffmpeg pulls.
GO2RTC_RTSP_HOST  = os.getenv("GO2RTC_RTSP_HOST",       "ring-mqtt")
# ring-mqtt's internal RTSP server runs without authentication unless
# livestream_user/livestream_pass are set in its own config.json. These env vars
# are only a fallback for hand-configured setups — see _rtsp_credentials().
RTSP_USER         = os.getenv("RTSP_USER",              "")
RTSP_PASS         = os.getenv("RTSP_PASS",              "")
VIDEO_PATH        = Path(os.getenv("VIDEO_PATH",        "/videos"))
# go2rtc's WebRTC media port as published on the Docker host (docker-compose.yml).
WEBRTC_PORT       = int(os.getenv("WEBRTC_PORT",        "8555"))
# Address browsers use to reach that port. Blank = the host the browser used to
# reach this app, which is the same machine in the standard compose setup. Set
# it when the app sits behind a reverse proxy on another host, or when browsers
# use a name this container cannot resolve (Tailscale MagicDNS, /etc/hosts).
# Several comma-separated hosts or IPs are allowed: a browser simply ignores the
# candidates it cannot reach.
WEBRTC_CANDIDATE_HOST = os.getenv("WEBRTC_CANDIDATE_HOST", "").strip()


def _env_int(name: str, default: int, low: int, high: int) -> int:
    """An integer tuning knob; a typo falls back to the default instead of
    taking the whole app down at import time."""
    try:
        return max(low, min(high, int(os.getenv(name, "") or default)))
    except ValueError:
        print(f"Ignoring {name}: not a number")
        return default


# The MJPEG fallback transcodes in software. The defaults are sized for a
# Raspberry Pi Zero 2 W, where full-resolution 15 fps saturated all four cores.
MJPEG_FPS         = _env_int("MJPEG_FPS",     5,   1, 30)
MJPEG_HEIGHT      = _env_int("MJPEG_HEIGHT",  480, 0, 2160)   # 0 = source size
MJPEG_QUALITY     = _env_int("MJPEG_QUALITY", 8,   2, 31)     # ffmpeg -q:v, lower is better
# Concurrent ffmpeg transcodes, per stream and in total; 0 lifts the limit.
MJPEG_MAX_PER_STREAM = _env_int("MJPEG_MAX_PER_STREAM", 2, 0, 64)
MJPEG_MAX_TOTAL      = _env_int("MJPEG_MAX_TOTAL",      4, 0, 64)
def _app_version() -> str:
    """One version for the UI, the image and the Ring User-Agent.

    Written into the image from the frontend's package.json at build time; the
    env var is an escape hatch and "dev" covers running straight from a checkout.
    """
    if env := os.getenv("APP_VERSION"):
        return env.strip()
    here = Path(__file__).parent
    try:                                    # written into the image at build time
        return (here / "version.txt").read_text().strip() or "dev"
    except OSError:
        pass
    try:                                    # running from a checkout
        return json.loads((here / "frontend" / "package.json").read_text())["version"]
    except Exception:
        return "dev"


APP_VERSION       = _app_version()
USER_AGENT        = f"ring-off/{APP_VERSION}"

# ── In-memory state ───────────────────────────────────────────────────────────

events: list[dict]         = []
pending_auth: dict         = {}   # session_id → {auth, email, password}
ws_clients: set[WebSocket] = set()
device_states: dict        = {}   # device_id → device info
snapshots: dict[str, bytes]= {}   # device_id → latest JPEG bytes
motion_attrs: dict         = {}   # device_id → latest motion/attributes payload
# sha256(session token) → expiry (unix seconds). Keyed by the hash so the same
# dict can be written to disk and restored without ever storing a usable token.
app_sessions: dict[str, float] = {}
_login_attempts: dict[str, list[float]] = {}  # client ip → recent failure times
_loop: asyncio.AbstractEventLoop | None = None
_low_battery_notified: set[str] = set()  # device_ids already alerted for low battery
_device_availability: dict[str, str] = {}  # device_id → "online"/"offline"
# device_id → ring-mqtt's live stream state: inactive/activating/active/failed.
# Lets the player show how far a slow stream start has got.
_stream_statuses: dict[str, str] = {}
_mqtt_connected: bool = False

# ── Persistence helpers ───────────────────────────────────────────────────────

SETTINGS_DEFAULTS: dict = {
    "ha_url":                    "",
    "ha_token":                  "",
    "record_motion":             True,
    "record_ding":               True,
    "record_duration":           60,
    "retention_days":            30,
    "notify_url":                "",
    "notify_on_motion":          True,
    "notify_on_ding":            True,
    "notify_on_low_battery":     True,
    "low_battery_threshold":     20,
    "notify_on_connection_lost": True,
    "app_password_hash":         "",
    "setup_complete":            False,
    "ha_entity_filter":          "",   # comma-separated match terms, blank = ring,doorbell
    "camera_names":              {},   # device_id → friendly name
    "disabled_cameras":          [],   # device_ids the user chose not to show
    "notify_on_person":          True,  # person alerts even with motion alerts off
    "notify_motion_cooldown":    5,     # minutes per camera between motion alerts
    "quiet_hours_enabled":       False,
    "quiet_hours_start":         "22:00",   # local time, may wrap midnight
    "quiet_hours_end":           "07:00",
    "quiet_hours_tz":            "",    # IANA zone of the times above; "" = server's
    "quiet_hours_allow_ding":    True,
    "notify_muted_cameras":      [],    # device_ids that never alert
    "notify_snooze_until":       0,     # unix seconds; nothing alerts before then
    "dashboard_url":             "",    # public address, for links in ntfy/Gotify
}


_settings_cache: dict | None = None
_settings_mtime: float | None = None
_settings_lock = threading.Lock()


def load_settings() -> dict:
    """Settings, cached until the file changes on disk.

    This is read on every HTTP request by the auth middleware and on every MQTT
    message, so the naive re-read was a synchronous file read and JSON parse per
    MJPEG frame request. The mtime check keeps an external edit of settings.json
    working.
    """
    global _settings_cache, _settings_mtime
    try:
        mtime = SETTINGS_FILE.stat().st_mtime
    except OSError:
        return dict(SETTINGS_DEFAULTS)

    with _settings_lock:
        if _settings_cache is None or mtime != _settings_mtime:
            try:
                stored = json.loads(SETTINGS_FILE.read_text())
            except Exception:
                return dict(SETTINGS_DEFAULTS)
            _settings_cache = {**SETTINGS_DEFAULTS, **stored}
            _settings_mtime = mtime
        # Copy: callers mutate what they get back before saving it again.
        return dict(_settings_cache)


def _atomic_write(path: Path, text: str | bytes, mode: int | None = None) -> None:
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
        os.chmod(tmp, mode)   # O_CREAT's mode is filtered by the umask
    os.replace(tmp, path)


def save_settings(data: dict) -> None:
    global _settings_cache, _settings_mtime
    _atomic_write(SETTINGS_FILE, json.dumps(data, indent=2))
    with _settings_lock:
        _settings_cache = dict(data)
        try:
            _settings_mtime = SETTINGS_FILE.stat().st_mtime
        except OSError:
            _settings_mtime = None


EVENTS_FILE    = Path(os.getenv("EVENTS_FILE", str(SETTINGS_FILE.parent / "events.json")))
SNAPSHOT_DIR   = Path(os.getenv("SNAPSHOT_DIR", str(SETTINGS_FILE.parent / "snapshots")))
SESSIONS_FILE  = Path(os.getenv("SESSIONS_FILE", str(SETTINGS_FILE.parent / "sessions.json")))
MAX_EVENTS     = 200
_snapshot_lock = threading.Lock()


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

    def __init__(self, delay: float = 1.0):
        self.delay = delay
        self._pending: dict[str, Any] = {}
        self._lock = threading.Lock()       # guards _pending and _worker
        self._io_lock = threading.Lock()    # one batch of writes at a time
        self._worker: threading.Thread | None = None
        self._cancel = threading.Event()    # ends the current worker's wait

    def submit(self, key: str, job) -> None:
        with self._lock:
            self._pending[key] = job
            if self._worker is None:
                # Started on demand and gone again once idle: no thread (and
                # no stack) is kept around between events.
                self._worker = threading.Thread(
                    target=self._run, args=(self._cancel,),
                    name="deferred-writer", daemon=True)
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
                except Exception as e:
                    print(f"Deferred write '{key}' failed: {e}")

    def discard(self) -> None:
        """Forget what is queued and retire the worker waiting to write it."""
        with self._lock:
            self._pending.clear()
            self._cancel.set()
            self._cancel = threading.Event()
            self._worker = None


_writer = DeferredWriter()


def flush_pending_writes() -> None:
    _writer.flush()


def load_events() -> None:
    """Restore the event feed from disk.

    Events lived only in memory, so every container update emptied the feed and
    made it look like nothing had ever happened.
    """
    try:
        stored = json.loads(EVENTS_FILE.read_text())
    except Exception:
        return
    if isinstance(stored, list):
        events.clear()
        events.extend(stored[:MAX_EVENTS])
        print(f"Restored {len(events)} events")


def _write_events() -> None:
    try:
        _atomic_write(EVENTS_FILE, json.dumps(events[:MAX_EVENTS]))
    except Exception as e:
        print(f"Could not persist events: {e}")
    # The feed is capped at MAX_EVENTS; pictures of events that fell out of
    # it go with them. Here, on the writer thread, rather than on the MQTT one.
    prune_thumbnails()


def save_events() -> None:
    """Queue the event feed for writing; see DeferredWriter."""
    _writer.submit("events", _write_events)


def load_snapshots() -> None:
    """Restore the last JPEG per camera, so thumbnails survive a restart."""
    try:
        for image in SNAPSHOT_DIR.glob("*.jpg"):
            snapshots[image.stem] = image.read_bytes()
            _snapshot_times[image.stem] = image.stat().st_mtime
    except Exception:
        pass
    if snapshots:
        print(f"Restored {len(snapshots)} snapshots")


def _write_snapshot(device_id: str) -> None:
    # The lock covers lookup *and* write, so forget_device() cannot remove the
    # file in between and have it reappear.
    with _snapshot_lock:
        payload = snapshots.get(device_id)
        if payload is None:
            return
        try:
            SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
            # Via a temp file: load_snapshots() after a crash mid-write would
            # otherwise restore half a JPEG.
            target = SNAPSHOT_DIR / f"{device_id}.jpg"
            tmp = target.with_name(f".{target.name}.tmp")
            tmp.write_bytes(payload)
            os.replace(tmp, target)
        except Exception as e:
            print(f"Could not persist snapshot for {device_id}: {e}")


def save_snapshot(device_id: str) -> None:
    """Queue the camera's current snapshot for writing; see DeferredWriter."""
    _writer.submit(f"snapshot:{device_id}", functools.partial(_write_snapshot, device_id))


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
    _device_availability.pop(device_id, None)
    _stream_statuses.pop(device_id, None)
    _low_battery_notified.discard(device_id)
    with _snapshot_lock:
        snapshots.pop(device_id, None)
        _snapshot_times.pop(device_id, None)
        _snapshot_etags.pop(device_id, None)
        (SNAPSHOT_DIR / f"{device_id}.jpg").unlink(missing_ok=True)


def load_ring_config() -> dict:
    # ring-mqtt rewrites this file at startup; a read in that window used to
    # raise out of every caller (and leaked an MJPEG slot, see stream_mjpeg).
    try:
        if RING_MQTT_CONFIG.exists():
            data = json.loads(RING_MQTT_CONFIG.read_text())
            return data if isinstance(data, dict) else {}
    except Exception:
        pass
    return {}


def load_ring_state() -> dict:
    if RING_MQTT_STATE.exists():
        try:
            return json.loads(RING_MQTT_STATE.read_text())
        except Exception:
            pass
    return {}


def ring_token_present() -> bool:
    """True once ring-mqtt has a refresh token it will actually use."""
    return bool(load_ring_state().get("ring_token")
                # Fallback for older ring-mqtt versions that read config.json.
                or load_ring_config().get("ring_token"))


def save_ring_token(refresh_token: str) -> None:
    """Persist the Ring refresh token where ring-mqtt actually reads it.

    ring-mqtt loads the token from ring-state.json (lib/state.js → lib/ring.js),
    not from config.json. Writing it to config.json leaves ring-mqtt
    unauthenticated while the dashboard believes setup succeeded — the login
    appears to work and no cameras ever appear.
    """
    state = load_ring_state()
    state["ring_token"] = refresh_token
    # ring-mqtt regenerates these if absent, but writing a complete file keeps
    # its own schema intact.
    state.setdefault("systemId", hashlib.sha256(secrets.token_bytes(32)).hexdigest())
    state.setdefault("devices", {})
    # In Docker this is a bind mount and always exists; outside it may not.
    RING_MQTT_STATE.parent.mkdir(parents=True, exist_ok=True)
    RING_MQTT_STATE.write_text(json.dumps(state))


def _restart_container(name: str) -> None:
    # Imported here, not at the top: the Docker SDK (and the HTTP stack it
    # drags in) costs several MB of resident memory that most installs never
    # use — the socket is not even mounted by default.
    import docker
    client = docker.from_env()
    try:
        client.containers.get(name).restart()
    finally:
        client.close()


def restart_ring_mqtt() -> None:
    """Nudge ring-mqtt to pick up a freshly written token.

    Optional: without the Docker socket this fails harmlessly, and
    config/ring-mqtt-init.sh restarts it from inside its container once the token
    appears, so this only makes that a few seconds faster.
    """
    try:
        _restart_container(RING_CONTAINER)
        print("ring-mqtt restarted")
    except Exception as e:
        print(f"Could not restart ring-mqtt ({e}) — it will retry with the new "
              f"token within a few seconds (ring-mqtt-init.sh).")


def restart_go2rtc() -> None:
    try:
        _restart_container(GO2RTC_CONTAINER)
        print("go2rtc restarted")
    except Exception as e:
        print(f"Could not restart go2rtc: {e}")

# ── Background task scheduling ────────────────────────────────────────────────

def _log_task_error(future) -> None:
    try:
        future.result()
    except Exception as e:
        print(f"Background task failed: {e!r}")


def schedule(coro) -> None:
    """Run a coroutine on the main event loop from the MQTT thread.

    Failures are logged instead of vanishing into an unawaited future — an
    exception in here used to silently disable live event delivery entirely.
    """
    if _loop is None:
        coro.close()
        return
    asyncio.run_coroutine_threadsafe(coro, _loop).add_done_callback(_log_task_error)

# ── Outbound HTTP ─────────────────────────────────────────────────────────────

HTTP_TIMEOUT = 10
HTTP_CONNECT_TIMEOUT = 5
_http_client: tuple[asyncio.AbstractEventLoop, httpx.AsyncClient] | None = None


def http_client() -> httpx.AsyncClient:
    """The one HTTP client for go2rtc, Home Assistant and notifications.

    A client per call meant building a TLS context (parsing the whole CA
    bundle) and a connection pool for every camera-list request and every
    notification — tens of milliseconds of pure CPU on the event loop each
    time on a Pi Zero, and no connection reuse towards go2rtc.

    It is bound to the loop it was created on; a different loop (only ever the
    case in tests) gets a fresh one.
    """
    global _http_client
    loop = asyncio.get_running_loop()
    if _http_client is None or _http_client[0] is not loop:
        _http_client = (loop, httpx.AsyncClient(
            # A host that is down should fail the connect quickly rather
            # than use up the whole allowance.
            timeout=httpx.Timeout(HTTP_TIMEOUT, connect=HTTP_CONNECT_TIMEOUT),
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=4,
                                keepalive_expiry=60),
        ))
    return _http_client[1]


async def close_http_client() -> None:
    global _http_client
    if _http_client is not None:
        client, _http_client = _http_client[1], None
        try:
            await client.aclose()
        except Exception:
            pass

# ── WebSocket broadcast ───────────────────────────────────────────────────────

# A browser that stopped reading (laptop asleep, phone out of range) must not
# hold up delivery to everyone behind it in the loop.
WS_SEND_TIMEOUT = 10


async def broadcast(message: dict) -> None:
    dead: set[WebSocket] = set()
    # A copy: clients connect and leave during the awaits below, and a set that
    # changes size mid-iteration raises RuntimeError — losing the message for
    # every client not yet reached.
    for ws in list(ws_clients):
        try:
            await asyncio.wait_for(ws.send_json(message), WS_SEND_TIMEOUT)
        except Exception:
            dead.add(ws)
    # difference_update, not `-=`: an augmented assignment would rebind
    # ws_clients as a function local and raise UnboundLocalError on the loop above.
    ws_clients.difference_update(dead)

# ── Notifications: who gets told, and when ────────────────────────────────────

_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _minutes_of(hhmm: Any) -> int | None:
    m = _HHMM.match(str(hhmm or ""))
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def quiet_hours_zone(settings: dict) -> ZoneInfo | None:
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
    except Exception:
        return None


def in_quiet_hours(settings: dict, now: datetime) -> bool:
    """True inside the configured quiet period, which may wrap midnight
    (22:00–07:00). Equal or unparsable times mean no quiet period at all.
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


def _number(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def alert_allowed(kind: str, device_id: str | None, settings: dict, now: datetime,
                  last_motion_alert: float | None = None) -> bool:
    """The one rule deciding whether to alert, for Web Push and ntfy/Gotify alike.

    `kind` is ding, motion, person, battery, offline or test; `now` is local,
    timezone-aware time; `last_motion_alert` is when this camera last raised
    a motion or person alert (unix seconds), for the cooldown.
    """
    if kind == "test":
        return True
    ts = now.timestamp()
    # Snooze silences everything, the doorbell included: that is what the
    # button is for ("I'm in a meeting").
    if ts < _number(settings.get("notify_snooze_until"), 0):
        return False
    if device_id and device_id in (settings.get("notify_muted_cameras") or []):
        return False

    if kind == "ding":
        enabled = settings.get("notify_on_ding", True)
    elif kind == "motion":
        enabled = settings.get("notify_on_motion", True)
    elif kind == "person":
        # A person is still motion: switching person alerts off must not
        # silence what motion alerts would have reported anyway.
        enabled = (settings.get("notify_on_person", True)
                   or settings.get("notify_on_motion", True))
    elif kind == "battery":
        enabled = settings.get("notify_on_low_battery", True)
    elif kind == "offline":
        enabled = settings.get("notify_on_connection_lost", True)
    else:
        return False
    if not enabled:
        return False

    if in_quiet_hours(settings, now) and not (
            kind == "ding" and settings.get("quiet_hours_allow_ding", True)):
        return False

    if kind in ("motion", "person") and last_motion_alert is not None:
        cooldown = max(0.0, _number(settings.get("notify_motion_cooldown"), 5)) * 60
        if cooldown and 0 <= ts - last_motion_alert < cooldown:
            return False
    return True


# device_id → when it last raised a motion/person alert. Bounded by the number
# of cameras; only touched on the event loop.
_last_motion_alert: dict[str, float] = {}


def should_alert(kind: str, device_id: str | None, now: datetime | None = None) -> bool:
    """alert_allowed() with the current settings, starting the camera's
    cooldown when a motion alert goes out."""
    now = now or datetime.now().astimezone()
    allowed = alert_allowed(kind, device_id, load_settings(), now,
                            _last_motion_alert.get(device_id) if device_id else None)
    if allowed and device_id and kind in ("motion", "person"):
        _last_motion_alert[device_id] = now.timestamp()
    return allowed


ALERT_BODIES = {
    "ding":    "Someone rang the doorbell",
    "person":  "Person at the door",
    "motion":  "Motion detected",
}
NTFY_TAGS = {"ding": "bell", "motion": "walking", "person": "bust_in_silhouette",
             "battery": "battery", "offline": "warning", "test": "white_check_mark"}


def event_kind(event: dict) -> str:
    if event.get("kind") == "ding":
        return "ding"
    return "person" if event.get("person_detected") else "motion"

# ── One event per visit ───────────────────────────────────────────────────────

# A doorbell visit reaches us as motion/state ON while the visitor walks up and
# ding/state ON when they press, seconds apart. Anything on the same camera
# within this many seconds of an event's *start* becomes part of that event.
# 60 s is the default record_duration, so the visit's first clip covers the
# same span; it is long enough for the walk up plus a second press, and short
# enough that the next visitor a few minutes later is a new event. Measured
# from the start rather than the latest part, so continuous motion cannot grow
# one event forever. 0 switches merging off.
EVENT_MERGE_WINDOW = _env_int("EVENT_MERGE_WINDOW", 60, 0, 3600)
KIND_RANK = {"motion": 0, "person": 1, "ding": 2}
# What one event remembers of its parts; motion is rarely more than a few.
MAX_EVENT_PARTS = 20


def _start_of(event: dict) -> float | None:
    try:
        return datetime.fromisoformat(event["timestamp"]).timestamp()
    except Exception:
        return None


def merge_target(device_id: str, now: float) -> dict | None:
    """The camera's newest event, if `now` is still within its merge window."""
    if EVENT_MERGE_WINDOW <= 0:
        return None
    for event in list(events):
        if event.get("device_id") != device_id:
            continue
        started = _start_of(event)
        if started is not None and 0 <= now - started <= EVENT_MERGE_WINDOW:
            return event
        return None
    return None


def merge_into(event: dict, kind: str, person: bool, timestamp: str) -> str | None:
    """Add a motion or ding to an event; the event's new kind if that rose.

    Values are replaced, never added or grown in place: the event dict may be
    serialised on another thread (the deferred writer, a broadcast) meanwhile.
    """
    before = event_kind(event)
    parts = event.get("parts")
    if not isinstance(parts, list) or not parts:
        # Stored before events had parts.
        parts = [{"kind": event.get("kind"), "timestamp": event.get("timestamp"),
                  "person_detected": bool(event.get("person_detected"))}]
    if len(parts) < MAX_EVENT_PARTS:
        parts = [*parts, {"kind": kind, "timestamp": timestamp, "person_detected": person}]
    event["parts"] = parts
    event["kinds"] = list(dict.fromkeys([*(p.get("kind") for p in parts), kind]))
    if kind == "ding":
        event["kind"] = "ding"
    if person:
        event["person_detected"] = True
    after = event_kind(event)
    return after if KIND_RANK[after] > KIND_RANK[before] else None


def device_title(device_id: str, device_type: str = "camera") -> str:
    """The name a notification is titled with: what the user called the
    camera, else the same fallback the dashboard shows."""
    name = (load_settings().get("camera_names") or {}).get(device_id)
    return name or f"{(device_type or 'camera').title()} {device_id[-6:].upper()}"


def live_link(device_id: str) -> str:
    return f"/#/live/{quote(device_id, safe='')}"


def event_link(event_id: str) -> str:
    return f"/#/event/{quote(event_id, safe='')}"


def absolute_url(path: str, settings: dict | None = None) -> str | None:
    """`path` on the dashboard's public address, for links followed outside
    the app (ntfy, Gotify). None when no dashboard_url is configured."""
    base = str((settings or load_settings()).get("dashboard_url") or "").rstrip("/")
    return f"{base}{path}" if base else None

# ── Event thumbnails ──────────────────────────────────────────────────────────

THUMB_DIR      = Path(os.getenv("THUMB_DIR", str(SETTINGS_FILE.parent / "thumbnails")))
SECRET_FILE    = Path(os.getenv("SECRET_FILE", str(SETTINGS_FILE.parent / "secret.key")))
# go2rtc's single-frame endpoint has to wait for a keyframe after connecting.
THUMB_FRAME_TIMEOUT  = 15
THUMB_FRAME_ATTEMPTS = 3
# Without a wake-up, how long to wait for ring-mqtt's own event snapshot.
THUMB_SNAPSHOT_WAIT  = 15
# A snapshot taken this long before the event still shows it.
SNAPSHOT_FRESHNESS   = 10
THUMB_POLL           = 0.25
THUMB_MAX_BYTES      = 8 * 1024 * 1024
_EVENT_ID = re.compile(r"^[A-Za-z0-9-]{1,64}$")

_secret: bytes | None = None
_secret_lock = threading.Lock()
# device_id → when its current snapshot arrived (unix seconds).
_snapshot_times: dict[str, float] = {}


def server_secret() -> bytes:
    """32 random bytes, generated once, that sign public thumbnail URLs."""
    global _secret
    with _secret_lock:
        if _secret is not None:
            return _secret
        try:
            stored = SECRET_FILE.read_bytes()
        except OSError:
            stored = b""
        if len(stored) != 32:
            stored = secrets.token_bytes(32)
            _atomic_write(SECRET_FILE, stored, mode=0o600)
        _secret = stored
        return _secret


def thumb_signature(event_id: str) -> str:
    return hmac.new(server_secret(), event_id.encode(), hashlib.sha256).hexdigest()[:32]


def thumbnail_url(event_id: str) -> str:
    """Where a device without a session (a phone's notification shade) can
    fetch the picture: only with this signature, only for this event."""
    return f"/public/thumb/{event_id}.jpg?sig={thumb_signature(event_id)}"


def thumb_path(event_id: str) -> Path:
    return THUMB_DIR / f"{event_id}.jpg"


def prune_thumbnails() -> None:
    """Delete pictures of events that have left the feed (or never made it)."""
    keep = {str(e.get("id")) for e in list(events)}
    try:
        entries = list(os.scandir(THUMB_DIR))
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
                    os.unlink(entry.path)
            elif name.endswith(".jpg") and name[:-4] not in keep:
                os.unlink(entry.path)
        except OSError:
            pass


def _store_thumbnail(event_id: str, image: bytes) -> bool:
    target = thumb_path(event_id)
    try:
        THUMB_DIR.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.{threading.get_ident()}.tmp")
        tmp.write_bytes(image)
        os.replace(tmp, target)
        return True
    except OSError as e:
        print(f"Could not store thumbnail for event {event_id}: {e}")
        return False


def _stream_name_for(device_id: str) -> str | None:
    return next((name for name, d in go2rtc_streams().items() if d == device_id), None)


def stream_will_be_up(device_id: str, kind: str) -> bool:
    """Whether someone other than the thumbnail is bringing the stream up.

    Fetching a frame makes go2rtc open the stream, which wakes a battery
    camera. That is free when the recorder (or a viewer) wakes it anyway,
    and a needless drain on the battery otherwise.
    """
    if _stream_statuses.get(device_id) in ("activating", "active"):
        return True
    if load_settings().get("record_ding" if kind == "ding" else "record_motion", True):
        return True
    shared = _holds.get(device_id)
    return shared is not None and shared._alive()


async def _wait_stream_active(device_id: str, deadline: float) -> bool:
    loop = asyncio.get_running_loop()
    while _stream_statuses.get(device_id) != "active":
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(THUMB_POLL)
    return True


_frame_errors_logged: set[str] = set()


async def fetch_frame(stream: str) -> bytes | None:
    """One JPEG from go2rtc's running stream, or None."""
    try:
        resp = await asyncio.wait_for(
            http_client().get(f"{GO2RTC_URL}/api/frame.jpeg", params={"src": stream},
                              timeout=THUMB_FRAME_TIMEOUT),
            THUMB_FRAME_TIMEOUT + 1)
    except Exception as e:
        problem = f"unreachable ({type(e).__name__})"
    else:
        body = resp.content
        if resp.status_code == 200 and body.startswith(b"\xff\xd8") and len(body) <= THUMB_MAX_BYTES:
            return body
        problem = f"HTTP {resp.status_code}, {len(body)} bytes"
    key = f"{stream}:{problem}"
    if key not in _frame_errors_logged and len(_frame_errors_logged) < 100:
        _frame_errors_logged.add(key)       # once per stream and reason
        print(f"go2rtc frame for '{stream}' failed: {problem}")
    return None


async def _fresh_snapshot(device_id: str, event_ts: float, wait: float) -> bytes | None:
    """ring-mqtt's latest snapshot, if it was taken around the event.

    Battery cameras often publish one a few seconds after motion; an older
    one shows the scene minutes ago, which is worse than no picture.
    """
    loop = asyncio.get_running_loop()
    until = loop.time() + wait
    while True:
        data = snapshots.get(device_id)
        if data and _snapshot_times.get(device_id, 0) >= event_ts - SNAPSHOT_FRESHNESS:
            return data
        if loop.time() >= until:
            return None
        await asyncio.sleep(0.5)


def _event_time(event: dict) -> float:
    try:
        return datetime.fromisoformat(event["timestamp"]).timestamp()
    except Exception:
        return time.time()


async def capture_thumbnail(event: dict) -> bool:
    """Give the event a picture of its own; True once it has one.

    Ring battery doorbells cannot snapshot during a ding, and the last
    snapshot is often minutes old. So once the stream is up (the recorder
    wakes the camera for every event it records) one frame is taken from
    go2rtc; failing that, a snapshot from around the event will do.
    """
    event_id = str(event.get("id", ""))
    device_id = str(event.get("device_id", ""))
    if not _EVENT_ID.match(event_id):
        return False
    loop = asyncio.get_running_loop()
    deadline = loop.time() + STREAM_WAKE_TIMEOUT
    kind = "ding" if event.get("kind") == "ding" else "motion"

    image = None
    tried_stream = False
    stream = _stream_name_for(device_id)
    if stream and stream_will_be_up(device_id, kind):
        tried_stream = True
        for attempt in range(THUMB_FRAME_ATTEMPTS):
            if not await _wait_stream_active(device_id, deadline):
                break
            image = await fetch_frame(stream)
            if image is not None or loop.time() + 1 >= deadline:
                break
            await asyncio.sleep(1)
    if image is None:
        image = await _fresh_snapshot(device_id, _event_time(event),
                                      0 if tried_stream else THUMB_SNAPSHOT_WAIT)
    if image is None:
        return False

    if not await asyncio.to_thread(_store_thumbnail, event_id, image):
        return False
    # Pushed out of the feed while this was waiting: nothing would ever show
    # or delete the picture.
    if not any(e is event for e in list(events)):
        await asyncio.to_thread(thumb_path(event_id).unlink, missing_ok=True)
        return False
    event["thumbnail"] = True
    event["thumbnail_url"] = thumbnail_url(event_id)
    save_events()
    await broadcast({"type": "event_update", "data": event})
    return True


def init_notifications() -> None:
    """Startup work for thumbnails and Web Push, on a worker thread."""
    server_secret()
    vapid_keys()
    push_subscriptions()
    for event in list(events):
        if not event.get("thumbnail"):
            continue
        if thumb_path(str(event.get("id"))).is_file():
            # Recomputed: a replaced secret.key would otherwise leave every
            # stored URL with a signature that no longer verifies.
            event["thumbnail_url"] = thumbnail_url(str(event["id"]))
        else:
            event["thumbnail"] = False
            event.pop("thumbnail_url", None)
    prune_thumbnails()

# ── Web Push ──────────────────────────────────────────────────────────────────

VAPID_FILE = Path(os.getenv("VAPID_FILE", str(SETTINGS_FILE.parent / "vapid.json")))
PUSH_FILE  = Path(os.getenv("PUSH_FILE", str(SETTINGS_FILE.parent / "push_subscriptions.json")))
PUSH_TIMEOUT           = 10
PUSH_TTL_EVENT         = 3600       # a ding delivered hours late only confuses
PUSH_TTL_DEVICE        = 86400
MAX_PUSH_SUBSCRIPTIONS = 50
PUSH_PAYLOAD_LIMIT     = 3000
DEFAULT_VAPID_SUB      = "https://github.com/madmax755/ring-off"

_push_lock = threading.Lock()
_push_subs: list[dict] | None = None
_vapid: tuple[bytes, str] | None = None     # (private key PEM, public key b64url)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def vapid_keys() -> tuple[bytes, str]:
    """The server's VAPID keypair, generated on first use and kept 0600."""
    global _vapid
    # cryptography is only loaded for this; most of the time it is not needed.
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    with _push_lock:
        if _vapid is not None:
            return _vapid
        try:
            stored = json.loads(VAPID_FILE.read_text())
            pem = stored["private_key"].encode()
            key = serialization.load_pem_private_key(pem, None)
            if not isinstance(key, ec.EllipticCurvePrivateKey):
                raise ValueError("not an EC key")
        except Exception:
            key = ec.generate_private_key(ec.SECP256R1())
            pem = key.private_bytes(serialization.Encoding.PEM,
                                    serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption())
            public = _b64url(key.public_key().public_bytes(
                serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))
            _atomic_write(VAPID_FILE, json.dumps(
                {"private_key": pem.decode(), "public_key": public}), mode=0o600)
            print("Generated a new VAPID key pair for Web Push")
        public = _b64url(key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))
        _vapid = (pem, public)
        return _vapid


def push_endpoint_allowed(endpoint: str) -> bool:
    """Whether we are willing to POST to this push endpoint.

    Browsers only ever hand out https URLs of public push services. Anything
    else — plain http, an address on this network, a bare container name
    like "go2rtc" — would let whoever holds a session make this server send
    requests into the LAN, so it is refused.
    """
    try:
        parts = urlsplit(endpoint)
        host = (parts.hostname or "").rstrip(".").lower()
        parts.port                                   # raises on a bad port
    except ValueError:
        return False
    if parts.scheme != "https" or not host:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        # A name: needs a dot, and none of the names reserved for local use.
        return "." in host and not host.endswith((".localhost", ".local", ".internal",
                                                  ".lan", ".home.arpa"))
    return address.is_global


def _valid_subscription(sub: Any) -> dict | None:
    """The parts of a PushSubscription.toJSON() we keep, if they are sound.
    Garbage stored here would fail on every single event."""
    if not isinstance(sub, dict):
        return None
    endpoint = sub.get("endpoint")
    keys = sub.get("keys") if isinstance(sub.get("keys"), dict) else {}
    if not isinstance(endpoint, str) or len(endpoint) > 2048 or not push_endpoint_allowed(endpoint):
        return None
    try:
        p256dh = _b64url_decode(str(keys.get("p256dh", "")))
        auth = _b64url_decode(str(keys.get("auth", "")))
    except Exception:
        return None
    if len(p256dh) != 65 or p256dh[0] != 4 or len(auth) < 16:
        return None
    return {"endpoint": endpoint, "keys": {"p256dh": keys["p256dh"], "auth": keys["auth"]}}


def _load_push_subs_locked() -> list[dict]:
    global _push_subs
    if _push_subs is None:
        try:
            stored = json.loads(PUSH_FILE.read_text())
        except Exception:
            stored = []
        _push_subs = [s for s in stored if isinstance(s, dict) and _valid_subscription(s)
                      and isinstance(s.get("id"), str)] if isinstance(stored, list) else []
    return _push_subs


def _save_push_subs_locked() -> None:
    try:
        _atomic_write(PUSH_FILE, json.dumps(_push_subs or []), mode=0o600)
    except Exception as e:
        print(f"Could not persist push subscriptions: {e}")


def push_subscriptions() -> list[dict]:
    with _push_lock:
        return [dict(s) for s in _load_push_subs_locked()]


def upsert_subscription(subscription: Any, device_name: str) -> str:
    sub = _valid_subscription(subscription)
    if sub is None:
        raise ValueError("Not a valid push subscription")
    name = " ".join(str(device_name or "").split())[:100] or "Unnamed device"
    with _push_lock:
        subs = _load_push_subs_locked()
        existing = next((s for s in subs if s["endpoint"] == sub["endpoint"]), None)
        if existing is not None:
            # Same browser, possibly with rotated keys.
            existing.update(keys=sub["keys"], device_name=name, last_error=None)
            sub_id = existing["id"]
        else:
            sub_id = secrets.token_hex(8)
            subs.append({"id": sub_id, **sub, "device_name": name,
                         "created": datetime.now(timezone.utc).isoformat(),
                         "last_success": None, "last_error": None})
            # Phones re-subscribe now and then; old endpoints nobody removed
            # must not pile up for ever.
            while len(subs) > MAX_PUSH_SUBSCRIPTIONS:
                subs.remove(min(subs, key=lambda s: s.get("last_success") or s.get("created") or ""))
        _save_push_subs_locked()
        return sub_id


def remove_subscription(endpoint: str | None = None, sub_id: str | None = None) -> bool:
    with _push_lock:
        subs = _load_push_subs_locked()
        keep = [s for s in subs if not ((endpoint and s["endpoint"] == endpoint)
                                        or (sub_id and s["id"] == sub_id))]
        if len(keep) == len(subs):
            return False
        subs[:] = keep
        _save_push_subs_locked()
        return True


def _vapid_sub(settings: dict) -> str:
    base = str(settings.get("dashboard_url") or "").rstrip("/")
    # Push services want an https: (or mailto:) contact; a plain-http
    # dashboard address would get every push rejected.
    return base if base.startswith("https://") else DEFAULT_VAPID_SUB


def _send_one_push(sub: dict, data: str, ttl: int, urgency: str, pem: bytes,
                   claim_sub: str) -> tuple[str, int | None, str | None]:
    """Deliver one push; runs on a worker thread. → (id, HTTP status, error)."""
    # Imported here: pywebpush pulls in requests and aiohttp, megabytes that
    # an install without push subscribers never needs.
    from cryptography.hazmat.primitives import serialization
    from py_vapid import Vapid
    from pywebpush import WebPushException, webpush

    # no-strict: py_vapid only accepts a bare https://host as `sub`, though
    # RFC 8292 allows any https: URI.
    vapid = Vapid(private_key=serialization.load_pem_private_key(pem, None),
                  conf={"no-strict": True})
    try:
        resp = webpush({"endpoint": sub["endpoint"], "keys": sub["keys"]}, data=data,
                       vapid_private_key=vapid,
                       # A fresh dict per call: webpush() writes this
                       # endpoint's `aud` into it.
                       vapid_claims={"sub": claim_sub},
                       # (connect, read): a dead host fails fast.
                       timeout=(min(5, PUSH_TIMEOUT), PUSH_TIMEOUT),
                       ttl=ttl, headers={"Urgency": urgency})
        return sub["id"], getattr(resp, "status_code", 201), None
    except WebPushException as e:
        status = getattr(e.response, "status_code", None)
        text = (getattr(e.response, "text", "") or "")[:150]
        return sub["id"], status, f"HTTP {status} {text}".strip() if status else str(e)[:200]
    except Exception as e:
        return sub["id"], None, f"{type(e).__name__}: {e}"[:200]


def _record_push_results(results: list[tuple[str, int | None, str | None]]) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with _push_lock:
        subs = _load_push_subs_locked()
        by_id = {s["id"]: s for s in subs}
        gone = set()
        for sub_id, status, error in results:
            sub = by_id.get(sub_id)
            if sub is None:
                continue
            if error is None:
                sub["last_success"], sub["last_error"] = now, None
            elif status in (404, 410):
                # The browser unsubscribed or the app was removed.
                gone.add(sub_id)
            else:
                sub["last_error"] = error
        subs[:] = [s for s in subs if s["id"] not in gone]
        _save_push_subs_locked()


def push_payload(*, kind: str, title: str, body: str, tag: str, url: str,
                 camera_id: str | None, image: str | None = None,
                 actions: list[dict] | None = None, renotify: bool = True,
                 require_interaction: bool = False, timestamp: str | None = None) -> dict:
    payload = {
        "v": 1,
        "title": title[:120],
        "body": body[:300],
        "tag": tag,
        "url": url,
        "image": image,
        "kind": kind,
        "camera_id": camera_id,
        "timestamp": timestamp or datetime.now(timezone.utc).isoformat(),
        "actions": actions or [],
        "renotify": renotify,
        "require_interaction": require_interaction,
    }
    if len(json.dumps(payload)) > PUSH_PAYLOAD_LIMIT:
        payload["actions"] = []
    return payload


def event_payload(event: dict, image: str | None = None, update: bool = False) -> dict:
    kind = event_kind(event)
    device_id = str(event.get("device_id", ""))
    event_id = str(event.get("id", ""))
    # A tap opens the camera live, with the Talk button: after a ring the point
    # is to see and answer whoever is there, and the camera is awake already
    # (the recorder woke it). The event itself is one button away.
    return push_payload(
        kind=kind, title=device_title(device_id), body=ALERT_BODIES[kind],
        tag=f"event-{event_id}", url=live_link(device_id), camera_id=device_id,
        image=image, timestamp=event.get("timestamp"),
        actions=[{"action": "event", "title": "See event", "url": event_link(event_id)}],
        # The in-place update adds the picture without buzzing a second time.
        renotify=not update, require_interaction=kind == "ding")


# Pushes have their own few threads: on the shared default pool a slow or
# dead push service could occupy every worker that DNS lookups, file writes
# and the other to_thread() users need.
PUSH_WORKERS        = 4
# Beyond requests' own timeouts (which do not bound e.g. a hanging DNS
# lookup), how long one send may run before it is reported as failed.
PUSH_SEND_MARGIN    = 5
_push_executor: ThreadPoolExecutor | None = None


def _push_pool() -> ThreadPoolExecutor:
    global _push_executor
    if _push_executor is None or _push_executor._max_workers != PUSH_WORKERS:
        if _push_executor is not None:
            _push_executor.shutdown(wait=False)
        _push_executor = ThreadPoolExecutor(PUSH_WORKERS, thread_name_prefix="webpush")
    return _push_executor


async def _run_push(fn, *args):
    """fn(*args) on the push pool, timed from when it starts running.

    Timing the whole wait instead counted the time spent queued behind other
    sends, so one slow device made every healthy one behind it "time out".
    """
    loop = asyncio.get_running_loop()
    started = asyncio.Event()

    def job():
        loop.call_soon_threadsafe(started.set)
        return fn(*args)

    future = loop.run_in_executor(_push_pool(), job)
    waiting = asyncio.ensure_future(started.wait())
    try:
        await asyncio.wait({waiting, future}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        waiting.cancel()
    # Shielded: the thread cannot be interrupted anyway, and its result is
    # simply dropped if it arrives too late.
    return await asyncio.wait_for(asyncio.shield(future), PUSH_TIMEOUT + PUSH_SEND_MARGIN)


async def send_push(payload: dict, endpoint: str | None = None) -> dict:
    """Deliver to every subscribed device (or one), off the event loop."""
    subs = await asyncio.to_thread(push_subscriptions)
    if endpoint is not None:
        subs = [s for s in subs if s["endpoint"] == endpoint]
    if not subs:
        return {"sent": 0, "failed": 0, "errors": []}
    pem, _ = await asyncio.to_thread(vapid_keys)
    data = json.dumps(payload, separators=(",", ":"))
    ttl = PUSH_TTL_EVENT if payload.get("kind") in ("ding", "motion", "person") else PUSH_TTL_DEVICE
    urgency = "high" if payload.get("kind") in ("ding", "person") else "normal"
    claim_sub = _vapid_sub(load_settings())

    async def one(sub):
        try:
            return await _run_push(_send_one_push, sub, data, ttl, urgency, pem, claim_sub)
        except Exception as e:
            return sub["id"], None, f"{type(e).__name__}: {e}"[:200]

    results = await asyncio.gather(*(one(s) for s in subs))
    await asyncio.to_thread(_record_push_results, results)
    names = {s["id"]: s["device_name"] for s in subs}
    errors = [f"{names.get(i, i)}: {err}" for i, _, err in results if err]
    for message in errors:
        print(f"Web Push failed — {message}")
    return {"sent": len(results) - len(errors), "failed": len(errors), "errors": errors}

# ── ntfy / Gotify ─────────────────────────────────────────────────────────────

# How long a motion alert to ntfy/Gotify may wait for its picture.
NOTIFY_THUMB_WAIT = 20


def _header_text(text: str) -> str:
    """A header value ntfy reads correctly: HTTP headers are bytes, and a
    camera called "Haustür" arrived as mojibake (or not at all). Non-ASCII is
    sent RFC 2047-encoded, which ntfy decodes."""
    text = " ".join(str(text).split())
    if text.isascii():
        return text
    return f"=?UTF-8?B?{base64.b64encode(text.encode()).decode()}?="


async def post_notification(url: str, title: str, body: str, *,
                            tags: list[str] | None = None, priority: int | None = None,
                            click: str | None = None,
                            actions: list[tuple[str, str]] | None = None,
                            attachment: bytes | None = None, filename: str = "image.jpg",
                            attach_url: str | None = None,
                            image_url: str | None = None) -> tuple[bool, str]:
    """Deliver one notification to ntfy or Gotify, reporting what happened.

    Gotify is detected by its /message path; anything else is treated as ntfy.
    Returns (ok, detail) so callers can surface a real HTTP status instead of
    failing silently into the log.
    """
    try:
        client = http_client()
        if "/message" in url:
            message: dict = {"title": title, "message": body, "priority": priority or 5}
            extras: dict = {}
            if click:
                extras["click"] = {"url": click}
            if image_url:
                extras["bigImageUrl"] = image_url
            if extras:
                message["extras"] = {"client::notification": extras}
            resp = await client.post(url, json=message)
        else:
            headers = {"Title": _header_text(title)}
            if tags:
                headers["Tags"] = ",".join(tags)
            if priority:
                headers["Priority"] = str(priority)
            if click:
                headers["Click"] = click
            if actions:
                headers["Actions"] = "; ".join(f"view, {label}, {link}" for label, link in actions)
            if attach_url:
                # A link the ntfy app fetches itself. Works on any ntfy
                # server, including self-hosted ones that do not accept
                # uploads.
                resp = await client.post(url, content=body.encode(), headers={
                    **headers, "Attach": attach_url, "Filename": filename})
            elif attachment is not None:
                # The picture is the body; the text moves to a header.
                resp = await client.put(url, content=attachment, headers={
                    **headers, "Filename": filename, "Message": _header_text(body)})
            else:
                resp = await client.post(url, headers=headers, content=body.encode())
            if (attach_url or attachment is not None) and 400 <= resp.status_code < 500:
                # Self-hosted ntfy refuses attachments (400 "attachments not
                # allowed") unless attachment-cache-dir and base-url are set,
                # which is not the default. The alert matters more than its
                # picture: send it again as text.
                print(f"ntfy refused the picture (HTTP {resp.status_code}) — sending text only")
                resp = await client.post(url, headers=headers, content=body.encode())
    except Exception as e:
        return False, f"Could not reach {url.split('/')[2] if '//' in url else url}: {e}"

    if resp.status_code < 300:
        return True, f"HTTP {resp.status_code}"
    return False, f"HTTP {resp.status_code} — {resp.text[:200]}"


async def notify_url_event(event: dict, thumbnail: "asyncio.Future[bool] | None" = None) -> None:
    """An event to ntfy/Gotify. Dings go out at once; motion waits briefly
    for its picture, which says far more than "Motion detected"."""
    settings = load_settings()
    url = str(settings.get("notify_url") or "").strip()
    if not url:
        return
    kind = event_kind(event)
    device_id = str(event.get("device_id", ""))
    event_id = str(event.get("id", ""))

    image = None
    if kind != "ding" and thumbnail is not None:
        try:
            if await asyncio.wait_for(asyncio.shield(thumbnail), NOTIFY_THUMB_WAIT):
                image = await asyncio.to_thread(thumb_path(event_id).read_bytes)
        except Exception:
            image = None

    # Same as Web Push: tapping opens the camera live, the event is a button.
    click = absolute_url(live_link(device_id), settings)
    actions = None
    if click:
        actions = [("See event", absolute_url(event_link(event_id), settings))]
    image_url = absolute_url(thumbnail_url(event_id), settings) if image is not None else None
    # Prefer a link ntfy's app can fetch; it needs an address reachable from
    # outside the home network, i.e. the https dashboard URL. Only without
    # one is the picture uploaded.
    linkable = bool(image_url) and image_url.startswith("https://")
    ok, detail = await post_notification(
        url, device_title(device_id), ALERT_BODIES[kind],
        tags=[NTFY_TAGS[kind]], priority=5 if kind == "ding" else 3,
        click=click, actions=actions,
        attachment=image if "/message" not in url and not linkable else None,
        attach_url=image_url if "/message" not in url and linkable else None,
        filename=f"{event_id}.jpg", image_url=image_url)
    if not ok:
        print(f"Notification failed: {detail}")

# ── Alerts ────────────────────────────────────────────────────────────────────

# Seconds after the event within which the picture may still update the alert.
PUSH_UPDATE_WINDOW = 60


# event id → how many alerts it has raised; an alert that is no longer the
# latest leaves the picture update to the one that is.
_push_seq: dict[str, int] = {}
# event id → its thumbnail capture while that runs, so a merged part reuses it.
_thumb_tasks: dict[str, "asyncio.Task[bool]"] = {}
# event id → KIND_RANK of the highest kind an alert was decided for. Bounded:
# only events still inside their merge window matter.
_alert_rank: dict[str, int] = {}
ALERT_RANK_ENTRIES = 64


async def _push_event(event: dict, thumbnail: "asyncio.Future[bool]") -> None:
    # Speed matters for a ding: the alert goes out now, and the picture
    # follows as an in-place update of the same notification.
    event_id = str(event.get("id", ""))
    seq = _push_seq[event_id] = _push_seq.get(event_id, 0) + 1
    try:
        # A part merged into an event that already has its picture.
        if event.get("thumbnail") and event.get("thumbnail_url"):
            await send_push(event_payload(event, image=event["thumbnail_url"]))
            return
        await send_push(event_payload(event))
        try:
            got = await thumbnail
        except Exception:
            return
        if _push_seq.get(event_id) != seq:
            return
        # Much later, the first alert has been seen (or swiped away); an update
        # would only bring an old event back.
        if (got and event.get("thumbnail_url")
                and time.time() - _event_time(event) <= PUSH_UPDATE_WINDOW):
            await send_push(event_payload(event, image=event["thumbnail_url"], update=True))
    finally:
        if _push_seq.get(event_id) == seq:
            del _push_seq[event_id]


def alert_due(event: dict) -> bool:
    """Whether this event, at its current kind, should alert now.

    An event alerts once per kind it rises to: motion and then the ding of the
    same visit alert twice (the ding replaces the motion notification, same
    tag), a ding and then motion only once, and further motion never again.
    """
    kind = event_kind(event)
    event_id = str(event.get("id", ""))
    rank = KIND_RANK.get(kind, 0)
    if _alert_rank.get(event_id, -1) >= rank:
        return False
    _alert_rank.pop(event_id, None)
    _alert_rank[event_id] = rank
    while len(_alert_rank) > ALERT_RANK_ENTRIES:
        del _alert_rank[next(iter(_alert_rank))]
    return should_alert(kind, event.get("device_id"))


async def process_event(event: dict, merged: bool = False) -> None:
    """Everything that follows a motion or ding event, on the event loop.

    `merged`: a later part of the visit raised the event's kind. It may alert
    again, but shares the event's picture instead of taking a second one.
    """
    alert = alert_due(event)
    event_id = str(event.get("id", ""))
    if merged:
        thumbnail = _thumb_tasks.get(event_id)
        if thumbnail is None:
            thumbnail = asyncio.get_running_loop().create_future()
            thumbnail.set_result(bool(event.get("thumbnail")))
    else:
        thumbnail = asyncio.create_task(capture_thumbnail(event))
        _thumb_tasks[event_id] = thumbnail
        thumbnail.add_done_callback(
            lambda task: _thumb_tasks.pop(event_id, None)
            if _thumb_tasks.get(event_id) is task else None)
    jobs = []
    if alert:
        jobs = [asyncio.create_task(_push_event(event, thumbnail)),
                asyncio.create_task(notify_url_event(event, thumbnail))]
    if not merged:
        try:
            await thumbnail
        except Exception as e:
            print(f"Thumbnail for event {event.get('id')} failed: {e!r}")
    for result in await asyncio.gather(*jobs, return_exceptions=True):
        if isinstance(result, Exception):
            print(f"Alert for event {event.get('id')} failed: {result!r}")


async def send_device_alert(kind: str, device_id: str, device_type: str = "camera",
                            battery: Any = None) -> None:
    """Low battery or connection lost, through every configured channel."""
    if kind == "battery" and device_id in _low_battery_notified:
        return
    if not should_alert(kind, device_id):
        # Not marked as notified: the battery state is republished
        # regularly, so the alert follows once quiet hours, a snooze or a
        # mute are over.
        return
    if kind == "battery":
        _low_battery_notified.add(device_id)
    title = device_title(device_id, device_type)
    if kind == "battery":
        body = f"Battery at {battery}%"
    else:
        body = f"{(device_type or 'camera').title()} offline"
    payload = push_payload(kind=kind, title=title, body=body,
                           tag=f"device-{device_id}-{kind}", url="/", camera_id=device_id)
    settings = load_settings()
    jobs = [send_push(payload)]
    url = str(settings.get("notify_url") or "").strip()
    if url:
        jobs.append(post_notification(url, title, body, tags=[NTFY_TAGS[kind]], priority=3,
                                      click=absolute_url("/", settings)))
    for result in await asyncio.gather(*jobs, return_exceptions=True):
        if isinstance(result, Exception):
            print(f"Device alert failed: {result!r}")
        elif isinstance(result, tuple) and not result[0]:
            print(f"Device alert failed: {result[1]}")

# ── RTSP credentials / URLs ───────────────────────────────────────────────────

def _rtsp_credentials() -> tuple[str, str]:
    """Credentials for ring-mqtt's internal RTSP server.

    ring-mqtt owns these: it stores them as livestream_user/livestream_pass in
    its own config.json, and runs the RTSP server without authentication when
    they are unset. RTSP_USER/RTSP_PASS remain only as a fallback for setups
    that configure ring-mqtt by hand. They are NOT the Ring account login.
    """
    cfg = load_ring_config()
    user   = cfg.get("livestream_user") or RTSP_USER
    passwd = cfg.get("livestream_pass") or RTSP_PASS
    return user, passwd


def rtsp_url(device_id: str, host: str | None = None) -> str:
    """Build the RTSP URL for a device, percent-encoding the credentials.

    `host` defaults to RTSP_HOST (how this process reaches ring-mqtt). Pass
    GO2RTC_RTSP_HOST for URLs written into go2rtc.yaml, which are resolved
    inside the go2rtc container rather than here.

    Encoding matters: an unescaped '@' (as in an email address) or ':' in the
    userinfo produces a URL that ffmpeg and go2rtc cannot parse at all.
    """
    user, passwd = _rtsp_credentials()
    userinfo = f"{quote(user, safe='')}:{quote(passwd, safe='')}@" if user or passwd else ""
    return f"rtsp://{userinfo}{host or RTSP_HOST}:{RTSP_PORT}/{device_id}_live"

# ── go2rtc config ─────────────────────────────────────────────────────────────

# No `rtsp:` override here on purpose. Setting it to :8555 (as earlier versions
# did) collides with go2rtc's default WebRTC port, so the WebRTC TCP listener
# never binds and browsers are left with only an unreachable container-IP UDP
# candidate — a permanently black player. go2rtc's own defaults are correct.
GO2RTC_DEFAULT_CONFIG = """api:
  listen: ':1984'

webrtc:
  listen: ':8555'

# Cameras are added here automatically as they are discovered via MQTT.
streams:
"""

# Matches a stream entry so the source URL can be rewritten in place, keeping
# the rest of the file (comments, formatting) untouched. Scoped to the hosts we
# generate ourselves, so hand-added streams pointing elsewhere are left alone —
# and so an entry written with the wrong one of the two gets corrected.
def _stream_line_pattern() -> re.Pattern:
    """Built on demand so it always reflects the current host settings."""
    hosts = "|".join(re.escape(h) for h in sorted({GO2RTC_RTSP_HOST, RTSP_HOST}))
    return re.compile(
        r"^(\s+[^\s#:]+:\s*)"                                # 1: "  name: "
        r"(rtsp://(?:[^/@\s]*@)?(?:" + hosts + r")"
        + re.escape(f":{RTSP_PORT}") + r"/"
        r"([^/\s]+)_live)\s*$"                               # 2: url, 3: device_id
    )


def ensure_go2rtc_config() -> None:
    """Create go2rtc.yaml if it is missing so go2rtc has something to read."""
    try:
        if not GO2RTC_CONFIG.exists():
            GO2RTC_CONFIG.parent.mkdir(parents=True, exist_ok=True)
            GO2RTC_CONFIG.write_text(GO2RTC_DEFAULT_CONFIG)
            print(f"Created {GO2RTC_CONFIG}")
    except Exception as e:
        print(f"Could not create {GO2RTC_CONFIG}: {e}")


# (path, mtime, size, inode) the cache below was parsed from, and its result.
_go2rtc_cache: tuple[tuple, dict[str, str | None]] | None = None


def _write_go2rtc_config(text: str) -> None:
    global _go2rtc_cache
    GO2RTC_CONFIG.write_text(text)
    # Two writes within one timestamp tick could leave the file's identity
    # unchanged; our own writes therefore drop the cache explicitly.
    _go2rtc_cache = None


def go2rtc_all_streams() -> dict[str, str | None]:
    """Every stream name in go2rtc.yaml → its Ring device_id, or None for a
    hand-written stream pointing at other hardware.

    Cached until the file changes: this is consulted for every camera list,
    MJPEG request and video WebSocket, and parsing YAML with the pure-Python
    loader is slow enough on a Pi to be felt on each of them.
    """
    global _go2rtc_cache
    try:
        st = GO2RTC_CONFIG.stat()
    except OSError:
        return {}
    key = (str(GO2RTC_CONFIG), st.st_mtime_ns, st.st_size, st.st_ino)
    cached = _go2rtc_cache
    if cached is not None and cached[0] == key:
        return cached[1]

    found: dict[str, str | None] = {}
    try:
        cfg = yaml.safe_load(GO2RTC_CONFIG.read_text()) or {}
        for name, url in (cfg.get("streams") or {}).items():
            m = re.search(r"/([^/]+)_live", url) if isinstance(url, str) else None
            found[str(name)] = m.group(1) if m else None
    except Exception:
        # Half-written or invalid: not cached, so the next call tries again.
        return {}
    _go2rtc_cache = (key, found)
    return found


def go2rtc_streams() -> dict[str, str]:
    """stream name → device_id, for the Ring cameras in go2rtc.yaml."""
    return {name: device_id
            for name, device_id in go2rtc_all_streams().items() if device_id}


def _stream_slug(name: str, device_id: str, taken: set[str]) -> str:
    """A go2rtc stream name derived from a friendly name.

    Only ASCII letters, digits and underscores survive, so 'Vordertür' becomes
    'vordertur'. The friendly name itself is kept separately in settings, which
    is what the dashboard displays.
    """
    ascii_name = (unicodedata.normalize("NFKD", name)
                  .encode("ascii", "ignore").decode())
    slug = re.sub(r"[^a-z0-9]+", "_", ascii_name.lower()).strip("_")
    if not slug:
        slug = f"camera_{device_id[-6:]}"
    base, suffix = slug, 2
    while slug in taken:
        slug = f"{base}_{suffix}"
        suffix += 1
    taken.add(slug)
    return slug


def _go2rtc_delete_stream(name: str) -> bool:
    try:
        with httpx.Client(timeout=5) as client:
            resp = client.delete(f"{GO2RTC_URL}/api/streams", params={"src": name})
            return resp.status_code < 300
    except Exception as e:
        print(f"go2rtc API unreachable while removing '{name}': {e}")
    return False


def _go2rtc_put_stream(name: str, src: str) -> bool:
    """Register or update a stream in the running go2rtc via its REST API.

    Avoids a container restart, which would drop every active viewer.
    """
    try:
        with httpx.Client(timeout=5) as client:
            for method in ("PUT", "POST"):
                resp = client.request(
                    method, f"{GO2RTC_URL}/api/streams",
                    params={"name": name, "src": src},
                )
                if resp.status_code < 300:
                    return True
    except Exception as e:
        print(f"go2rtc API unreachable for stream '{name}': {e}")
    return False


def sync_go2rtc_credentials() -> None:
    """Rewrite stream URLs in go2rtc.yaml that are out of date.

    ring-mqtt only writes its livestream credentials once it has connected;
    older configs contain ${RTSP_USER}/${RTSP_PASS} placeholders that go2rtc no
    longer receives; and an entry may name the wrong host if it was written by a
    backend running outside Docker. All three are repaired here.
    """
    global _credentials_synced
    if not GO2RTC_CONFIG.exists():
        return
    changed: dict[str, str] = {}
    try:
        # Shares the lock with every other writer of go2rtc.yaml: this now runs
        # on a worker thread while the MQTT thread may be adding a camera.
        with _discovery_lock:
            lines = GO2RTC_CONFIG.read_text().splitlines(keepends=True)
            pattern = _stream_line_pattern()
            for i, line in enumerate(lines):
                m = pattern.match(line.rstrip("\n"))
                if not m:
                    continue
                prefix, current, device_id = m.groups()
                wanted = rtsp_url(device_id, GO2RTC_RTSP_HOST)
                if current != wanted:
                    lines[i] = f"{prefix}{wanted}\n"
                    changed[prefix.strip().rstrip(":")] = wanted
            if changed:
                _write_go2rtc_config("".join(lines))
                print(f"Updated RTSP credentials for {len(changed)} stream(s)")
            _credentials_synced = _credentials_signature()
        # Outside the lock: each call may wait out a timeout if go2rtc is down.
        for name, url in changed.items():
            _go2rtc_put_stream(name, url)
    except Exception as e:
        print(f"Credential sync error: {e}")


# What the last sync saw. While it still matches there is nothing to repair,
# and the check costs two stat() calls instead of reading and regex-matching
# the whole file on every camera-list request.
_credentials_synced: tuple | None = None
_credentials_task: asyncio.Task | None = None


def _credentials_signature() -> tuple:
    def stamp(path: Path):
        try:
            st = path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None
    return (str(GO2RTC_CONFIG), stamp(GO2RTC_CONFIG),
            str(RING_MQTT_CONFIG), stamp(RING_MQTT_CONFIG),
            GO2RTC_RTSP_HOST, RTSP_HOST, RTSP_PORT, RTSP_USER, RTSP_PASS)


def refresh_go2rtc_credentials() -> None:
    """Start a credential sync in the background if anything changed.

    Called from request handlers, so it must not wait: the sync rewrites a
    file and talks to go2rtc with multi-second timeouts.
    """
    global _credentials_task
    if _credentials_signature() == _credentials_synced:
        return
    if _credentials_task is not None and not _credentials_task.done():
        return
    # The reference is kept so the task cannot be garbage-collected mid-run.
    _credentials_task = asyncio.create_task(asyncio.to_thread(sync_go2rtc_credentials))

def apply_camera_selection(selections: list) -> dict:
    """Write the user's camera choices to go2rtc.yaml and the running go2rtc.

    Only entries for the given devices are touched — comments and hand-written
    streams pointing at other hardware are preserved.
    """
    # The lock keeps auto-discovery on the MQTT thread from inserting a line
    # between this read and write. go2rtc is told afterwards, outside it.
    global _go2rtc_runtime
    with _discovery_lock:
        registered, removed, disabled_count = _rewrite_camera_selection(selections)
    for name in removed:
        _go2rtc_delete_stream(name)
    for slug, src in registered:
        _go2rtc_put_stream(slug, src)
    # The remembered go2rtc listing still names the streams just removed.
    _go2rtc_runtime = None
    return {"enabled": len(registered), "disabled": disabled_count}


def _rewrite_camera_selection(selections: list) -> tuple[list, list, int]:
    ensure_go2rtc_config()
    settings = load_settings()
    names: dict[str, str] = dict(settings.get("camera_names") or {})
    disabled: set[str] = set(settings.get("disabled_cameras") or [])

    lines = GO2RTC_CONFIG.read_text().splitlines(keepends=True)
    pattern = _stream_line_pattern()
    existing: dict[str, int] = {}
    for i, line in enumerate(lines):
        m = pattern.match(line.rstrip("\n"))
        if m:
            existing[m.group(3)] = i

    chosen_ids = {s.device_id for s in selections}
    taken = {n for n, d in go2rtc_streams().items() if d not in chosen_ids}

    drop: set[int] = set()
    appended: list[str] = []
    registered: list[tuple[str, str]] = []
    removed: list[str] = []

    for sel in selections:
        index = existing.get(sel.device_id)

        if not sel.enabled:
            disabled.add(sel.device_id)
            names.pop(sel.device_id, None)
            forget_device(sel.device_id)
            if index is not None:
                drop.add(index)
                match = pattern.match(lines[index].rstrip("\n"))
                if match:
                    removed.append(match.group(1).strip().rstrip(":"))
            continue

        disabled.discard(sel.device_id)
        friendly = sel.name.strip() or f"Camera {sel.device_id[-6:].upper()}"
        names[sel.device_id] = friendly

        slug = _stream_slug(friendly, sel.device_id, taken)
        src = rtsp_url(sel.device_id, GO2RTC_RTSP_HOST)
        entry = f"  {slug}: {src}\n"
        registered.append((slug, src))

        if index is not None:
            previous = pattern.match(lines[index].rstrip("\n"))
            if previous:
                old_name = previous.group(1).strip().rstrip(":")
                if old_name != slug:
                    removed.append(old_name)
            lines[index] = entry
        else:
            appended.append(entry)

    # Rebuild in one pass so removals cannot shift the indices of replacements.
    out = [line for i, line in enumerate(lines) if i not in drop]
    if appended:
        anchor = next((i for i, l in enumerate(out) if l.strip() == "streams:"), None)
        if anchor is None:
            out.append("streams:\n")
            anchor = len(out) - 1
        out[anchor + 1:anchor + 1] = appended

    _write_go2rtc_config("".join(out))

    settings["camera_names"] = names
    settings["disabled_cameras"] = sorted(disabled)
    save_settings(settings)

    _discovered_devices.update(s.device_id for s in selections if s.enabled)
    return registered, removed, len(disabled)

# ── Auto-discovery ────────────────────────────────────────────────────────────

_discovered_devices: set[str] = set()
_discovery_lock = threading.Lock()


def _check_auto_discovery(device_id: str) -> None:
    """Add a stream entry for device_id to go2rtc.yaml if it has none yet."""
    if device_id in _discovered_devices:
        return
    # A camera the user switched off must not reappear on the next MQTT message.
    if device_id in set(load_settings().get("disabled_cameras") or []):
        return

    try:
        with _discovery_lock:
            if device_id in _discovered_devices:
                return

            ensure_go2rtc_config()
            content = GO2RTC_CONFIG.read_text()

            # Already configured?
            if device_id in content:
                _discovered_devices.add(device_id)
                return

            # Build a safe stream name from last 6 chars of device_id
            stream_name = f"camera_{device_id[-6:]}"
            src = rtsp_url(device_id, GO2RTC_RTSP_HOST)

            # Insert after the 'streams:' key
            lines = content.splitlines(keepends=True)
            idx = next((i for i, l in enumerate(lines) if l.strip() == "streams:"), None)
            if idx is None:
                return
            lines.insert(idx + 1, f"  {stream_name}: {src}\n")
            _write_go2rtc_config("".join(lines))
            _discovered_devices.add(device_id)
            print(f"Auto-discovered device {device_id} → stream '{stream_name}'")

        # Register live so the new camera is streamable immediately. Only fall
        # back to a restart (which interrupts active viewers) if the API call
        # fails. On its own thread: this runs on the MQTT network thread, and
        # an unreachable go2rtc would otherwise hold up every message behind
        # this one — including the doorbell press — for its full timeout.
        def register(put=_go2rtc_put_stream, restart=restart_go2rtc) -> None:
            if not put(stream_name, src):
                restart()

        threading.Thread(target=register, daemon=True).start()

    except Exception as e:
        print(f"Auto-discovery error for {device_id}: {e}")

# ── MQTT ──────────────────────────────────────────────────────────────────────

def setup_mqtt() -> mqtt.Client:
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)

    def on_connect(client, userdata, flags, reason_code, properties):
        global _mqtt_connected
        # A refused connection (bad credentials, broker not ready) also lands
        # here; reporting it as connected hid the problem from the preflight.
        _mqtt_connected = not getattr(reason_code, "is_failure", False)
        print(f"MQTT connected (rc={reason_code})")
        if _mqtt_connected:
            client.subscribe("ring/#")

    def on_disconnect(client, userdata, flags, reason_code, properties):
        global _mqtt_connected
        _mqtt_connected = False

    def on_message(client, userdata, msg):
        topic  = msg.topic
        parts  = topic.split("/")

        # ── Snapshot: binary JPEG (do NOT decode to string) ───────────────────
        # ring/<loc>/camera/<device_id>/snapshot/image
        if (len(parts) == 6 and parts[2] == "camera"
                and parts[4] == "snapshot" and parts[5] == "image"):
            device_id = parts[3]
            # ring-mqtt republishes on a timer whether or not the picture
            # changed; an identical one needs no write and no thumbnail reload.
            if snapshots.get(device_id) == msg.payload:
                return
            snapshots[device_id] = msg.payload
            _snapshot_times[device_id] = time.time()
            save_snapshot(device_id)
            schedule(broadcast({"type": "snapshot", "device_id": device_id,
                                "version": int(time.time() * 1000)}))
            return

        # ── Text-based topics ─────────────────────────────────────────────────
        try:
            payload = msg.payload.decode("utf-8", errors="replace")

            # motion/attributes: {"personDetected": true/false, ...}
            # ring/<loc>/camera/<device_id>/motion/attributes
            if (len(parts) == 6 and parts[2] == "camera"
                    and parts[4] == "motion" and parts[5] == "attributes"):
                try:
                    motion_attrs[parts[3]] = json.loads(payload)
                except Exception:
                    pass
                return

            # Live stream progress: ring/<loc>/camera/<id>/stream/attributes
            # {"status": "inactive"|"activating"|"active"|"failed"}
            if (len(parts) == 6 and parts[2] == "camera"
                    and parts[4] == "stream" and parts[5] == "attributes"):
                try:
                    status = json.loads(payload).get("status")
                except Exception:
                    return
                device_id = parts[3]
                if isinstance(status, str) and _stream_statuses.get(device_id) != status:
                    _stream_statuses[device_id] = status
                    schedule(broadcast({"type": "stream_status",
                                        "device_id": device_id, "status": status}))
                return

            # motion / ding events  (ring/<loc>/camera/<id>/motion|ding/state ON)
            if (len(parts) == 6 and parts[2] == "camera"
                    and parts[5] == "state" and payload == "ON"):
                kind = parts[4]
                if kind in ("motion", "ding"):
                    device_id = parts[3]
                    person = bool(
                        motion_attrs.get(device_id, {}).get("personDetected", False)
                        if kind == "motion" else False
                    )
                    now = datetime.now(timezone.utc)
                    timestamp = now.isoformat()
                    # Motion and the ding of one visit are one event: the
                    # same id, picture and notification tag.
                    visit = merge_target(device_id, now.timestamp())
                    if visit is not None:
                        raised = merge_into(visit, kind, person, timestamp)
                        save_events()
                        schedule(broadcast({"type": "event_update", "data": visit,
                                            "escalated": raised is not None}))
                        if raised is not None:
                            schedule(process_event(visit, merged=True))
                        return
                    event: dict = {
                        "id":             str(uuid.uuid4()),
                        "device_id":      device_id,
                        "location_id":    parts[1],
                        "kind":           kind,
                        "timestamp":      timestamp,
                        "person_detected": person,
                        "thumbnail":      False,
                        # Every key a merge may set exists from the start
                        # (see merge_into).
                        "kinds":          [kind],
                        "parts":          [{"kind": kind, "timestamp": timestamp,
                                            "person_detected": person}],
                    }
                    events.insert(0, event)
                    del events[MAX_EVENTS:]
                    save_events()
                    schedule(broadcast({"type": "event", "data": event}))
                    # Alerts and the event's thumbnail; all waiting happens
                    # there, on the event loop, never on this thread.
                    schedule(process_event(event))

                    # Auto-discover new cameras
                    _check_auto_discovery(device_id)

            # info/state: battery, WiFi, firmware
            # ring/<loc>/<camera|chime>/<device_id>/info/state
            if (len(parts) == 6 and parts[4] == "info" and parts[5] == "state"):
                device_type = parts[2]
                device_id   = parts[3]
                location_id = parts[1]

                try:
                    data = json.loads(payload)
                    state = device_states.setdefault(device_id, {
                        "id": device_id, "type": device_type, "location_id": location_id,
                    })
                    before = dict(state)
                    state.update({
                        "battery_level": data.get("batteryLevel"),
                        "firmware":      data.get("firmwareStatus"),
                        "last_update":   data.get("lastUpdate"),
                        "wifi_network":  data.get("wirelessNetwork"),
                        "wifi_signal":   data.get("wirelessSignal"),
                    })
                    # Only when something changed: a republished, identical
                    # state woke every connected browser for nothing.
                    if state != before:
                        schedule(broadcast({"type": "device_state",
                                            "device_id": device_id, "data": state}))

                    # Low battery alert
                    battery = data.get("batteryLevel")
                    if battery is not None:
                        cfg = load_settings()
                        threshold = cfg.get("low_battery_threshold", 20)
                        if cfg.get("notify_on_low_battery", True) and battery <= threshold:
                            # Marked as notified by send_device_alert(), and
                            # only once the alert was actually allowed out.
                            if device_id not in _low_battery_notified:
                                schedule(send_device_alert(
                                    "battery", device_id, device_type, battery))
                        elif battery > threshold:
                            _low_battery_notified.discard(device_id)
                except Exception:
                    pass

            # availability: connection lost/restored
            # ring/<loc>/<camera|chime>/<device_id>/status  — five segments, and
            # the segment is "status". ring-mqtt builds it as
            # `${deviceTopic}/status` (devices/base-ring-device.js); matching
            # "availability" over six segments never fired at all.
            if (len(parts) == 5 and parts[4] == "status"):
                device_id   = parts[3]
                status      = payload.strip().lower()
                prev        = _device_availability.get(device_id)
                _device_availability[device_id] = status
                if status == "offline" and prev != "offline":
                    cfg = load_settings()
                    if cfg.get("notify_on_connection_lost", True):
                        schedule(send_device_alert("offline", device_id, parts[2]))

            # Cameras publish info/state on every ring-mqtt startup — use it
            # for auto-discovery so cameras appear without waiting for a
            # motion event.
            if (len(parts) == 6 and parts[4] == "info" and parts[2] == "camera"):
                _check_auto_discovery(parts[3])

        except Exception as e:
            print(f"MQTT message error: {e}")

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    # connect_async + loop_start: the network thread keeps retrying until the
    # broker answers. A blocking connect() that failed once (broker still
    # starting, DNS not ready) skipped loop_start(), so the webapp never
    # received a single MQTT message until it was restarted.
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    try:
        client.connect_async(MQTT_HOST, MQTT_PORT, 60)
    except Exception as e:
        print(f"MQTT connect failed: {e}")
    client.loop_start()
    return client

# ── Auth middleware ───────────────────────────────────────────────────────────

_UNPROTECTED_PATHS = {"/api/app/status", "/api/app/login", "/api/status",
                      "/api/setup/state"}
_PROTECTED_PREFIXES = ("/api/", "/ws/", "/stream/", "/recordings/", "/proxy/")
# Fetched without cookies — by a phone rendering a notification image — so the
# handlers there check a signature instead of a session.
_PUBLIC_PREFIXES = ("/public/",)


def request_is_authorized(cookies) -> bool:
    """Shared by the HTTP middleware and the WebSocket endpoints.

    The middleware only handles `http` scopes, so the WebSocket routes check
    for themselves — they need to close with a policy code after the handshake
    rather than answer 401.
    """
    if not load_settings().get("app_password_hash"):
        return True
    return session_is_valid(cookies.get("ring_session", ""))


class AuthMiddleware:
    """Refuses protected paths without a session.

    A plain ASGI callable rather than Starlette's BaseHTTPMiddleware: that one
    runs every request through an extra task and memory stream and re-wraps
    each body chunk, which is measurable per MJPEG frame and mp4 chunk on a
    Pi, and it hides client disconnects from streaming responses.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            # Routing matches with root_path removed; so must this check, or a
            # --root-path deployment would expose /<root>/api/... unauthenticated.
            path = scope["path"]
            root = scope.get("root_path") or ""
            if root and path.startswith(root):
                path = path[len(root):] or "/"
            # Anything outside the protected prefixes is the static frontend,
            # which must load for the React app to render the login screen.
            if (path.startswith(_PROTECTED_PREFIXES)
                    and not path.startswith(_PUBLIC_PREFIXES)
                    and path not in _UNPROTECTED_PATHS
                    and not request_is_authorized(HTTPConnection(scope).cookies)):
                response = JSONResponse({"detail": "Not authenticated"}, status_code=401)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


# Already compressed (JPEG, mp4) or a live multipart stream that must not be
# buffered: gzip there only burns CPU. Matched by path rather than content
# type so it holds on Starlette versions whose GZipMiddleware compresses
# every content type.
_UNCOMPRESSED_PREFIXES = ("/stream/", "/recordings/files/", "/api/snapshot/", "/ws/",
                          "/public/")
_UNCOMPRESSED_SUFFIXES = ("/thumbnail",)


class CompressionMiddleware:
    """gzip for JSON and the frontend bundle, which shrink to a fraction —
    the difference between a snappy and a sluggish dashboard over a weak
    uplink — and nothing else."""

    def __init__(self, app, **options):
        self.app = app
        self.gzip = GZipMiddleware(app, **options)

    async def __call__(self, scope, receive, send):
        if (scope["type"] == "http"
                and not scope["path"].startswith(_UNCOMPRESSED_PREFIXES)
                and not scope["path"].endswith(_UNCOMPRESSED_SUFFIXES)):
            await self.gzip(scope, receive, send)
        else:
            await self.app(scope, receive, send)

# ── App lifespan ──────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    global _loop
    _loop = asyncio.get_running_loop()
    ensure_go2rtc_config()
    sync_go2rtc_credentials()
    adopt_existing_install()
    load_events()
    load_snapshots()
    load_sessions()
    # Secret, VAPID keys, subscriptions, orphaned thumbnails.
    await asyncio.to_thread(init_notifications)
    app.state.mqtt = setup_mqtt()
    yield
    app.state.mqtt.loop_stop()
    # Lingering streams would otherwise stay up until the process dies.
    close_all_holds()
    await talk.shutdown()
    # Events and snapshots are written a moment after they arrive; make sure
    # the last ones reach the disk before the container stops.
    await asyncio.to_thread(flush_pending_writes)
    await close_http_client()


app = FastAPI(lifespan=lifespan)
# Level 5 is within a few percent of level 9's ratio at a fraction of the CPU.
# Added first so that authentication stays the outermost layer.
app.add_middleware(CompressionMiddleware, minimum_size=1024, compresslevel=5)
app.add_middleware(AuthMiddleware)
# Two-way talk through go2rtc's Ring source (webapp/talk.py).
app.include_router(talk.router)


def json_route(path: str):
    """Register a GET route whose result is already plain JSON data.

    FastAPI otherwise walks the whole structure through jsonable_encoder
    before serialising it — pure Python, and for a few hundred events or a
    few thousand recordings that is a long stall of the event loop on a Pi.
    The function itself is returned untouched, so it can still be called
    directly for its data.
    """
    def register(fn):
        @functools.wraps(fn)
        async def endpoint(*args, **kwargs):
            return JSONResponse(await fn(*args, **kwargs))
        app.get(path)(endpoint)
        return fn
    return register

# ── Pydantic models ───────────────────────────────────────────────────────────

class RingLoginRequest(BaseModel):
    email: str
    password: str
    # Who the token is for: ring-mqtt (the default, used by setup) or
    # go2rtc's talk stream, which gets a sign-in of its own (webapp/talk.py).
    target: Literal["ring-mqtt", "talk"] = "ring-mqtt"

class RingVerifyRequest(BaseModel):
    session_id: str
    code: str

class SettingsRequest(BaseModel):
    ha_url: str = ""
    ha_token: str | None = None
    record_motion: bool = True
    record_ding: bool = True
    record_duration: int = 60
    retention_days: int = 30
    notify_url: str = ""
    notify_on_motion: bool = True
    notify_on_ding: bool = True
    notify_on_low_battery: bool = True
    low_battery_threshold: int = 20
    notify_on_connection_lost: bool = True
    ha_entity_filter: str = ""
    # Notification rules. Optional: a client that does not know them (or an
    # older UI) leaves them unchanged.
    notify_on_person: bool | None = None
    notify_motion_cooldown: int | None = None
    quiet_hours_enabled: bool | None = None
    quiet_hours_start: str | None = Field(None, pattern=_HHMM.pattern)
    quiet_hours_end: str | None = Field(None, pattern=_HHMM.pattern)
    quiet_hours_allow_ding: bool | None = None
    quiet_hours_tz: str | None = Field(None, max_length=64)
    notify_muted_cameras: list[str] | None = None
    notify_snooze_until: int | None = None
    dashboard_url: str | None = None

class SnoozeRequest(BaseModel):
    minutes: int

class PushSubscribeRequest(BaseModel):
    subscription: dict
    device_name: str = ""

class PushUnsubscribeRequest(BaseModel):
    endpoint: str

class PushTestRequest(BaseModel):
    endpoint: str | None = None

class TestNotificationRequest(BaseModel):
    notify_url: str = ""

class CameraSelection(BaseModel):
    device_id: str
    name: str = ""
    enabled: bool = True

class CameraSelectionRequest(BaseModel):
    cameras: list[CameraSelection]

class AppLoginRequest(BaseModel):
    password: str

class SetPasswordRequest(BaseModel):
    password: str
    current_password: str = ""

# ── Session and login-attempt bookkeeping ─────────────────────────────────────

SESSION_TTL      = 86400 * 30   # matches the cookie lifetime
LOGIN_WINDOW     = 300          # seconds a failed attempt is remembered
LOGIN_MAX_TRIES  = 10           # failures per window before locking out
PENDING_AUTH_TTL = 300          # a 2FA session holds the password in memory


def _session_key(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _prune_sessions() -> None:
    now = time.time()
    for key, expiry in list(app_sessions.items()):
        if expiry <= now:
            del app_sessions[key]


def session_is_valid(token: str) -> bool:
    if not token:
        return False
    # Looks at this one session only. Sweeping the whole table here meant a
    # full copy of it for every HTTP request; login does the sweeping.
    key = _session_key(token)
    expiry = app_sessions.get(key)
    if expiry is None:
        return False
    if expiry <= time.time():
        app_sessions.pop(key, None)
        return False
    return True


def load_sessions() -> None:
    """Restore logins from disk, so a restart or update does not sign every
    browser out. Only token hashes are stored: the file cannot be replayed as
    a cookie by anyone who can read the data directory or a backup of it."""
    try:
        stored = json.loads(SESSIONS_FILE.read_text())
    except Exception:
        return
    if not isinstance(stored, dict) or not isinstance(stored.get("sessions"), dict):
        return
    # Resetting the password by editing settings.json and restarting used to
    # sign everyone out, since sessions lived only in memory. Keep that true.
    if stored.get("password") != _password_fingerprint():
        print("App password changed since the last run — sessions discarded")
        return
    now = time.time()
    app_sessions.clear()
    app_sessions.update({
        key: float(expiry) for key, expiry in stored["sessions"].items()
        if isinstance(key, str) and isinstance(expiry, (int, float)) and expiry > now
    })
    if app_sessions:
        print(f"Restored {len(app_sessions)} sessions")


_sessions_save_lock = threading.Lock()


def _password_fingerprint() -> str:
    pw_hash = load_settings().get("app_password_hash") or ""
    return hashlib.sha256(pw_hash.encode()).hexdigest()[:16]


def save_sessions() -> None:
    # Logins and logouts save from different worker threads; without the lock
    # an older snapshot could be renamed into place last and drop a session.
    with _sessions_save_lock:
        try:
            _atomic_write(SESSIONS_FILE, json.dumps({
                "password": _password_fingerprint(),
                "sessions": dict(app_sessions),
            }), mode=0o600)
        except Exception as e:
            print(f"Could not persist sessions: {e}")


def _login_blocked(client: str) -> bool:
    """True once a client has burned through its failures for this window."""
    now = time.time()
    recent = [t for t in _login_attempts.get(client, []) if now - t < LOGIN_WINDOW]
    if recent:
        _login_attempts[client] = recent
    else:
        _login_attempts.pop(client, None)
    return len(recent) >= LOGIN_MAX_TRIES


def _record_login_failure(client: str) -> None:
    now = time.time()
    # Entries were only ever dropped when the same address tried again, so
    # every address that failed once stayed in memory for good.
    for other, times in list(_login_attempts.items()):
        if not times or now - times[-1] >= LOGIN_WINDOW:
            del _login_attempts[other]
    _login_attempts.setdefault(client, []).append(now)


# One hash at a time. bcrypt is deliberately slow — around a second on a Pi
# Zero — so it runs on a worker thread; without the lock a burst of parallel
# guesses would occupy every core and all pass the lockout check before the
# first failure was recorded.
_password_lock = asyncio.Lock()


def _password_matches(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), password_hash.encode())
    except ValueError:
        # A hash bcrypt cannot parse, or (bcrypt 5+) a password over 72 bytes.
        return False


def prune_pending_auth() -> None:
    """Drop abandoned 2FA sessions — they hold the Ring password in memory."""
    now = time.time()
    for sid, session in list(pending_auth.items()):
        if now - session.get("created", 0) > PENDING_AUTH_TTL:
            del pending_auth[sid]

# ── App authentication ────────────────────────────────────────────────────────

@app.get("/api/app/status")
async def app_auth_status(request: Request):
    settings = load_settings()
    has_password = bool(settings.get("app_password_hash"))
    if not has_password:
        return {"auth_required": False, "authenticated": True}
    token = request.cookies.get("ring_session", "")
    return {
        "auth_required": True,
        "authenticated": session_is_valid(token),
    }


@app.post("/api/app/login")
async def app_login(req: AppLoginRequest, request: Request, response: Response):
    settings = load_settings()
    password_hash = settings.get("app_password_hash", "")
    if not password_hash:
        return {"success": True}

    client = request.client.host if request.client else "unknown"
    async with _password_lock:
        if _login_blocked(client):
            raise HTTPException(
                429, "Too many failed attempts — wait a few minutes and try again")

        if not await asyncio.to_thread(_password_matches, req.password, password_hash):
            _record_login_failure(client)
            raise HTTPException(401, "Wrong password")

    _login_attempts.pop(client, None)
    token = secrets.token_urlsafe(32)
    app_sessions[_session_key(token)] = time.time() + SESSION_TTL
    _prune_sessions()
    await asyncio.to_thread(save_sessions)
    response.set_cookie(
        "ring_session", token,
        httponly=True, samesite="lax",
        max_age=SESSION_TTL,
    )
    return {"success": True}


@app.post("/api/app/logout")
async def app_logout(request: Request, response: Response):
    if app_sessions.pop(_session_key(request.cookies.get("ring_session", "")), None):
        await asyncio.to_thread(save_sessions)
    response.delete_cookie("ring_session")
    return {"success": True}


@app.post("/api/app/set-password")
async def set_password(req: SetPasswordRequest):
    settings = load_settings()
    existing = settings.get("app_password_hash", "")

    # Changing or clearing an existing password requires proving you know it —
    # a session alone is not enough, since a borrowed browser would do.
    async with _password_lock:
        if existing and not await asyncio.to_thread(
                _password_matches, req.current_password, existing):
            raise HTTPException(403, "Current password is incorrect")

        if req.password:
            try:
                hashed = await asyncio.to_thread(
                    bcrypt.hashpw, req.password.encode(), bcrypt.gensalt())
            except ValueError:
                # bcrypt 5 refuses what older versions silently truncated.
                raise HTTPException(400, "Password is too long (72 bytes at most)")
            settings["app_password_hash"] = hashed.decode()
        else:
            settings["app_password_hash"] = ""
    # Re-read rather than save the copy from before the hashing: that took a
    # second or so off the event loop, and another request may have changed
    # settings in the meantime.
    settings = {**load_settings(), "app_password_hash": settings["app_password_hash"]}
    save_settings(settings)

    # Any other browser holding a session is now stale.
    app_sessions.clear()
    await asyncio.to_thread(save_sessions)
    return {"success": True}

# ── Status ────────────────────────────────────────────────────────────────────

@app.get("/api/status")
async def get_status():
    cfg = load_settings()
    return {
        "ring_configured": ring_token_present(),
        "ha_configured": bool(cfg.get("ha_url") and cfg.get("ha_token")),
    }

# ── Guided setup ──────────────────────────────────────────────────────────────

def _tcp_open(host: str, port: str | int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout):
            return True
    except Exception:
        return False


def _writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".ring-off-write-test"
        probe.write_text("")
        probe.unlink()
        return True
    except Exception:
        return False


def setup_is_complete() -> bool:
    return bool(load_settings().get("setup_complete"))


def adopt_existing_install() -> None:
    """Mark setup done for deployments that were configured before the wizard.

    Without this, upgrading users would be sent back through onboarding for an
    install that already works. It runs only when the flag has never been
    written: once the user has finished or explicitly restarted setup, that
    choice is theirs, and re-adopting here would undo "Run setup again" on the
    next restart.
    """
    try:
        stored = json.loads(SETTINGS_FILE.read_text()) if SETTINGS_FILE.exists() else {}
    except Exception as e:
        # A corrupt file must not take the whole app down at startup;
        # load_settings() already falls back to defaults for it.
        print(f"Could not read {SETTINGS_FILE}: {e}")
        return
    if not isinstance(stored, dict) or "setup_complete" in stored:
        return
    if ring_token_present():
        settings = load_settings()
        settings["setup_complete"] = True
        save_settings(settings)
        print("Existing Ring configuration detected — skipping guided setup")


@app.get("/api/setup/state")
async def setup_state():
    cameras = [d for d in device_states.values() if d.get("type") == "camera"]
    return {
        "complete":           setup_is_complete(),
        "ring_authenticated": ring_token_present(),
        "app_password_set":   bool(load_settings().get("app_password_hash")),
        "cameras_found":      len(cameras),
    }


@app.get("/api/setup/preflight")
async def setup_preflight():
    """Health of everything onboarding depends on, with a fix for each failure."""
    checks: list[dict] = []

    def add(key: str, label: str, ok: bool, hint: str, required: bool = True) -> None:
        checks.append({"key": key, "label": label, "ok": ok,
                       "required": required, "hint": None if ok else hint})

    mqtt_ok = _mqtt_connected or await asyncio.to_thread(_tcp_open, MQTT_HOST, MQTT_PORT)
    add("mqtt", "MQTT broker", mqtt_ok,
        f"No broker at {MQTT_HOST}:{MQTT_PORT}. Run `docker compose ps mosquitto` "
        f"— without it no events or devices arrive.")

    # RTSP alone is not enough: ring-mqtt only starts its RTSP server after it
    # has authenticated with Ring, so on a fresh install this check failed, the
    # wizard's Continue stayed disabled, and the Ring sign-in step — the thing
    # that would bring RTSP up — was unreachable.
    ring_mqtt_ok = (await asyncio.to_thread(_tcp_open, RTSP_HOST, RING_MQTT_UI_PORT)
                    or await asyncio.to_thread(_tcp_open, RTSP_HOST, RTSP_PORT))
    add("ring_mqtt", "ring-mqtt bridge", ring_mqtt_ok,
        "ring-mqtt is not answering. It shuts down on startup when "
        "data/ring-mqtt/config.json is missing — check `docker compose logs ring-mqtt`.")

    go2rtc_ok = False
    try:
        resp = await asyncio.wait_for(
            http_client().get(f"{GO2RTC_URL}/api/streams"), 3)
        go2rtc_ok = resp.status_code < 400
    except Exception:
        pass
    add("go2rtc", "go2rtc streaming", go2rtc_ok,
        f"No response from {GO2RTC_URL}. Everything else works; live video will not.",
        required=False)

    # On a worker thread: the recordings folder is often a network mount, and
    # creating a file on one that has gone away can hang for a long time.
    add("config", "Camera config writable",
        await asyncio.to_thread(_writable, GO2RTC_CONFIG.parent),
        f"Cannot write to {GO2RTC_CONFIG.parent}. Cameras cannot be added automatically.")

    add("videos", "Recordings folder writable",
        await asyncio.to_thread(_writable, VIDEO_PATH),
        f"Cannot write to {VIDEO_PATH}. Event clips cannot be saved.", required=False)

    # Only ever fails after a viewer actually hit the problem; until then
    # there is nothing to judge it by.
    add("webrtc", "WebRTC address", _webrtc_unresolved is None,
        f"Browsers open this dashboard as '{_webrtc_unresolved}', a name this "
        f"container cannot resolve, so live video cannot connect over WebRTC and "
        f"falls back to much heavier playback. Set WEBRTC_CANDIDATE_HOST to this "
        f"machine's IP address (several may be given, comma-separated).",
        required=False)

    return {
        "ok": all(c["ok"] for c in checks if c["required"]),
        "checks": checks,
    }


def camera_config_list() -> list[dict]:
    """Every known camera with its name and on/off state.

    device_states only holds what MQTT has published since this process started,
    and ring-mqtt re-announces on its own schedule. Cameras already configured,
    named or disabled are merged in, so a restart never makes a working install
    look empty.
    """
    settings = load_settings()
    names = settings.get("camera_names") or {}
    disabled = set(settings.get("disabled_cameras") or [])

    chime_ids = {d for d, s in device_states.items() if s.get("type") == "chime"}
    camera_ids = ({d for d, s in device_states.items() if s.get("type") == "camera"}
                  | set(go2rtc_streams().values())
                  | set(names) | disabled) - chime_ids

    return [
        {
            "device_id":     device_id,
            "name":          names.get(device_id) or f"Camera {device_id[-6:].upper()}",
            "enabled":       device_id not in disabled,
            "battery_level": device_states.get(device_id, {}).get("battery_level"),
            "wifi_signal":   device_states.get(device_id, {}).get("wifi_signal"),
            "has_snapshot":  device_id in snapshots,
        }
        for device_id in sorted(camera_ids)
    ]


@app.get("/api/cameras/config")
async def get_camera_config():
    """Camera names and toggles, for the wizard and the settings sheet alike."""
    return camera_config_list()


@app.post("/api/cameras/config")
async def save_camera_config(req: CameraSelectionRequest):
    # Rewrites go2rtc.yaml and then calls go2rtc once per camera with a
    # multi-second timeout; inline, a stopped go2rtc froze every other request
    # and WebSocket for the duration.
    return await asyncio.to_thread(apply_camera_selection, req.cameras)


@app.get("/api/setup/discovered")
async def setup_discovered():
    """Devices seen on MQTT so far, for live progress during onboarding."""
    chime_ids = {d for d, s in device_states.items() if s.get("type") == "chime"}
    cameras = camera_config_list()
    chimes = [
        {
            "device_id":     device_id,
            "name":          f"Chime {device_id[-4:].upper()}",
            "enabled":       True,
            "battery_level": device_states[device_id].get("battery_level"),
            "wifi_signal":   device_states[device_id].get("wifi_signal"),
            "has_snapshot":  False,
        }
        for device_id in sorted(chime_ids)
    ]
    return {
        "ring_authenticated": ring_token_present(),
        "mqtt_connected":     _mqtt_connected,
        "cameras":            cameras,
        "chimes":             chimes,
    }


@app.post("/api/setup/test-notification")
async def setup_test_notification(req: TestNotificationRequest):
    """Prove the notification URL works before relying on it for a real event."""
    url = (req.notify_url or load_settings().get("notify_url", "")).strip()
    if not url:
        raise HTTPException(400, "Enter a notification URL first")
    ok, detail = await post_notification(
        url, "openring", "Test notification — alerts are working.")
    return {"ok": ok, "detail": detail}


@app.post("/api/setup/complete")
async def setup_finish():
    settings = load_settings()
    settings["setup_complete"] = True
    save_settings(settings)
    return {"success": True}


@app.post("/api/setup/reset")
async def setup_reset():
    """Re-run the wizard from the settings sheet."""
    settings = load_settings()
    settings["setup_complete"] = False
    save_settings(settings)
    return {"success": True}

# ── Ring auth ─────────────────────────────────────────────────────────────────

def _capture_token(hardware_id: str | None = None) -> tuple[Auth, dict]:
    """An Auth that records its token through the public updater callback.

    python-ring-doorbell's third constructor argument exists exactly for this.
    Reading `auth._token` instead worked but depended on a private attribute, so
    a routine dependency bump could have broken Ring sign-in silently.

    `hardware_id` is only given for the talk sign-in: Ring keys its authorized
    client devices by it, and talk must not share ring-mqtt's.
    """
    captured: dict = {}
    auth = Auth(USER_AGENT, None, captured.update, hardware_id)
    return auth, captured


async def _finish_ring_sign_in(target: str, token: str, hardware_id: str | None) -> dict:
    """Hand a fresh refresh token to whoever the sign-in was for."""
    if target == "talk":
        return await talk.enable(token, hardware_id or talk.hardware_id())
    save_ring_token(token)
    # The Docker client is synchronous and a restart takes seconds.
    await asyncio.to_thread(restart_ring_mqtt)
    return {"success": True}


def _refresh_token_from(auth: Auth, captured: dict) -> str:
    token = captured.get("refresh_token")
    if token:
        return token
    # Older releases only populate the callback on a later refresh.
    token = getattr(auth, "_token", {}).get("refresh_token")
    if not token:
        raise HTTPException(502, "Ring returned no refresh token")
    return token


@app.post("/api/auth/ring")
async def ring_login(req: RingLoginRequest):
    hardware_id = talk.hardware_id() if req.target == "talk" else None
    auth, captured = _capture_token(hardware_id) if hardware_id else _capture_token()
    try:
        await auth.async_fetch_token(req.email, req.password)
        token = _refresh_token_from(auth, captured)
        await auth.async_close()
        return await _finish_ring_sign_in(req.target, token, hardware_id)
    except Requires2FAError:
        sid = str(uuid.uuid4())
        prune_pending_auth()
        pending_auth[sid] = {"auth": auth, "captured": captured, "email": req.email,
                             "password": req.password, "created": time.time(),
                             "target": req.target, "hardware_id": hardware_id}
        return {"needs_2fa": True, "session_id": sid}
    except HTTPException:
        raise
    except Exception as e:
        # Nothing will use this Auth again; left open, every failed sign-in
        # leaked its HTTP session.
        try:
            await auth.async_close()
        except Exception:
            pass
        raise HTTPException(400, str(e))


@app.post("/api/auth/ring/verify")
async def ring_verify(req: RingVerifyRequest):
    prune_pending_auth()
    session = pending_auth.get(req.session_id)
    if not session:
        raise HTTPException(400, "Invalid or expired session — please log in again")
    auth: Auth = session["auth"]
    try:
        await auth.async_fetch_token(session["email"], session["password"], req.code)
        token = _refresh_token_from(auth, session.get("captured", {}))
        await auth.async_close()
        pending_auth.pop(req.session_id, None)
        return await _finish_ring_sign_in(session.get("target", "ring-mqtt"), token,
                                          session.get("hardware_id"))
    except HTTPException:
        raise
    except Exception as e:
        # The session is deliberately kept: a mistyped code, or a failure while
        # saving the token, should not force the user back through email and
        # password. Abandoned sessions are cleaned up by their TTL.
        raise HTTPException(400, str(e))

# ── Cameras ───────────────────────────────────────────────────────────────────

# How long the camera list may wait for go2rtc, and how long its answer is
# reused. go2rtc only contributes streams that are not in go2rtc.yaml.
GO2RTC_LIST_TIMEOUT = 1.5
GO2RTC_LIST_TTL     = 15

# (monotonic time of the last attempt, stream name → device_id or None)
_go2rtc_runtime: tuple[float, dict[str, str | None]] | None = None
_go2rtc_runtime_task: asyncio.Task | None = None


async def _query_go2rtc_streams(timeout: float | None = None) -> None:
    """Ask the running go2rtc which streams it has; keep the last answer if
    it does not reply."""
    global _go2rtc_runtime
    try:
        resp = await asyncio.wait_for(
            http_client().get(f"{GO2RTC_URL}/api/streams"),
            timeout or GO2RTC_LIST_TIMEOUT)
        found: dict[str, str | None] = {}
        for name, info in resp.json().items():
            device_id = None
            # go2rtc reports `"producers": null` for an idle stream.
            for p in (info.get("producers") or []) if isinstance(info, dict) else []:
                m = re.search(r"/([^/]+)_live", p.get("url", "")) if isinstance(p, dict) else None
                if m:
                    device_id = m.group(1)
                    break
            found[name] = device_id
        _go2rtc_runtime = (time.monotonic(), found)
    except Exception:
        pass


async def go2rtc_runtime_streams(wait: bool) -> dict[str, str | None]:
    """Streams known to the running go2rtc, as of its last answer.

    Never holds a request up when `wait` is False: the answer is refreshed in
    the background and shows up in the next listing. With `wait`, the very
    first call gives go2rtc a brief chance to reply.
    """
    global _go2rtc_runtime, _go2rtc_runtime_task
    cached = _go2rtc_runtime
    now = time.monotonic()
    if cached is None or now - cached[0] > GO2RTC_LIST_TTL:
        # Recorded before asking, so requests arriving meanwhile neither
        # queue up behind an unanswered call nor start one of their own.
        _go2rtc_runtime = (now, cached[1] if cached else {})
        if cached is None and wait:
            await _query_go2rtc_streams()
        elif _go2rtc_runtime_task is None or _go2rtc_runtime_task.done():
            _go2rtc_runtime_task = asyncio.create_task(_query_go2rtc_streams())
    current = _go2rtc_runtime
    return current[1] if current else {}


@json_route("/api/cameras")
async def get_cameras():
    # go2rtc.yaml is the source of truth and is always at hand. Waiting on
    # go2rtc's API for the list — as this used to, for up to 5 s, answering
    # "no cameras" if it was slow or down — made the whole dashboard depend
    # on a service that is only needed for streams someone registered by hand.
    refresh_go2rtc_credentials()
    configured = go2rtc_all_streams()
    streams = dict(configured)
    # With cameras to show, go2rtc is not waited for at all. Only an empty
    # config is worth a short pause: go2rtc's answer is then the whole list.
    for name, device_id in (await go2rtc_runtime_streams(wait=not streams)).items():
        if streams.get(name) is None:
            streams[name] = device_id
    friendly_names = load_settings().get("camera_names") or {}

    return [
        {
            "id": name,
            "name": (friendly_names.get(device_id) if device_id else None)
                    or name.replace("_", " ").title(),
            "stream": name,
            "device_id": device_id,
            "has_snapshot": device_id in snapshots if device_id else False,
            "talk": talk.available(device_id),
            # "ring": live view and talk on one go2rtc Ring session (talk.py).
            "live_source": talk.live_source(device_id),
        }
        # By name, which is the order go2rtc's own listing had. Ring streams
        # exist in go2rtc only while someone watches or talks and are not cameras.
        for name, device_id in sorted(streams.items())
        if not talk.is_ring_stream(name, configured)
    ]

# ── Snapshot ──────────────────────────────────────────────────────────────────

def _etag_matches(request: Request, etag: str) -> bool:
    candidates = request.headers.get("if-none-match", "")
    return any(c.strip().removeprefix("W/") in (etag, "*")
               for c in candidates.split(","))


@app.get("/api/snapshot/{device_id}")
async def get_snapshot(device_id: str, request: Request):
    """The latest JPEG. A `?v=` query (the version from the WebSocket
    "snapshot" message) is accepted purely as a cache-buster for <img> tags."""
    data = snapshots.get(device_id)
    if not data:
        raise HTTPException(404, "No snapshot available")
    # Still revalidated every time, but an unchanged picture now costs a 304
    # instead of the whole JPEG — per camera, per dashboard refresh.
    etag = snapshot_etag(device_id, data)
    headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
    if _etag_matches(request, etag):
        return Response(status_code=304, headers=headers)
    return Response(content=data, media_type="image/jpeg", headers=headers)

# ── Events / devices ──────────────────────────────────────────────────────────

@json_route("/api/events")
async def get_events():
    return events


@json_route("/api/devices")
async def get_devices():
    return device_states

# ── Settings / HA ─────────────────────────────────────────────────────────────

@app.get("/api/settings")
async def get_settings():
    s = load_settings()
    return {
        "ha_url":           s.get("ha_url", ""),
        "ha_token_set":     bool(s.get("ha_token")),
        "record_motion":    s.get("record_motion", True),
        "record_ding":      s.get("record_ding", True),
        "record_duration":  s.get("record_duration", 60),
        "retention_days":   s.get("retention_days", 30),
        "notify_url":                s.get("notify_url", ""),
        "notify_on_motion":          s.get("notify_on_motion", True),
        "notify_on_ding":            s.get("notify_on_ding", True),
        "notify_on_low_battery":     s.get("notify_on_low_battery", True),
        "low_battery_threshold":     s.get("low_battery_threshold", 20),
        "notify_on_connection_lost": s.get("notify_on_connection_lost", True),
        "ha_entity_filter": s.get("ha_entity_filter", ""),
        "app_password_set": bool(s.get("app_password_hash")),
        **{key: s.get(key, SETTINGS_DEFAULTS[key]) for key in NOTIFY_RULE_KEYS},
    }


NOTIFY_RULE_KEYS = ("notify_on_person", "notify_motion_cooldown", "quiet_hours_enabled",
                    "quiet_hours_start", "quiet_hours_end", "quiet_hours_allow_ding",
                    "quiet_hours_tz",
                    "notify_muted_cameras", "notify_snooze_until", "dashboard_url")


def _time_zone(value: str) -> str:
    value = value.strip()
    if value:
        try:
            ZoneInfo(value)
        except Exception:
            raise HTTPException(422, f"Unknown time zone '{value}'")
    return value


def _dashboard_url(value: str) -> str:
    value = value.strip().rstrip("/")
    parts = urlsplit(value)
    if value and (parts.scheme not in ("http", "https") or not parts.hostname
                  or parts.query or parts.fragment):
        raise HTTPException(400, "Dashboard URL must look like https://ringoff.example.ts.net")
    return value


@app.post("/api/settings")
async def save_settings_route(req: SettingsRequest):
    current = load_settings()
    updated = {
        **current,
        "ha_url":           req.ha_url,
        "ha_token":         req.ha_token if req.ha_token else current.get("ha_token", ""),
        "record_motion":    req.record_motion,
        "record_ding":      req.record_ding,
        "record_duration":  max(10, min(300, req.record_duration)),
        "retention_days":   max(0, req.retention_days),
        "notify_url":                req.notify_url,
        "notify_on_motion":          req.notify_on_motion,
        "notify_on_ding":            req.notify_on_ding,
        "notify_on_low_battery":     req.notify_on_low_battery,
        "low_battery_threshold":     max(1, min(100, req.low_battery_threshold)),
        "notify_on_connection_lost": req.notify_on_connection_lost,
        "ha_entity_filter":          req.ha_entity_filter,
    }
    rules = {
        "notify_on_person":       req.notify_on_person,
        "notify_motion_cooldown": None if req.notify_motion_cooldown is None
                                  else max(0, min(1440, req.notify_motion_cooldown)),
        "quiet_hours_enabled":    req.quiet_hours_enabled,
        "quiet_hours_start":      req.quiet_hours_start,
        "quiet_hours_end":        req.quiet_hours_end,
        "quiet_hours_allow_ding": req.quiet_hours_allow_ding,
        "quiet_hours_tz":         None if req.quiet_hours_tz is None
                                  else _time_zone(req.quiet_hours_tz),
        "notify_muted_cameras":   None if req.notify_muted_cameras is None
                                  else sorted({c[:64] for c in req.notify_muted_cameras if c})[:200],
        "notify_snooze_until":    None if req.notify_snooze_until is None
                                  else max(0, req.notify_snooze_until),
        "dashboard_url":          None if req.dashboard_url is None
                                  else _dashboard_url(req.dashboard_url),
    }
    updated.update({key: value for key, value in rules.items() if value is not None})
    save_settings(updated)
    return {"success": True}


@app.post("/api/notify/snooze")
async def snooze_notifications(req: SnoozeRequest):
    """Silence every alert for a while; 0 minutes ends a snooze."""
    minutes = max(0, min(7 * 24 * 60, req.minutes))
    until = int(time.time()) + minutes * 60 if minutes else 0
    settings = load_settings()
    settings["notify_snooze_until"] = until
    save_settings(settings)
    return {"snooze_until": until}

# ── Event thumbnails (routes) ─────────────────────────────────────────────────

def _read_thumbnail(event_id: str) -> tuple[bytes, str] | None:
    try:
        path = thumb_path(event_id)
        st = path.stat()
        return path.read_bytes(), f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
    except OSError:
        return None


async def _thumbnail_response(event_id: str, request: Request) -> Response:
    if not _EVENT_ID.match(event_id):
        raise HTTPException(404, "No thumbnail")
    found = await asyncio.to_thread(_read_thumbnail, event_id)
    if found is None:
        raise HTTPException(404, "No thumbnail")
    data, etag = found
    # An event's picture never changes once taken.
    headers = {"ETag": etag, "Cache-Control": "private, max-age=86400"}
    if _etag_matches(request, etag):
        return Response(status_code=304, headers=headers)
    return Response(content=data, media_type="image/jpeg", headers=headers)


@app.get("/api/events/{event_id}/thumbnail")
async def get_event_thumbnail(event_id: str, request: Request):
    return await _thumbnail_response(event_id, request)


@app.get("/public/thumb/{filename}")
async def public_thumbnail(filename: str, request: Request, sig: str = ""):
    """The event picture for notification images, which phones fetch without
    our cookie. Only a URL we handed out (signed per event) works."""
    event_id = filename.removesuffix(".jpg")
    if not filename.endswith(".jpg") or not _EVENT_ID.match(event_id):
        raise HTTPException(404, "No thumbnail")
    # Checked before looking for the file, so a guess learns nothing.
    if not sig or not hmac.compare_digest(sig.encode(), thumb_signature(event_id).encode()):
        raise HTTPException(403, "Invalid signature")
    return await _thumbnail_response(event_id, request)

# ── Web Push (routes) ─────────────────────────────────────────────────────────

@app.get("/api/push/key")
async def push_key():
    _, public = await asyncio.to_thread(vapid_keys)
    return {"public_key": public}


@app.post("/api/push/subscribe")
async def push_subscribe(req: PushSubscribeRequest):
    try:
        sub_id = await asyncio.to_thread(upsert_subscription, req.subscription, req.device_name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"id": sub_id}


@app.post("/api/push/unsubscribe")
async def push_unsubscribe(req: PushUnsubscribeRequest):
    await asyncio.to_thread(remove_subscription, req.endpoint)
    return {"success": True}


@app.get("/api/push/devices")
async def push_devices():
    # Never the keys or the full endpoint: the endpoint is itself a
    # credential for sending to that device.
    return [
        {"id": s["id"], "device_name": s.get("device_name"), "created": s.get("created"),
         "last_success": s.get("last_success"), "last_error": s.get("last_error"),
         "endpoint_host": urlsplit(s["endpoint"]).hostname}
        for s in await asyncio.to_thread(push_subscriptions)
    ]


@app.delete("/api/push/devices/{sub_id}")
async def push_delete_device(sub_id: str):
    if not await asyncio.to_thread(remove_subscription, None, sub_id):
        raise HTTPException(404, "No such device")
    return {"success": True}


@app.post("/api/push/test")
async def push_test(req: PushTestRequest):
    if req.endpoint is not None and not any(
            s["endpoint"] == req.endpoint for s in await asyncio.to_thread(push_subscriptions)):
        raise HTTPException(404, "This device is not subscribed")
    payload = push_payload(kind="test", title="openring",
                           body="Test notification — alerts are working.",
                           tag="test", url="/", camera_id=None)
    return await send_push(payload, req.endpoint)


def ha_filter_terms() -> list[str]:
    """Substrings that mark a Home Assistant entity as interesting.

    Configurable because entity names are language-specific — the default list
    used to be hardcoded and included one German word from the author's own
    setup, which matched nothing for anyone else.
    """
    raw = load_settings().get("ha_entity_filter") or ""
    terms = [t.strip().lower() for t in raw.split(",") if t.strip()]
    return terms or ["ring", "doorbell"]


@app.get("/api/ha/entities")
async def get_ha_entities():
    settings = load_settings()
    if not settings.get("ha_url") or not settings.get("ha_token"):
        raise HTTPException(400, "Home Assistant not configured")
    try:
        resp = await http_client().get(
            f"{settings['ha_url'].rstrip('/')}/api/states",
            headers={"Authorization": f"Bearer {settings['ha_token']}"},
        )
        if resp.status_code != 200:
            raise HTTPException(resp.status_code, "HA API error")
        terms = ha_filter_terms()
        return [
            e for e in resp.json()
            if any(term in e["entity_id"].lower()
                   or term in str(e.get("attributes", {})
                                   .get("friendly_name", "")).lower()
                   for term in terms)
        ]
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"Could not reach Home Assistant: {e}")

# ── Recordings browser ────────────────────────────────────────────────────────

def list_recordings() -> list[dict]:
    clips = []
    try:
        device_dirs = sorted(os.scandir(VIDEO_PATH), key=lambda e: e.name)
    except OSError:
        return []
    for device_dir in device_dirs:
        try:
            if not device_dir.is_dir():
                continue
            found = [e for e in os.scandir(device_dir.path) if e.name.endswith(".mp4")]
        except OSError:
            continue
        for clip in sorted(found, key=lambda e: e.name, reverse=True):
            try:
                stat = clip.stat()
            except OSError:
                # Removed by the recorder's retention sweep since it was
                # listed; that used to fail the whole request.
                continue
            clips.append({
                "device_id": device_dir.name,
                "filename":  clip.name,
                "path":      f"{device_dir.name}/{clip.name}",
                "size":      stat.st_size,
                "created":   datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
                "started":   clip_started(clip.name),
                "kind":      "ding" if "_ding" in clip.name[:-4] else "motion",
            })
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


@json_route("/api/recordings")
async def get_recordings():
    # A directory walk with a stat per clip, possibly on a NAS mount: on a
    # worker thread, or every viewer and WebSocket waits for the disk.
    return await asyncio.to_thread(list_recordings)


def _clip_path(device_id: str, filename: str) -> Path:
    """Resolve a clip inside VIDEO_PATH, or raise. Only .mp4 files qualify."""
    for part in (device_id, filename):
        if (not part or part in (".", "..") or ".." in part
                or "/" in part or "\\" in part or part.startswith(".")):
            raise HTTPException(400, "Invalid path")
    clip_path = VIDEO_PATH / device_id / filename
    if clip_path.suffix != ".mp4" or not clip_path.is_file():
        raise HTTPException(404, "Clip not found")
    return clip_path


CLIP_CHUNK_SIZE = 512 * 1024


@app.get("/recordings/files/{device_id}/{filename}")
async def serve_recording(device_id: str, filename: str, request: Request):
    def locate() -> tuple[Path, int]:
        path = _clip_path(device_id, filename)
        return path, path.stat().st_size

    clip_path, file_size = await asyncio.to_thread(locate)
    range_header = request.headers.get("range")

    def make_iter(start: int = 0, end: int | None = None):
        # Each chunk is a round trip to a worker thread and back. At 64 KB a
        # 20 MB clip took over 300 of them; browsers ask for ranges anyway, so
        # the larger buffer is rarely held for long.
        chunk_size = CLIP_CHUNK_SIZE
        with open(clip_path, "rb") as f:
            f.seek(start)
            remaining = (end - start + 1) if end is not None else None
            while True:
                to_read = min(chunk_size, remaining) if remaining is not None else chunk_size
                chunk = f.read(to_read)
                if not chunk:
                    break
                yield chunk
                if remaining is not None:
                    remaining -= len(chunk)
                    if remaining <= 0:
                        break

    if range_header:
        # Support Range requests for video scrubbing
        match = re.match(r"bytes=(\d+)-(\d*)", range_header)
        if match:
            start = int(match.group(1))
            end = int(match.group(2)) if match.group(2) else file_size - 1
            end = min(end, file_size - 1)
            if start >= file_size or start > end:
                # Unsatisfiable: a negative length used to reach f.read() and 500.
                return Response(status_code=416,
                                headers={"Content-Range": f"bytes */{file_size}"})
            return StreamingResponse(
                make_iter(start, end),
                status_code=206,
                media_type="video/mp4",
                headers={
                    "Content-Range":  f"bytes {start}-{end}/{file_size}",
                    "Content-Length": str(end - start + 1),
                    "Accept-Ranges":  "bytes",
                },
            )

    return StreamingResponse(
        make_iter(),
        media_type="video/mp4",
        headers={
            "Content-Length":      str(file_size),
            "Accept-Ranges":       "bytes",
            "Content-Disposition": f'inline; filename="{filename}"',
        },
    )


@app.delete("/api/recordings/{device_id}/{filename}")
async def delete_recording(device_id: str, filename: str):
    # Same rules as serving: this used to delete any file in a camera folder.
    def remove() -> None:
        # missing_ok: the retention sweep may get there first.
        _clip_path(device_id, filename).unlink(missing_ok=True)

    await asyncio.to_thread(remove)
    return {"success": True}

# ── MJPEG streaming via ffmpeg ────────────────────────────────────────────────

async def _get_device_id(stream_name: str) -> str | None:
    # go2rtc.yaml first: producers is empty unless the stream is already being
    # viewed, which is exactly when the MJPEG fallback is needed.
    device_id = go2rtc_streams().get(stream_name)
    if device_id:
        return device_id
    await _query_go2rtc_streams(timeout=3)
    current = _go2rtc_runtime
    return current[1].get(stream_name) if current else None


def mjpeg_command(src: str) -> list[str]:
    """ffmpeg arguments for the MJPEG fallback.

    Decoding cannot be avoided, but everything after it can be made cheap:
    frames are dropped to MJPEG_FPS *before* scaling and JPEG encoding, and
    scaled down to MJPEG_HEIGHT (never up) with the fastest scaler. The
    previous full-resolution 15 fps at quality 5 pinned a Pi Zero's CPU for a
    single viewer and starved the rest of the stack.
    """
    filters = [f"fps={MJPEG_FPS}"]
    if MJPEG_HEIGHT:
        # -2 keeps the aspect ratio with an even width.
        filters.append(f"scale=-2:'min({MJPEG_HEIGHT},ih)':flags=fast_bilinear")
    return [
        "ffmpeg",
        "-loglevel", "error",
        "-rtsp_transport", "tcp",
        # Socket timeout, which also bounds the wait for DESCRIBE: a
        # waking battery camera needs well over 20 s.
        "-timeout", str(int(STREAM_WAKE_TIMEOUT * 1_000_000)),
        "-i", src,
        "-an",
        "-vf", ",".join(filters),
        "-f", "mpjpeg",
        "-q:v", str(MJPEG_QUALITY),
        "pipe:1",
    ]


_mjpeg_viewers: dict[str, int] = {}   # stream name → running transcodes


def _mjpeg_acquire(stream_name: str) -> bool:
    if MJPEG_MAX_TOTAL and sum(_mjpeg_viewers.values()) >= MJPEG_MAX_TOTAL:
        return False
    if MJPEG_MAX_PER_STREAM and _mjpeg_viewers.get(stream_name, 0) >= MJPEG_MAX_PER_STREAM:
        return False
    _mjpeg_viewers[stream_name] = _mjpeg_viewers.get(stream_name, 0) + 1
    return True


def _mjpeg_release(stream_name: str) -> None:
    left = _mjpeg_viewers.get(stream_name, 0) - 1
    if left > 0:
        _mjpeg_viewers[stream_name] = left
    else:
        _mjpeg_viewers.pop(stream_name, None)


class MjpegResponse(StreamingResponse):
    """Gives its transcode slot back however the response ends.

    Releasing in the generator's `finally` is not enough: a client that
    disconnects before the first chunk is requested never starts the
    generator, and the slot would stay taken until the next restart.
    """

    def __init__(self, *args, stream_name: str, **kwargs):
        super().__init__(*args, **kwargs)
        self.stream_name = stream_name

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            _mjpeg_release(self.stream_name)


@app.get("/stream/{stream_name}")
async def stream_mjpeg(stream_name: str):
    device_id = await _get_device_id(stream_name)
    if not device_id:
        raise HTTPException(404, f"No RTSP source found for stream '{stream_name}'")

    # Every viewer is its own software transcode. Past a handful the machine
    # stops serving anyone, so further ones are turned away instead.
    # Built before taking a slot: anything that raises between the acquire and
    # the MjpegResponse that releases it would hold the slot until a restart.
    command = mjpeg_command(rtsp_url(device_id))

    if not _mjpeg_acquire(stream_name):
        raise HTTPException(503, "Too many MJPEG viewers — try again shortly",
                            headers={"Retry-After": "5"})

    async def generate():
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            while True:
                # Whole frames where possible: 4 KB reads meant a dozen or
                # more wake-ups and ASGI messages per JPEG.
                chunk = await proc.stdout.read(65536)
                if not chunk:
                    break
                yield chunk
        finally:
            try:
                proc.kill()
            except Exception:
                pass
            await proc.wait()

    return MjpegResponse(
        generate(),
        media_type="multipart/x-mixed-replace; boundary=ffmpeg",
        headers={"Cache-Control": "no-store"},
        stream_name=stream_name,
    )

# ── go2rtc HTTP proxy ─────────────────────────────────────────────────────────

# go2rtc's player script changes only when go2rtc is updated, yet every page
# load fetched it from go2rtc again and the browser was told nothing about
# caching it.
SCRIPT_CACHE_TTL     = 300          # seconds before go2rtc is asked again
SCRIPT_CACHE_ENTRIES = 8
SCRIPT_CACHE_BYTES   = 1024 * 1024
# path → (monotonic fetch time, body, content type, etag)
_script_cache: dict[str, tuple[float, bytes, str, str]] = {}


@app.get("/proxy/go2rtc/{path:path}")
async def proxy_go2rtc(request: Request, path: str):
    # The frontend only loads go2rtc's player script through here. Forwarding
    # arbitrary methods and paths exposed go2rtc's whole REST API — including
    # POST /api/streams, which can register exec: sources — and /api/config,
    # which contains the RTSP credentials.
    if not re.fullmatch(r"[A-Za-z0-9_\-]+\.js", path):
        raise HTTPException(404, "Not found")

    cached = _script_cache.get(path)
    if cached is None or time.monotonic() - cached[0] > SCRIPT_CACHE_TTL:
        try:
            # Neither the browser's headers nor its query string are passed
            # on, and only the content type comes back: relaying both ways
            # verbatim would hand the browser a Content-Encoding header for a
            # body httpx has already decoded.
            resp = await http_client().get(f"{GO2RTC_URL}/{path}")
        except Exception as e:
            if cached is None:
                raise HTTPException(502, f"go2rtc unreachable: {e}")
            # Stale beats broken: the script is what starts the live view.
        else:
            if resp.status_code != 200:
                return Response(content=resp.content, status_code=resp.status_code,
                                media_type=resp.headers.get("content-type"))
            body = resp.content
            cached = (time.monotonic(), body,
                      resp.headers.get("content-type", "text/javascript"),
                      f'"{hashlib.blake2s(body, digest_size=12).hexdigest()}"')
            if (len(body) <= SCRIPT_CACHE_BYTES
                    and (path in _script_cache or len(_script_cache) < SCRIPT_CACHE_ENTRIES)):
                _script_cache[path] = cached

    _, body, content_type, etag = cached
    headers = {"ETag": etag, "Cache-Control": "private, max-age=3600"}
    if _etag_matches(request, etag):
        return Response(status_code=304, headers=headers)
    return Response(content=body, media_type=content_type, headers=headers)

# ── go2rtc WebSocket proxy (WebRTC video streams) ─────────────────────────────

def _split_host(host_header: str) -> str:
    """'nas:8080' → 'nas', '[fe80::1]:8080' → 'fe80::1'."""
    host = host_header.strip()
    if host.startswith("["):
        return host[1:].split("]", 1)[0]
    if host.count(":") == 1:
        return host.split(":", 1)[0]
    return host


# The host the last viewer used, if it could not be turned into a candidate —
# surfaced by the preflight, because the log line alone left users with a
# player that quietly never used WebRTC.
_webrtc_unresolved: str | None = None


def _candidate_addresses(host: str) -> list[str] | None:
    """Addresses a browser could reach `host` on; None if it means nothing here."""
    try:
        socket.inet_pton(socket.AF_INET6 if ":" in host else socket.AF_INET, host)
        return [host]
    except OSError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        return list(dict.fromkeys(i[4][0] for i in infos))
    except OSError:
        # mDNS names do not resolve inside a container, but browsers resolve
        # .local candidates themselves.
        return [host] if host.endswith(".local") else None


def webrtc_candidates(host_header: str) -> list[str]:
    """ICE candidates pointing at go2rtc's published WebRTC port.

    go2rtc runs on a Docker bridge network and only knows its container IP and,
    via STUN, the public IP — neither of which a browser on the LAN can use. So
    WebRTC never connected: the player fell back to MSE, which macOS/Safari's
    hardware decoder rejects for Ring's H.264 after a second ("played briefly,
    then error"). The browser already told us how it reaches this machine, and
    the compose file publishes 8555 on that same machine.

    WEBRTC_CANDIDATE_HOST adds to that rather than replacing it: the same box
    is often reached under several addresses (LAN, VPN), and a candidate the
    browser cannot reach is simply ignored.
    """
    global _webrtc_unresolved
    addresses: list[str] = []
    for host in (h.strip() for h in WEBRTC_CANDIDATE_HOST.split(",")):
        if host:
            found = _candidate_addresses(host)
            if found is None:
                print(f"WebRTC: cannot resolve '{host}' from WEBRTC_CANDIDATE_HOST")
            addresses += found or []

    browser_host = _split_host(host_header)
    if browser_host:
        found = _candidate_addresses(browser_host)
        addresses += found or []
        if found is None and not addresses:
            if _webrtc_unresolved != browser_host:      # once, not per viewer
                print(f"WebRTC: cannot resolve '{browser_host}' — set WEBRTC_CANDIDATE_HOST")
            _webrtc_unresolved = browser_host
        else:
            _webrtc_unresolved = None

    candidates = []
    for n, address in enumerate(dict.fromkeys(addresses)):
        candidates.append(
            f"candidate:ro{n}u 1 udp 2130706431 {address} {WEBRTC_PORT} typ host")
        candidates.append(
            f"candidate:ro{n}t 1 tcp 1518280447 {address} {WEBRTC_PORT} typ host tcptype passive")
    return candidates


# How long a viewer may wait for a camera to wake up. Battery doorbells were
# measured at up to ~26 s from request to first frame.
STREAM_WAKE_TIMEOUT = float(os.getenv("STREAM_WAKE_TIMEOUT", "60"))
# How long a camera's stream is kept up after its last viewer leaves. Starting
# one costs ~16 s on a Pi (Ring ticket, worker, ffmpeg, Ring WebRTC); reopening
# a card, reloading the page or switching player within this window is then
# instant. 0 stops the stream as soon as nobody watches.
try:
    STREAM_LINGER_SECONDS = max(0.0, float(os.getenv("STREAM_LINGER_SECONDS", "") or 20))
except ValueError:
    print("Ignoring STREAM_LINGER_SECONDS: not a number")
    STREAM_LINGER_SECONDS = 20.0


class RtspHold:
    """A DESCRIBE-only RTSP session on ring-mqtt that wakes a camera and keeps
    its stream running while someone watches.

    go2rtc answers its own RTSP requests within a fixed 5 s (`Timeout` in
    go2rtc's pkg/rtsp/conn.go; `#timeout=` only covers dialing and data), but
    ring-mqtt answers DESCRIBE only once the camera delivers video. A battery
    doorbell that takes 20 s or more to wake was therefore never streamable:
    go2rtc gave up, ring-mqtt stopped the half-started stream for lack of
    viewers, and every retry started from scratch.

    ring-mqtt's RTSP server counts a client as a viewer from DESCRIBE until the
    connection closes. So this waits for the DESCRIBE answer without go2rtc's
    limit, then keeps the connection open — answering the server's 5 s idle
    deadline with OPTIONS — until the viewer leaves. If this process dies, the
    socket closes and the stream ends with it; nothing can be left running the
    way ring-mqtt's own 24 h "stream ON" keepalive could.
    """

    KEEPALIVE_INTERVAL = 2.0
    # Wait before the first retry; each further one waits this much longer.
    RETRY_BACKOFF      = 1.0
    RETRY_BACKOFF_MAX  = 5.0

    def __init__(self, device_id: str):
        self.device_id = device_id
        self._writer: asyncio.StreamWriter | None = None
        self._tasks: list[asyncio.Task] = []

    def _request(self, method: str, url: str, cseq: int, auth: str) -> bytes:
        extra = "Accept: application/sdp\r\n" if method == "DESCRIBE" else ""
        return (f"{method} {url} RTSP/1.0\r\nCSeq: {cseq}\r\n"
                f"User-Agent: {USER_AGENT}\r\n{extra}{auth}\r\n").encode()

    async def open(self) -> bool:
        """True once the camera's stream is up; False if it could not be woken."""
        parts = urlsplit(rtsp_url(self.device_id))
        host, port = parts.hostname or RTSP_HOST, parts.port or 554
        url = f"rtsp://{host}:{port}{parts.path}"
        auth = ""
        if parts.username or parts.password:
            pair = f"{unquote(parts.username or '')}:{unquote(parts.password or '')}"
            auth = f"Authorization: Basic {base64.b64encode(pair.encode()).decode()}\r\n"

        # ring-mqtt answers 404 within a few seconds when its stream source
        # fails to start — typically because a viewer came back while the
        # previous live stream was still being torn down. Taking that as final
        # left the player with nothing; a moment later the same request works.
        started = time.monotonic()
        deadline = started + STREAM_WAKE_TIMEOUT
        attempt, reported = 0, None
        while True:
            reader, problem, retry = await self._describe(host, port, url, auth, deadline)
            if reader is not None:
                break
            self.close()
            attempt += 1
            delay = min(attempt * self.RETRY_BACKOFF, self.RETRY_BACKOFF_MAX)
            if not retry or time.monotonic() + delay >= deadline:
                tries = f" after {attempt} attempts" if attempt > 1 else ""
                print(f"Stream wake-up for {self.device_id} failed{tries}: {problem}")
                return False
            if problem != reported:
                # Once per distinct reason, not once per attempt.
                print(f"Stream wake-up for {self.device_id}: {problem} — retrying")
                reported = problem
            await asyncio.sleep(delay)

        print(f"Camera {self.device_id} awake after {time.monotonic() - started:.1f}s"
              + (f" ({attempt + 1} attempts)" if attempt else ""))
        self._tasks = [asyncio.create_task(self._drain(reader)),
                       asyncio.create_task(self._keepalive(url, auth))]
        return True

    async def _describe(self, host: str, port: int, url: str, auth: str,
                        deadline: float):
        """One DESCRIBE on a fresh connection.

        Returns (reader, "", False) once the stream is up, otherwise
        (None, what went wrong, whether trying again could help).
        """
        try:
            reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(host, port),
                max(0.1, min(5, deadline - time.monotonic())))
        except Exception as e:
            # ring-mqtt itself is not there; waiting will not change that, and
            # failing fast lets go2rtc report the error to the player.
            return None, f"cannot connect: {e!r}", False
        try:
            self._writer.write(self._request("DESCRIBE", url, 1, auth))
            await self._writer.drain()
            status = await asyncio.wait_for(
                reader.readline(), max(0.1, deadline - time.monotonic()))
        except asyncio.TimeoutError:
            return None, f"no answer within {STREAM_WAKE_TIMEOUT:.0f}s", False
        except Exception as e:
            return None, f"connection lost: {e!r}", True

        if status.startswith(b"RTSP/1.0 200"):
            return reader, "", False
        if not status:
            return None, "connection closed without an answer", True
        text = status.decode(errors="replace").strip()
        # Wrong credentials do not fix themselves within a minute.
        return None, text, not status.startswith((b"RTSP/1.0 401", b"RTSP/1.0 403"))

    async def _drain(self, reader: asyncio.StreamReader) -> None:
        # The SDP body and OPTIONS replies are of no interest; reading them
        # just keeps the server from blocking on a full socket.
        try:
            while await reader.read(65536):
                pass
        except Exception:
            pass

    async def _keepalive(self, url: str, auth: str) -> None:
        cseq = 2
        try:
            while self._writer is not None:
                await asyncio.sleep(self.KEEPALIVE_INTERVAL)
                self._writer.write(self._request("OPTIONS", url, cseq, auth))
                await self._writer.drain()
                cseq += 1
        except Exception:
            pass

    @property
    def is_open(self) -> bool:
        """Still holding the stream: ring-mqtt has not closed the connection."""
        return (self._writer is not None and bool(self._tasks)
                and not any(t.done() for t in self._tasks))

    def close(self) -> None:
        for task in self._tasks:
            task.cancel()
        self._tasks = []
        if self._writer is not None:
            try:
                self._writer.close()
            except Exception:
                pass
            self._writer = None


class SharedHold:
    """One RtspHold per camera, shared by everyone watching it.

    Each viewer used to wake the camera with its own DESCRIBE and drop it the
    moment it left. A second viewer therefore started a second wake-up, and a
    viewer who came back a few seconds later — card reopened, page reloaded,
    player switched — paid the full start-up again, because ring-mqtt had
    already torn the stream down. Now viewers join the one wake-up in flight,
    and the last to leave starts a STREAM_LINGER_SECONDS grace period instead
    of ending the stream. That includes leaving *during* the wake-up: the
    stream is usually wanted again moments later, and abandoning it there is
    exactly what made the next attempt start from scratch.

    Lives entirely on the event loop, so needs no locking.
    """

    def __init__(self, device_id: str):
        self.device_id = device_id
        self.viewers = 0
        self.loop = asyncio.get_running_loop()
        self._hold: RtspHold | None = None
        self._wake: asyncio.Task | None = None
        self._expiry: asyncio.TimerHandle | None = None

    def _alive(self) -> bool:
        """Waking, or awake and still connected."""
        wake = self._wake
        if wake is None:
            return False
        if not wake.done():
            return True
        return (not wake.cancelled() and wake.exception() is None
                and wake.result() is True and self._hold is not None
                and self._hold.is_open)

    def join(self) -> None:
        self.viewers += 1
        if self._expiry is not None:
            self._expiry.cancel()
            self._expiry = None
        if not self._alive():
            # First viewer, or the last wake-up failed, or ring-mqtt dropped
            # the stream since: start over.
            if self._hold is not None:
                self._hold.close()
            self._hold = RtspHold(self.device_id)
            self._wake = asyncio.create_task(self._hold.open())

    async def ready(self) -> bool:
        """Wait for the shared wake-up. Cancelling this waits no longer but
        leaves the wake-up running for the others."""
        wake = self._wake
        if wake is None:
            return False
        await asyncio.wait({wake})
        return not wake.cancelled() and wake.exception() is None and wake.result() is True

    def leave(self) -> None:
        self.viewers -= 1
        if self.viewers > 0:
            return
        if STREAM_LINGER_SECONDS <= 0 or not self._alive():
            self.close()
            return
        self._expiry = self.loop.call_later(STREAM_LINGER_SECONDS, self._expire)

    def _expire(self) -> None:
        self._expiry = None
        if self.viewers <= 0:
            self.close()

    def close(self) -> None:
        if self._expiry is not None:
            self._expiry.cancel()
            self._expiry = None
        if self._wake is not None and not self._wake.done():
            self._wake.cancel()
        if self._hold is not None:
            self._hold.close()
        self._hold = self._wake = None
        if _holds.get(self.device_id) is self:
            del _holds[self.device_id]


_holds: dict[str, SharedHold] = {}   # device_id → its shared hold


def join_hold(device_id: str) -> SharedHold:
    shared = _holds.get(device_id)
    if shared is None or shared.loop is not asyncio.get_running_loop():
        # (A hold from another loop only ever exists in tests.)
        shared = _holds[device_id] = SharedHold(device_id)
    shared.join()
    return shared


def close_all_holds() -> None:
    """End every camera stream we keep up, lingering or not."""
    for shared in list(_holds.values()):
        shared.close()


@app.websocket("/ws/video")
async def video_proxy(websocket: WebSocket, src: str):
    if not request_is_authorized(websocket.cookies):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    host_header = (websocket.headers.get("x-forwarded-host", "").split(",")[0]
                   or websocket.headers.get("host", ""))
    # Encoded: a raw "&" or "#" in src would inject extra upstream parameters.
    upstream_url = f"{GO2RTC_WS}/api/ws?src={quote(src, safe='')}"

    # The browser's messages are queued, not forwarded directly: its offer
    # arrives at once, but go2rtc may only be asked once the camera is awake.
    # Reading continuously also notices a viewer who leaves while waiting.
    inbox: asyncio.Queue = asyncio.Queue()

    async def read_client():
        try:
            while True:
                message = await websocket.receive()
                if message["type"] == "websocket.disconnect":
                    break
                await inbox.put(message)
        except Exception:
            pass
        finally:
            inbox.put_nowait(None)

    reader_task = asyncio.create_task(read_client())
    device_id = go2rtc_streams().get(src)
    shared = join_hold(device_id) if device_id else None
    try:
        if shared is not None:
            waking = asyncio.create_task(shared.ready())
            await asyncio.wait({waking, reader_task}, return_when=asyncio.FIRST_COMPLETED)
            if not waking.done():
                # The viewer left before the camera woke. Stop waiting; the
                # wake-up itself carries on through the linger period (see
                # SharedHold) in case they are back in a moment.
                waking.cancel()
                await asyncio.gather(waking, return_exceptions=True)
                return
            # Not awake within the limit: still try go2rtc, which reports the
            # error to the player instead of leaving it waiting silently.

        async with ws_lib.connect(upstream_url) as upstream:
            async def to_upstream():
                # go2rtc's signaling is JSON *text* frames. Forward whatever
                # frame type actually arrives — iter_bytes() used to raise on
                # text and silently drop the browser's WebRTC offer.
                try:
                    while (message := await inbox.get()) is not None:
                        if message.get("text") is not None:
                            await upstream.send(message["text"])
                        elif message.get("bytes") is not None:
                            await upstream.send(message["bytes"])
                except Exception:
                    pass

            async def to_client():
                try:
                    async for message in upstream:
                        if isinstance(message, bytes):
                            await websocket.send_bytes(message)
                            continue
                        await websocket.send_text(message)
                        # Candidates are only accepted once the answer is set,
                        # so they follow it directly.
                        if '"webrtc/answer"' in message:
                            for candidate in await asyncio.to_thread(
                                    webrtc_candidates, host_header):
                                await websocket.send_text(json.dumps(
                                    {"type": "webrtc/candidate", "value": candidate}))
                except Exception:
                    pass

            # Whichever side ends first ends the session. gather() waited for
            # both: once WebRTC is up go2rtc sends nothing more over this
            # socket, so after the browser left, to_client() blocked forever,
            # the go2rtc consumer stayed open and so did the Ring livestream —
            # draining the doorbell's battery with nobody watching.
            tasks = [asyncio.create_task(to_upstream()),
                     asyncio.create_task(to_client())]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    except Exception as e:
        print(f"Video proxy error ({src}): {e}")
    finally:
        reader_task.cancel()
        if shared is not None:
            shared.leave()
        try:
            await websocket.close()
        except Exception:
            pass

# ── Events WebSocket ──────────────────────────────────────────────────────────

@app.websocket("/ws/events")
async def events_ws(websocket: WebSocket):
    if not request_is_authorized(websocket.cookies):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    ws_clients.add(websocket)
    await websocket.send_json({"type": "history", "data": events})
    # A copy: the MQTT thread may add a camera while this is being encoded.
    await websocket.send_json({"type": "stream_statuses", "data": dict(_stream_statuses)})
    await websocket.send_json({"type": "device_states", "data": device_states})
    try:
        while True:
            await websocket.receive_text()  # keep-alive
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        ws_clients.discard(websocket)

# ── Static files ──────────────────────────────────────────────────────────────

# Built by the Docker image at /app/static. Absent when running the backend
# directly for development, where vite serves the frontend on :5173 and proxies
# the API here — mounting unconditionally would crash startup.
STATIC_DIR = Path(os.getenv("STATIC_DIR", "static"))


class FrontendFiles(StaticFiles):
    """Static files with cache headers that survive an update.

    Without Cache-Control, browsers cached index.html heuristically, so after
    an update they kept loading the previous UI — or a blank page once the old
    hashed bundle it referenced was gone. index.html is now revalidated on
    every load (cheap, thanks to the ETag); the hashed bundles under assets/
    never change and may be cached for good.
    """

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        if path.startswith("assets/"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "no-cache"
        return response


if STATIC_DIR.is_dir():
    app.mount("/", FrontendFiles(directory=str(STATIC_DIR), html=True), name="static")
else:
    print(f"No static directory at '{STATIC_DIR}' — serving API only")
