"""
Live view and two-way talk through go2rtc's native Ring source.

This is the dashboard's only live-view path. The webapp registers a go2rtc
stream `<stream>_ring: ring:?camera_id=…&device_id=…&refresh_token=…` while
someone watches, and the browser opens one WebRTC connection to it carrying
the doorbell's video and audio. The first Talk press adds the browser's
microphone to that same connection by WebRTC renegotiation (go2rtc ≥ 1.10.0,
internal/webrtc/webrtc.go renegotiate()), so video, the doorbell's audio and
the microphone share ONE Ring session. ring-mqtt is not involved in the live
view; it still delivers events, snapshots and device status, and its stream
is what the recorder and the event thumbnails use.

Why the webapp owns the Ring token (see docs/development/two-way-talk.md):
go2rtc v1.10.0 refreshes the Ring token it is given and keeps the rotated one
in memory only (pkg/ring/client.go:56 passes no onTokenRefresh callback). Its
Ring clients are cached by the token string they were created from, and only
while their access token is valid. So this module:

  * signs in to Ring separately for go2rtc (its own hardware id, so ring-mqtt's
    token chain is never touched),
  * never writes the token into go2rtc.yaml (go2rtc mounts /config read-only
    anyway) but registers the Ring streams in memory with PATCH /api/streams
    while they are used, and removes them after the last viewer has gone,
  * makes go2rtc refresh the stored token through its own `/api/ring` endpoint
    (one refresh, under one lock) and stores what it rotated to. The token it
    gave go2rtc is then a *key* to go2rtc's freshly cached client: every Ring
    stream is registered with that key, so however many cameras and viewers
    dial at once, none of them refreshes again (pkg/ring/api.go:178-183). A key
    is used for RING_KEY_FRESH_SECONDS (well within Ring's access-token
    lifetime), then rolled over the same way, and running streams re-patched.

Nothing here logs or returns a token; `redact()` is applied to every message
that originates from go2rtc or Ring before it is printed or sent anywhere.

The module, its routes (/api/talk/…) and talk-auth.json keep the name "talk"
from when this sign-in was only used for talking.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import httpx
import websockets as ws_lib
from fastapi import HTTPException, Response, WebSocket, WebSocketDisconnect

from openring import (
    config,
    event_store,
    go2rtc,
    httpclient,
    routing,
    security,
    settings_store,
    storage,
    webrtc,
)
from openring.live_debug import LiveDebug

if TYPE_CHECKING:
    from websockets.asyncio.client import ClientConnection


log = logging.getLogger(__name__)

router = routing.router()

# go2rtc stream for a camera's Ring session: `<camera stream><RING_SUFFIX>`.
RING_SUFFIX = "_ring"
# Older webapps named it `_talk`; such a stream may still be in a running go2rtc.
_RUNTIME_SUFFIXES = (RING_SUFFIX, "_talk")
# How long a key (a token go2rtc has a fresh client for) is used before it is
# rolled over. go2rtc reuses its cached client until Ring's access token is
# 60 s from expiry; Ring's access tokens last an hour.
RING_KEY_FRESH_SECONDS = float(os.getenv("RING_KEY_FRESH_SECONDS", "1800"))
# While streams are registered, how often the key's age is checked.
RING_KEY_CHECK_SECONDS = 60.0
# go2rtc's own RTSP server (default port 8554, internal to the Docker network).
# A DESCRIBE-only session on it keeps a Ring stream's producer running through
# the linger period after the last viewer.
GO2RTC_RTSP_URL = os.getenv("GO2RTC_RTSP_URL", "")
# Sent to the browser with errors that a sign-in fixes, so the camera card can
# offer one instead of a "Try again" that would fail the same way.
SETUP_NEEDED = "setup"
# Sent with an error that a new attempt fixes by itself (go2rtc no longer had
# the Ring client for the key; the next registration rolls over).
RETRY = "retry"
# What the browser can be told when the camera is not ready, by live_state().
_NOT_READY = {
    "unsupported": "This stream is not a Ring camera.",
    "setup": "The live view is not set up yet: go2rtc needs its own Ring sign-in.",
    "reauth": "Ring no longer accepts go2rtc's sign-in. Sign in again.",
    "missing": "go2rtc's Ring sign-in does not include this camera. Sign in again.",
}
# Ways a websocket to the browser or to go2rtc ends: the other side went away.
_CLOSED = (WebSocketDisconnect, RuntimeError, OSError, ws_lib.ConnectionClosed)
# Ways a request to go2rtc's HTTP API fails: unreachable, or a broken response.
_GO2RTC_ERRORS = (httpx.HTTPError, OSError)


# ── Token format and redaction ────────────────────────────────────────────────


def encode_token(refresh_token: str, hardware_id: str) -> str:
    """go2rtc's refresh-token format: base64 of {"rt": …, "hid": …}.

    go2rtc decodes this in pkg/ring/api.go parseAuthConfig(). A raw Ring token
    is also accepted there, but then go2rtc uses an *empty* hardware id for its
    Ring session, so the encoded form with our own id is always used.
    """
    raw = json.dumps({"rt": refresh_token, "hid": hardware_id}, separators=(",", ":"))
    return base64.b64encode(raw.encode()).decode()


def decode_token(token: str) -> tuple[str, str]:
    data = json.loads(base64.b64decode(token))
    return data["rt"], data.get("hid", "")


_TOKEN_PARAM = re.compile(r"\b(refresh_token|access_token|rt|token)(=|\"\s*:\s*\")[^&\s\"']+")


def redact(text: object, *secrets: str | None) -> str:
    """Mask tokens in text that came from go2rtc or Ring."""
    text = str(text)
    known = [s for s in secrets if s] + _known_secrets()
    for secret in sorted(set(known), key=len, reverse=True):
        text = text.replace(secret, "***")
        text = text.replace(quote(secret, safe=""), "***")
    return _TOKEN_PARAM.sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)


def _known_secrets() -> list[str]:
    found = []
    for token in (load_state().get("token"), _key["token"]):
        if not token:
            continue
        found.append(token)
        with contextlib.suppress(ValueError, KeyError, TypeError):  # not a token we encoded
            found.append(decode_token(token)[0])
    return found


# ── State: talk-auth.json ─────────────────────────────────────────────────────


def auth_file() -> Path:
    env = os.getenv("TALK_AUTH_FILE")
    return Path(env) if env else config.SETTINGS_FILE.parent / "talk-auth.json"


def load_state() -> dict:
    try:
        data = json.loads(auth_file().read_text())
        return data if isinstance(data, dict) else {}
    except OSError, ValueError:
        return {}


def save_state(state: dict) -> None:
    # 0600: the file holds a credential for the Ring account.
    storage.atomic_write(auth_file(), json.dumps(state, indent=2), mode=0o600)


def hardware_id() -> str:
    """The hardware id go2rtc's Ring session uses; stable across re-sign-ins,
    so Ring lists one "authorized client device" for talk, not one per attempt.
    Deliberately not ring_doorbell's default, which ring-mqtt's sign-in used."""
    return load_state().get("hardware_id") or str(uuid.uuid4())


def live_state(device_id: str | None) -> str:
    """What this camera's live view needs, for the dashboard's camera card:
    "ready"; "setup" (go2rtc has no Ring sign-in yet); "reauth" (Ring no
    longer accepts it); "missing" (go2rtc's sign-in does not see this camera);
    "unsupported" (a go2rtc stream that is not a Ring camera)."""
    if not device_id:
        return "unsupported"
    state = load_state()
    if not state.get("token"):
        return "setup"
    if state.get("status") != "ok":
        return "reauth"
    return "ready" if device_id in (state.get("cameras") or {}) else "missing"


def is_ring_stream(name: str, configured: set[str] | dict | None = None) -> bool:
    """A Ring stream this module registered in go2rtc — not a camera. Only
    streams go2rtc knows at runtime count: a camera in go2rtc.yaml whose name
    happens to end in `_ring` stays a camera."""
    return name.endswith(_RUNTIME_SUFFIXES) and name not in (configured or ())


def talk_source(device_id: str, camera_id: int, token: str) -> str:
    # urlencode() percent-encodes the token; go2rtc's Dial unescapes it again
    # (pkg/ring/client.go:51). camera_id is the one go2rtc really uses: it is
    # Ring's numeric doorbot id. device_id is only checked for presence.
    return "ring:?" + urlencode(
        {"camera_id": str(camera_id), "device_id": device_id, "refresh_token": token}
    )


def _dashboard_devices() -> set[str]:
    return set(go2rtc.go2rtc_streams().values()) | set(event_store.device_states)


def public_status() -> dict:
    """Status of the live view's Ring sign-in for the settings sheet — never
    the token. `cameras` are the ones on this dashboard; `unmatched` are Ring
    cameras go2rtc sees that the dashboard does not show."""
    state = load_state()
    names = settings_store.load_settings().get("camera_names") or {}
    cameras = state.get("cameras") or {}
    known = _dashboard_devices()
    return {
        "enabled": bool(state.get("token")),
        "status": state.get("status") or ("ok" if state.get("token") else "off"),
        "cameras": [
            {"device_id": d, "name": names.get(d) or c.get("name") or d}
            for d, c in sorted(cameras.items())
            if d in known
        ],
        "unmatched": [c.get("name") or d for d, c in sorted(cameras.items()) if d not in known],
        "error": state.get("error"),
        "enabled_at": state.get("enabled_at"),
        "token_updated_at": state.get("token_updated_at"),
        "secure_hint": "Talking needs the dashboard to be opened over HTTPS.",
    }


# ── go2rtc API ────────────────────────────────────────────────────────────────


class TalkError(Exception):
    def __init__(self, message: str, auth_failed: bool = False) -> None:
        super().__init__(message)
        self.auth_failed = auth_failed


async def _go2rtc(method: str, path: str, params: dict) -> tuple[int, str]:
    """One request to go2rtc's API. A seam for the tests."""
    resp = await httpclient.http_client().request(
        method, f"{config.GO2RTC_URL}{path}", params=params, timeout=60
    )
    return resp.status_code, resp.text


_AUTH_FAILURE = re.compile(r"invalid_grant|status 40[13]|2FA required|refresh token", re.IGNORECASE)


async def discover(token: str) -> tuple[str, list[dict]]:
    """Ask go2rtc's Ring integration which cameras `token` sees.

    GET /api/ring?refresh_token=… (go2rtc internal/ring/ring.go apiRing) builds
    a client for the token — from go2rtc's cache when it has used that token
    within the access token's lifetime, otherwise a new one that refreshes the
    token with Ring — and answers with one source URL per camera. Those URLs
    carry the client's *current* refresh token, which is how a token rotated
    inside go2rtc is read back. Returns (current token, cameras).
    """
    try:
        status, text = await _go2rtc("GET", "/api/ring", {"refresh_token": token})
    except _GO2RTC_ERRORS as e:
        # from None: the request URL carries the token.
        raise TalkError(f"go2rtc is not reachable: {e.__class__.__name__}") from None
    if status == 404 and "no sources" in text:
        raise TalkError("Ring reports no cameras for this account.")
    if status >= 300:
        message = redact(text.strip(), token)[:300] or f"HTTP {status}"
        raise TalkError(
            f"go2rtc could not use the Ring sign-in: {message}",
            auth_failed=bool(_AUTH_FAILURE.search(text)),
        )
    try:
        sources = json.loads(text).get("sources") or []
    except ValueError, AttributeError:
        raise TalkError(
            "go2rtc answered /api/ring with something unexpected. Is this go2rtc older than 1.9.13?"
        ) from None

    current, cameras = token, []
    for source in sources:
        url = source.get("url") or ""
        if not url.startswith("ring:") or "snapshot" in parse_qs(
            urlsplit(url).query, keep_blank_values=True
        ):
            continue
        query = parse_qs(urlsplit(url).query)
        rotated = (query.get("refresh_token") or [""])[0]
        if rotated:
            current = rotated
        try:
            camera_id = int((query.get("camera_id") or [""])[0])
        except ValueError:
            continue
        cameras.append(
            {
                "camera_id": camera_id,
                "device_id": (query.get("device_id") or [""])[0],
                "name": source.get("name") or "",
            }
        )
    return current, cameras


async def _register(name: str, src: str) -> bool:
    # PATCH, not PUT: PUT also tries to write the stream (and its token) into
    # go2rtc.yaml (internal/streams/api.go PatchConfig). PATCH stays in memory.
    # On a stream that exists it only swaps the source URL
    # (internal/streams/streams.go Patch → SetSource); a running Ring session
    # carries on.
    status, _ = await _go2rtc("PATCH", "/api/streams", {"name": name, "src": src})
    return status < 300


async def _unregister(name: str) -> None:
    # Removes it from go2rtc's map; go2rtc's attempt to also drop it from
    # its read-only config fails harmlessly with 400.
    with contextlib.suppress(*_GO2RTC_ERRORS):
        await _go2rtc("DELETE", "/api/streams", {"src": name})


def _cameras(found: list[dict]) -> dict:
    """Every Ring camera go2rtc's sign-in sees, by Ring's `device_id`.

    ring-mqtt names cameras by the same `device_id` (the MAC-like id in its
    MQTT topics), so the dashboard looks its cameras up here. All of them are
    kept, not only those the dashboard knows right now: during setup this
    sign-in happens before ring-mqtt has announced a single camera.
    """
    return {
        cam["device_id"]: {"camera_id": cam["camera_id"], "name": cam["name"]}
        for cam in found
        if cam["device_id"]
    }


async def enable(refresh_token: str, hw_id: str) -> dict:
    """Finish the sign-in for go2rtc: hand the fresh token to go2rtc once, so
    it is proven to work there, and store what go2rtc rotated it to."""
    token = encode_token(refresh_token, hw_id)
    try:
        current, found = await discover(token)
    except TalkError as e:
        log.warning("Live view: Ring sign-in for go2rtc failed: %s", e)
        raise HTTPException(502, str(e)) from e
    now = time.time()
    state = load_state()
    state.update(
        {
            "version": 1,
            "hardware_id": hw_id,
            "token": current,
            "status": "ok",
            "error": None,
            "cameras": _cameras(found),
            "enabled_at": now,
            "token_updated_at": now,
        }
    )
    state.pop("unmatched", None)  # older files; now computed when asked for
    save_state(state)
    # go2rtc now has a fresh client cached under the token it was just given:
    # the first live views can use it without another refresh.
    _set_key(token)
    status = public_status()
    log.info("Live view: go2rtc signed in to Ring, %s camera(s)", len(found))
    return {"success": True, "cameras": len(status["cameras"]), "unmatched": status["unmatched"]}


def _mark(status: str, error: str | None) -> None:
    state = load_state()
    if not state:
        return
    state["status"], state["error"] = status, error
    save_state(state)


# ── The key: a token go2rtc has a fresh Ring client for ───────────────────────

# In memory only. After a webapp restart the first viewer rolls over once; a
# go2rtc restart is noticed when a dial fails to authenticate (invalidate_key).
_key: dict = {"token": None, "until": 0.0}


def _set_key(token: str | None) -> None:
    _key["token"] = token
    _key["until"] = time.monotonic() + RING_KEY_FRESH_SECONDS if token else 0.0


def key_is_fresh() -> bool:
    return bool(_key["token"]) and time.monotonic() < _key["until"]


def invalidate_key() -> None:
    """go2rtc no longer has a working client for the key (it restarted, or
    Ring refused it): the next stream registration rolls over first."""
    _key["until"] = 0.0


async def fresh_key() -> str:
    """A token to put in a Ring stream's URL such that go2rtc dials with its
    cached, freshly authenticated client and never refreshes by itself.

    Rolling over is one GET /api/ring with the stored token: go2rtc refreshes
    it once and caches that client under it. What it rotated to is stored for
    the next roll-over. The lock makes concurrent viewers and cameras wait for
    that one refresh instead of each starting their own (two refreshes of one
    single-use refresh token would break the chain).
    """
    s = sessions()
    async with s.token_lock:
        if key_is_fresh():
            return _key["token"]
        state = load_state()
        stored = state.get("token")
        if not stored or state.get("status") != "ok":
            raise TalkError("The live view is not set up: go2rtc has no Ring sign-in yet.")
        try:
            current, found = await discover(stored)
        except TalkError as e:
            log.warning("Live view: could not refresh the Ring sign-in through go2rtc: %s", e)
            if e.auth_failed:
                _mark("reauth", "Ring no longer accepts go2rtc's sign-in. Sign in again.")
            raise
        state = load_state()
        if current != stored:
            state["token"] = current
            state["token_updated_at"] = time.time()
        # The camera list may have changed since the sign-in.
        if found:
            state["cameras"] = _cameras(found)
            state.pop("unmatched", None)
        state["status"], state["error"] = "ok", None
        save_state(state)
        _set_key(stored)
        log.info("Live view: Ring sign-in refreshed through go2rtc; stored the rotated token")
        return stored


# ── Ring streams: registration, sharing, linger ───────────────────────────────


def _go2rtc_rtsp_base() -> str:
    if GO2RTC_RTSP_URL:
        return GO2RTC_RTSP_URL.rstrip("/")
    host = urlsplit(config.GO2RTC_URL).hostname or "go2rtc"
    return f"rtsp://{host}:8554"


class RtspKeepAlive:
    """A DESCRIBE-only RTSP session on go2rtc's own RTSP server for stream
    `name`. go2rtc's RTSP server adds a consumer on DESCRIBE
    (internal/rtsp/rtsp.go tcpHandler) and drops its packets until PLAY
    (pkg/rtsp/consumer.go packetWriter), so this keeps the Ring session running
    at no cost while nobody watches. OPTIONS every few seconds answers the
    server's 5 s idle deadline. Opened only once the Ring session is up, so
    go2rtc answers at once; never retried, since each retry would be another
    Ring dial."""

    KEEPALIVE_INTERVAL = 2.0

    def __init__(self, name: str) -> None:
        self.name = name
        self.url = f"{_go2rtc_rtsp_base()}/{quote(name, safe='')}"
        self._writer: asyncio.StreamWriter | None = None
        self._tasks: list[asyncio.Task] = []

    def _request(self, method: str, cseq: int) -> bytes:
        extra = "Accept: application/sdp\r\n" if method == "DESCRIBE" else ""
        return (
            f"{method} {self.url} RTSP/1.0\r\nCSeq: {cseq}\r\n"
            f"User-Agent: {config.USER_AGENT}\r\n{extra}\r\n"
        ).encode()

    async def open(self) -> bool:
        reader, problem = await self._describe()
        if reader is None:
            self.close()
            log.info(
                "Ring stream %s: no keep-alive through go2rtc's RTSP server (%s); "
                "it ends with its last viewer",
                self.name,
                problem,
            )
            return False
        self._tasks = [
            asyncio.create_task(self._drain(reader)),
            asyncio.create_task(self._keepalive()),
        ]
        log.info("Ring live view opened the RTSP keep-alive for %s", self.name)
        return True

    async def _describe(self) -> tuple[asyncio.StreamReader | None, str]:
        """Connects and sends the DESCRIBE. Returns the reader, or None and why not."""
        parts = urlsplit(self.url)
        try:
            reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(parts.hostname or "go2rtc", parts.port or 8554), 5
            )
            self._writer.write(self._request("DESCRIBE", 1))
            await self._writer.drain()
            status = await asyncio.wait_for(reader.readline(), 10)
        except (OSError, TimeoutError, ValueError) as e:
            return None, e.__class__.__name__
        if not status.startswith(b"RTSP/1.0 200"):
            return None, status.decode(errors="replace").strip() or "closed without an answer"
        return reader, ""

    async def _drain(self, reader: asyncio.StreamReader) -> None:
        # The SDP body and OPTIONS replies are of no interest; reading them
        # keeps the server from blocking on a full socket.
        with contextlib.suppress(OSError):
            while await reader.read(65536):
                pass

    async def _keepalive(self) -> None:
        cseq = 2
        with contextlib.suppress(OSError):
            while self._writer is not None:
                await asyncio.sleep(self.KEEPALIVE_INTERVAL)
                self._writer.write(self._request("OPTIONS", cseq))
                await self._writer.drain()
                cseq += 1

    @property
    def is_open(self) -> bool:
        return (
            self._writer is not None
            and bool(self._tasks)
            and not any(t.done() for t in self._tasks)
        )

    def close(self) -> None:
        if self.is_open:
            log.info("Ring live view released the RTSP keep-alive for %s", self.name)
        for task in self._tasks:
            task.cancel()
        self._tasks = []
        if self._writer is not None:
            with contextlib.suppress(OSError, RuntimeError):
                self._writer.close()
            self._writer = None


def _make_hold(name: str) -> RtspKeepAlive:
    """A seam for the tests."""
    return RtspKeepAlive(name)


class RingStream:
    """One camera's `<stream>_ring` in go2rtc, shared by every live view of
    that camera. go2rtc gives a stream one producer for all
    its consumers (internal/streams/add_consumer.go), so two tabs on the same
    camera share one Ring session."""

    def __init__(self, name: str, device_id: str, camera_id: int) -> None:
        self.name = name
        self.device_id = device_id
        self.camera_id = camera_id
        self.viewers = 0
        self.key: str | None = None  # the key it is registered with
        self.confirmed = False  # set once a viewer reports video media flowing
        self.hold = None
        self.hold_task: asyncio.Task | None = None
        self.expiry: asyncio.TimerHandle | None = None


class _Sessions:
    """The Ring streams on this event loop."""

    def __init__(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.streams: dict[str, RingStream] = {}
        # Removals in flight: registering the same name waits for them, so a
        # DELETE can never land after a new viewer's PATCH.
        self.removing: dict[str, asyncio.Task] = {}
        self.token_lock = asyncio.Lock()
        self.rollover_task: asyncio.Task | None = None

    def join(self, src: str, device_id: str, camera_id: int, *, reset: bool = False) -> RingStream:
        name = f"{src}{RING_SUFFIX}"
        entry = self.streams.get(name)
        if entry is not None and reset and (entry.viewers == 0 or not entry.confirmed):
            # Drop a lingering or unconfirmed producer so a retry dials a fresh
            # Ring session instead of reusing a silent one; never disturb an
            # active viewer whose stream is already confirmed playing.
            if entry.expiry is not None:
                entry.expiry.cancel()
                entry.expiry = None
            log.info("Ring live view on %s: resetting %s stream", src, name)
            self._remove(entry)
            entry = None
        if entry is None:
            entry = self.streams[name] = RingStream(name, device_id, camera_id)
        entry.viewers += 1
        if entry.expiry is not None:
            entry.expiry.cancel()
            entry.expiry = None
        return entry

    async def ensure_registered(self, entry: RingStream) -> None:
        """Registers (or re-points) the stream at a fresh key."""
        pending = self.removing.get(entry.name)
        if pending is not None:
            await asyncio.wait({pending})
        key = await fresh_key()
        if entry.key == key:
            return
        try:
            ok = await _register(entry.name, talk_source(entry.device_id, entry.camera_id, key))
        except _GO2RTC_ERRORS as e:
            # from None: the request URL carries the token.
            raise TalkError(f"go2rtc is not reachable: {e.__class__.__name__}") from None
        if not ok:
            raise TalkError("go2rtc refused the Ring stream. Is go2rtc 1.10.0 or newer running?")
        entry.key = key
        if self.rollover_task is None or self.rollover_task.done():
            self.rollover_task = asyncio.create_task(self._rollover_loop())

    def keep_alive(self, entry: RingStream) -> None:
        """The Ring session is up: hold it through the linger period too."""
        # An answer can arrive after a retry replaced this entry. A hold
        # opened now would target the new stream and outlive its cleanup.
        if self.streams.get(entry.name) is not entry:
            return
        if entry.hold_task is not None and not entry.hold_task.done():
            return
        if entry.hold is not None and entry.hold.is_open:
            return
        if entry.hold is not None:
            entry.hold.close()
        entry.hold = _make_hold(entry.name)
        entry.hold_task = asyncio.create_task(entry.hold.open())

    def leave(self, entry: RingStream) -> None:
        entry.viewers -= 1
        if entry.viewers > 0 or self.streams.get(entry.name) is not entry:
            return
        # A grace period: the hold keeps the Ring session up, so reopening the
        # view, reloading the page or a second tab within it starts at once. A stream whose session
        # never came up is kept registered just as long; that costs nothing.
        linger = config.STREAM_LINGER_SECONDS
        if linger <= 0:
            self._expire(entry)
        else:
            entry.expiry = self.loop.call_later(linger, self._expire, entry)

    def _expire(self, entry: RingStream) -> None:
        entry.expiry = None
        if entry.viewers > 0 or self.streams.get(entry.name) is not entry:
            return
        self._remove(entry)

    def _remove(self, entry: RingStream) -> None:
        del self.streams[entry.name]
        if entry.hold_task is not None and not entry.hold_task.done():
            entry.hold_task.cancel()
        if entry.hold is not None:
            entry.hold.close()
        entry.hold = entry.hold_task = None
        task = asyncio.ensure_future(_unregister(entry.name))
        self.removing[entry.name] = task

        def done(t: asyncio.Task, name: str = entry.name) -> None:
            if self.removing.get(name) is t:
                del self.removing[name]

        task.add_done_callback(done)
        if not self.streams and self.rollover_task is not None:
            self.rollover_task.cancel()
            self.rollover_task = None

    async def _rollover_loop(self) -> None:
        """While streams are registered, roll the key over before go2rtc's
        cached client expires, and point the streams at the new one. A Ring
        session that drops is re-dialled by go2rtc itself from the stream's URL
        (internal/streams/producer.go reconnect): that URL must always hold a
        key go2rtc has a fresh client for."""
        while self.streams:
            await asyncio.sleep(RING_KEY_CHECK_SECONDS)
            if key_is_fresh() or not self.streams:
                continue
            try:
                for entry in list(self.streams.values()):
                    await self.ensure_registered(entry)
            except TalkError as e:
                log.warning("Live view: could not roll the Ring sign-in over: %s", e)
            except Exception as e:  # noqa: BLE001 - keep rolling over; redact() the text
                log.warning("Live view: key roll-over failed: %s", redact(e))

    async def close_all(self) -> None:
        for entry in list(self.streams.values()):
            if entry.expiry is not None:
                entry.expiry.cancel()
            self._remove(entry)
        if self.removing:
            await asyncio.wait(set(self.removing.values()), timeout=5)


@dataclass
class _State:
    # The Ring streams on this event loop. Replaced when the loop changes
    # (each test runs on a loop of its own).
    sessions: _Sessions | None = None


_state = _State()


def sessions() -> _Sessions:
    current = _state.sessions
    if current is None or current.loop is not asyncio.get_running_loop():
        current = _state.sessions = _Sessions()
    return current


async def shutdown() -> None:
    """Webapp stopping: end lingering Ring sessions and drop the streams."""
    current = _state.sessions
    if current is not None and current.loop is asyncio.get_running_loop():
        await current.close_all()


# ── Routes ────────────────────────────────────────────────────────────────────


@router.get("/api/talk/status")
async def talk_status() -> dict[str, object]:
    return public_status()


@router.get("/api/webrtc/ice-servers")
async def webrtc_ice_servers(response: Response) -> dict[str, object]:
    """STUN and any configured TURN relays for the browser's RTCPeerConnection."""
    response.headers["Cache-Control"] = "no-store"
    body = webrtc.IceServersResponse(ice_servers=await webrtc.ice_servers())
    return body.model_dump(by_alias=True, exclude_none=True)


@router.delete("/api/talk")
async def talk_disable() -> dict[str, bool]:
    """Forget go2rtc's Ring sign-in; the live view then needs a new one. Ring
    still lists the device until it is removed in the Ring app (Control
    Center → Authorized Client Devices)."""
    await sessions().close_all()
    _set_key(None)
    with contextlib.suppress(FileNotFoundError):
        auth_file().unlink()
    log.info("Live view: go2rtc's Ring sign-in removed")
    return {"success": True}


def _error_value(text: str) -> str:
    try:
        return str(json.loads(text).get("value") or text)
    except ValueError, AttributeError:
        return text


async def _send_error(websocket: WebSocket, text: str, code: str | None = None) -> None:
    message = {"type": "error", "value": text}
    if code:
        message["code"] = code
    with contextlib.suppress(*_CLOSED):
        await websocket.send_text(json.dumps(message))


@router.websocket("/ws/ring")
async def ring_live_proxy(websocket: WebSocket, src: str, reset: bool = False) -> None:
    """The live view: WebRTC signalling between the browser and `<src>_ring`
    in go2rtc. Video and the doorbell's audio, and — once the user presses
    Talk — the microphone, on one connection.

    Registers the stream (shared with any other viewer of the camera), relays
    the browser's offers — including later ones on the same connection, which
    go2rtc treats as renegotiation — and go2rtc's answers and candidates,
    redacted. Once go2rtc has answered, the Ring session is up; it is then
    kept through the linger period after the last viewer leaves.
    """
    if not security.request_is_authorized(websocket.cookies):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    try:
        await _live_session(websocket, src, reset=reset)
    finally:
        with contextlib.suppress(*_CLOSED):
            await websocket.close()


@dataclass
class _Viewer:
    """One browser connection on the live view, and the Ring stream it shares."""

    websocket: WebSocket
    src: str
    device_id: str
    entry: RingStream
    pool: _Sessions
    # What the browser sent, in order; None once the browser has gone.
    inbox: asyncio.Queue[Any]
    reader_task: asyncio.Task[None]
    host_header: str
    debug: LiveDebug


def _host_header(websocket: WebSocket) -> str:
    forwarded = websocket.headers.get("x-forwarded-host", "").split(",")[0]
    return forwarded or websocket.headers.get("host", "")


async def _camera_state(device_id: str | None) -> str:
    """live_state(), after a camera go2rtc's sign-in does not list yet has been
    looked for again."""
    state = live_state(device_id)
    if state == "missing":
        # A camera added to the Ring account after the sign-in: rolling the
        # key over asks go2rtc for the camera list again.
        invalidate_key()
        with contextlib.suppress(TalkError):
            await fresh_key()
        state = live_state(device_id)
    return state


async def _read_client(
    websocket: WebSocket, inbox: asyncio.Queue[Any], debug: LiveDebug, entry: RingStream
) -> None:
    try:
        with contextlib.suppress(*_CLOSED):
            while True:
                message = await websocket.receive()
                if message["type"] == "websocket.disconnect":
                    break
                text = message.get("text") or ""
                if text.startswith("live-debug:"):
                    debug.sample(text.removeprefix("live-debug:"))
                    continue
                if '"ringoff/playing"' in text:
                    entry.confirmed = True
                    debug.event("media playing")
                    continue
                await inbox.put(message)
    finally:
        inbox.put_nowait(None)


async def _to_upstream(upstream: ClientConnection, inbox: asyncio.Queue[Any]) -> None:
    """The browser's messages (offers, renegotiations, candidates) to go2rtc."""
    with contextlib.suppress(*_CLOSED):
        while (message := await inbox.get()) is not None:
            if message.get("text") is not None:
                await upstream.send(message["text"])


async def _to_client(viewer: _Viewer, upstream: ClientConnection) -> None:
    """go2rtc's answers and candidates to the browser, redacted."""
    src = viewer.src
    with contextlib.suppress(*_CLOSED):
        async for message in upstream:
            if isinstance(message, bytes):
                continue
            text = redact(message, viewer.entry.key)
            if '"type":"error"' in message.replace(" ", ""):
                await viewer.debug.milestone(viewer.websocket, "go2rtc error")
            if '"type":"error"' in message.replace(" ", "") and _AUTH_FAILURE.search(message):
                # Not proof that the stored token is dead (it was
                # never given to a dial): go2rtc lost or refused its
                # cached client — after a go2rtc restart, typically.
                # The next viewer rolls over, which says for sure;
                # "retry" lets this one be that viewer at once.
                log.info("Ring live view on %s: go2rtc reported %s", src, text[:300])
                invalidate_key()
                await _send_error(viewer.websocket, _error_value(text), RETRY)
                continue
            await viewer.websocket.send_text(text)
            if '"webrtc/answer"' in message:
                # Ring's session is up (go2rtc answers only after
                # pkg/ring Dial connected): keep it for the linger.
                viewer.pool.keep_alive(viewer.entry)
                # Candidates are only accepted once the answer is
                # set, so they follow it directly.
                await viewer.debug.milestone(viewer.websocket, "answer sent")
                candidates = await asyncio.to_thread(webrtc.webrtc_candidates, viewer.host_header)
                for candidate in candidates:
                    await viewer.websocket.send_text(
                        json.dumps({"type": "webrtc/candidate", "value": candidate})
                    )
                await viewer.debug.milestone(
                    viewer.websocket, f"extra candidates sent={len(candidates)}"
                )
            elif '"type":"error"' in message.replace(" ", ""):
                log.info("Ring live view on %s: go2rtc reported %s", src, text[:300])


async def _relay(viewer: _Viewer) -> None:
    """Registers the stream, then relays the signalling until either side ends."""
    # The browser's offer arrives at once, but go2rtc may only be asked once
    # the stream is registered. Reading continuously also notices a viewer
    # who leaves while waiting.
    registering = asyncio.create_task(viewer.pool.ensure_registered(viewer.entry))
    await asyncio.wait({registering, viewer.reader_task}, return_when=asyncio.FIRST_COMPLETED)
    if not registering.done():
        registering.cancel()
        await asyncio.gather(registering, return_exceptions=True)
        return
    try:
        registering.result()
    except TalkError as e:
        await viewer.debug.milestone(viewer.websocket, "registration failed")
        setup = live_state(viewer.device_id) != "ready"
        await _send_error(viewer.websocket, str(e), SETUP_NEEDED if setup else None)
        return
    # Tells the browser's waiting screen that Ring is being asked now.
    await viewer.websocket.send_text(json.dumps({"type": "ringoff/stage", "value": "dialing"}))
    log.info("Ring live view on %s started", viewer.src)

    await viewer.debug.milestone(viewer.websocket, "registered")
    upstream_url = f"{config.GO2RTC_WS}/api/ws?src={quote(viewer.entry.name, safe='')}"
    async with ws_lib.connect(upstream_url) as upstream:
        await viewer.debug.milestone(viewer.websocket, "go2rtc connected")
        # Whichever side ends first ends the session: once WebRTC is up
        # go2rtc sends nothing more over this socket unless the browser
        # renegotiates, so waiting for both would keep the go2rtc consumer
        # (and the Ring session) open after the viewer left.
        tasks = [
            asyncio.create_task(_to_upstream(upstream, viewer.inbox)),
            asyncio.create_task(_to_client(viewer, upstream)),
        ]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _live_session(websocket: WebSocket, src: str, *, reset: bool = False) -> None:
    debug = LiveDebug(websocket.query_params.get("trace"))
    await debug.milestone(websocket, "request received")
    device_id = go2rtc.go2rtc_streams().get(src)
    state = await _camera_state(device_id)
    if device_id is None or state != "ready":
        await debug.milestone(websocket, "camera unavailable")
        await _send_error(
            websocket,
            _NOT_READY[state],
            None if state == "unsupported" else SETUP_NEEDED,
        )
        return
    camera = load_state()["cameras"][device_id]

    inbox: asyncio.Queue[Any] = asyncio.Queue()
    pool = sessions()
    had_entry = f"{src}{RING_SUFFIX}" in pool.streams
    entry = pool.join(src, device_id, camera["camera_id"], reset=reset)
    if reset and had_entry and entry.key is None:
        await debug.milestone(websocket, "stream reset")
    await debug.milestone(websocket, "viewer joined")
    reader_task = asyncio.create_task(_read_client(websocket, inbox, debug, entry))
    viewer = _Viewer(
        websocket=websocket,
        src=src,
        device_id=device_id,
        entry=entry,
        pool=pool,
        inbox=inbox,
        reader_task=reader_task,
        host_header=_host_header(websocket),
        debug=debug,
    )
    started = time.monotonic()
    try:
        await _relay(viewer)
    except Exception as e:  # noqa: BLE001 - last resort: no traceback to the ASGI server
        log.warning("Ring live view proxy error (%s): %s", src, redact(e))
        with contextlib.suppress(*_CLOSED):
            await debug.milestone(websocket, "proxy error")
        await _send_error(websocket, "Could not reach go2rtc.")
    finally:
        debug.event("viewer left")
        reader_task.cancel()
        pool.leave(entry)
        log.info("Ring live view on %s ended after %.0fs", src, time.monotonic() - started)
        # Without a linger the stream is removed right away; finish that while
        # this connection's task still runs.
        removal = pool.removing.get(entry.name)
        if removal is not None:
            await asyncio.wait({removal}, timeout=5)


async def play_saved_reply(device_id: str, filename: str) -> bool:
    """Send a local recording through Ring even when no dashboard is open.

    go2rtc's Stream.Play connects the Ring backchannel before starting FFmpeg.
    A file source is paced in real time. Only server-generated basenames may
    enter this URL, never user-supplied names, paths or FFmpeg options.
    """
    if not re.fullmatch(r"[0-9a-f]{32}\.(webm|ogg|m4a|mp3|wav|aac)", filename):
        raise TalkError("Invalid saved reply file.")
    src = next((s for s, d in go2rtc.go2rtc_streams().items() if d == device_id), None)
    if src is None or await _camera_state(device_id) != "ready":
        return False
    camera = load_state()["cameras"][device_id]
    pool = sessions()
    entry = pool.join(src, device_id, camera["camera_id"])
    try:
        await pool.ensure_registered(entry)
        status, _ = await _go2rtc(
            "POST",
            "/api/streams",
            {"dst": entry.name, "src": f"ffmpeg:/replies/{filename}#audio=opus"},
        )
        if not 200 <= status < 300:
            raise TalkError("go2rtc could not start the saved reply.")
    finally:
        pool.leave(entry)
    return True
