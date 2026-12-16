"""
Live view and two-way talk through go2rtc's native Ring source.

When talk is set up for a camera, its live view no longer goes through
ring-mqtt. The webapp registers a go2rtc stream
`<stream>_ring: ring:?camera_id=…&device_id=…&refresh_token=…` while someone
watches, and the browser opens one WebRTC connection to it carrying the
doorbell's video and audio. The first Talk press adds the browser's microphone
to that same connection by WebRTC renegotiation (go2rtc ≥ 1.10.0,
internal/webrtc/webrtc.go renegotiate()), so video, the doorbell's audio and
the microphone share ONE Ring session and talking starts without a second
connection. If that live view fails, the browser falls back to ring-mqtt's
stream (/ws/video) and talk to its older mode: a separate, microphone-only
connection to the same `<stream>_ring` stream (/ws/talk).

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
from fastapi import HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

from openring import (
    config,
    event_store,
    go2rtc,
    httpclient,
    routing,
    security,
    settings_store,
    storage,
    stream_holds,
    webrtc,
)

if TYPE_CHECKING:
    from starlette.types import Message

log = logging.getLogger(__name__)

router = routing.router()

# go2rtc stream for a camera's Ring session: `<camera stream><RING_SUFFIX>`.
RING_SUFFIX = "_ring"
# Older webapps named it `_talk`; such a stream may still be in a running go2rtc.
_RUNTIME_SUFFIXES = (RING_SUFFIX, "_talk")
# Hard upper bound for one microphone-only talk connection (/ws/talk), enforced
# on the server as well as in the browser: a forgotten session keeps a Ring
# live session (and a battery doorbell's radio) up.
TALK_MAX_SECONDS = float(os.getenv("TALK_MAX_SECONDS", "300"))
# How long a key (a token go2rtc has a fresh client for) is used before it is
# rolled over. go2rtc reuses its cached client until Ring's access token is
# 60 s from expiry; Ring's access tokens last an hour.
RING_KEY_FRESH_SECONDS = float(os.getenv("RING_KEY_FRESH_SECONDS", "1800"))
# While streams are registered, how often the key's age is checked.
RING_KEY_CHECK_SECONDS = 60.0
# go2rtc's own RTSP server (default port 8554, internal to the Docker network).
# A DESCRIBE-only session on it keeps a Ring stream's producer running through
# the linger period after the last viewer, like RtspHold does on ring-mqtt.
GO2RTC_RTSP_URL = os.getenv("GO2RTC_RTSP_URL", "")

LIVE_SOURCE_SETTING = "live_view_source"
LIVE_SOURCES = ("auto", "ring-mqtt")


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
    """Mask tokens in text (or an exception) that came from go2rtc or Ring."""
    out = str(text)
    known = [s for s in secrets if s] + _known_secrets()
    for secret in sorted(set(known), key=len, reverse=True):
        out = out.replace(secret, "***")
        out = out.replace(quote(secret, safe=""), "***")
    return _TOKEN_PARAM.sub(lambda m: f"{m.group(1)}{m.group(2)}***", out)


# What decode_token() raises for a token not in go2rtc's format: bad base64
# or JSON (ValueError), or JSON of another shape.
_NOT_A_TOKEN = (ValueError, KeyError, TypeError, AttributeError)


def _known_secrets() -> list[str]:
    found = []
    for token in (load_state().get("token"), _key["token"]):
        if not token:
            continue
        found.append(token)
        # A token in another format is masked as it is.
        with contextlib.suppress(*_NOT_A_TOKEN):
            found.append(decode_token(token)[0])
    return found


# ── State: talk-auth.json ─────────────────────────────────────────────────────


def auth_file() -> Path:
    env = os.getenv("TALK_AUTH_FILE")
    return Path(env) if env else config.SETTINGS_FILE.parent / "talk-auth.json"


def load_state() -> dict:
    try:
        data = json.loads(auth_file().read_text())
    except (OSError, ValueError):  # missing, unreadable, or not JSON
        return {}
    return data if isinstance(data, dict) else {}


def save_state(state: dict) -> None:
    # 0600: the file holds a credential for the Ring account.
    storage.atomic_write(auth_file(), json.dumps(state, indent=2), mode=0o600)


def hardware_id() -> str:
    """The hardware id go2rtc's Ring session uses; stable across re-sign-ins,
    so Ring lists one "authorized client device" for talk, not one per attempt.
    Deliberately not ring_doorbell's default, which ring-mqtt's sign-in used."""
    return load_state().get("hardware_id") or str(uuid.uuid4())


def enabled() -> bool:
    state = load_state()
    return bool(state.get("token")) and state.get("status") == "ok"


def available(device_id: str | None) -> bool:
    """Whether this ring-mqtt camera can be talked to."""
    if not device_id:
        return False
    state = load_state()
    return (
        bool(state.get("token"))
        and state.get("status") == "ok"
        and device_id in (state.get("cameras") or {})
    )


def live_source_setting() -> str:
    value = settings_store.load_settings().get(LIVE_SOURCE_SETTING)
    return value if value in LIVE_SOURCES else "auto"


def live_source(device_id: str | None) -> str:
    """Where this camera's live view comes from: "ring" (go2rtc's Ring source,
    one session for video, audio and talk) or "ring-mqtt"."""
    return "ring" if available(device_id) and live_source_setting() == "auto" else "ring-mqtt"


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


def public_status() -> dict:
    """Talk status for the settings sheet — never the token."""
    state = load_state()
    names = settings_store.load_settings().get("camera_names") or {}
    cameras = state.get("cameras") or {}
    return {
        "enabled": bool(state.get("token")),
        "status": state.get("status") or ("ok" if state.get("token") else "off"),
        "cameras": [
            {"device_id": d, "name": names.get(d) or c.get("name") or d}
            for d, c in sorted(cameras.items())
        ],
        "unmatched": state.get("unmatched") or [],
        "error": state.get("error"),
        "enabled_at": state.get("enabled_at"),
        "token_updated_at": state.get("token_updated_at"),
        "live_source": live_source_setting(),
        "secure_hint": "Talking needs the dashboard to be opened over HTTPS.",
    }


# ── go2rtc API ────────────────────────────────────────────────────────────────


class TalkError(Exception):
    def __init__(self, message: str, auth_failed: bool = False) -> None:
        super().__init__(message)
        self.auth_failed = auth_failed


# What a request to go2rtc's API fails with: refused, timed out, or broken off.
_GO2RTC_ERRORS = (httpx.HTTPError, OSError)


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
        # Not chained: the cause's request carries the token in its URL.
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
    except (ValueError, AttributeError) as e:  # not JSON, or not an object
        raise TalkError(
            "go2rtc answered /api/ring with something unexpected. Is this go2rtc older than 1.9.13?"
        ) from e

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


async def go2rtc_renegotiates() -> bool:
    """Whether the running go2rtc accepts a second offer on a WebRTC
    connection as renegotiation (1.10.0, "Add WebRTC renegotiation for two-way
    audio"). An older one answers it with a new connection of its own, which
    would break the live view the moment Talk is pressed. An answer that does
    not say is given the benefit of the doubt: the browser also checks that the
    renegotiation answer belongs to its connection."""
    now = time.monotonic()
    checked = _state.version_checked
    if checked is not None and now - checked[0] < 300:
        return checked[1]
    ok = True
    # Unreachable, or an answer that is not a JSON object: assumed new enough.
    with contextlib.suppress(*_GO2RTC_ERRORS, ValueError, AttributeError):
        status, text = await _go2rtc("GET", "/api", {})
        found = re.match(r"v?(\d+)\.(\d+)\.(\d+)", str(json.loads(text).get("version") or ""))
        if status < 300 and found:
            ok = tuple(int(n) for n in found.groups()) >= (1, 10, 0)
    _state.version_checked = (now, ok)
    return ok


async def _register(name: str, src: str) -> bool:
    # PATCH, not PUT: PUT also tries to write the stream (and its token) into
    # go2rtc.yaml (internal/streams/api.go PatchConfig). PATCH stays in memory.
    # On a stream that exists it only swaps the source URL
    # (internal/streams/streams.go Patch → SetSource); a running Ring session
    # carries on.
    status, _ = await _go2rtc("PATCH", "/api/streams", {"name": name, "src": src})
    return status < 300


async def _unregister(name: str) -> None:
    # Removes it from go2rtc's map; go2rtc's attempt to also drop it from its
    # read-only config fails harmlessly with 400. An unreachable go2rtc has no
    # stream to remove.
    with contextlib.suppress(*_GO2RTC_ERRORS):
        await _go2rtc("DELETE", "/api/streams", {"src": name})


def _match_cameras(found: list[dict]) -> tuple[dict, list[str]]:
    """Ring cameras (as go2rtc sees them) → ring-mqtt device ids.

    ring-mqtt names cameras by Ring's `device_id` (the MAC-like id in its MQTT
    topics), and go2rtc's source URLs carry the same field, so this is a plain
    lookup. Cameras unknown to this dashboard are reported, not dropped
    silently.
    """
    known = set(go2rtc.go2rtc_streams().values()) | set(event_store.device_states)
    matched, unmatched = {}, []
    for cam in found:
        if cam["device_id"] in known:
            matched[cam["device_id"]] = {"camera_id": cam["camera_id"], "name": cam["name"]}
        else:
            unmatched.append(cam["name"] or cam["device_id"])
    return matched, unmatched


async def enable(refresh_token: str, hw_id: str) -> dict:
    """Finish the talk sign-in: hand the fresh token to go2rtc once, so it is
    proven to work there, and store what go2rtc rotated it to."""
    token = encode_token(refresh_token, hw_id)
    try:
        current, found = await discover(token)
    except TalkError as e:
        log.warning("Talk: enabling failed: %s", e)
        raise HTTPException(502, str(e)) from e
    matched, unmatched = _match_cameras(found)
    now = time.time()
    state = load_state()
    state.update(
        {
            "version": 1,
            "hardware_id": hw_id,
            "token": current,
            "status": "ok",
            "error": None,
            "cameras": matched,
            "unmatched": unmatched,
            "enabled_at": now,
            "token_updated_at": now,
        }
    )
    save_state(state)
    # go2rtc now has a fresh client cached under the token it was just given:
    # the first live views can use it without another refresh.
    _set_key(token)
    log.info(
        "%s",
        f"Talk enabled for {len(matched)} camera(s)"
        + (f"; {len(unmatched)} Ring camera(s) not on this dashboard" if unmatched else ""),
    )
    return {"success": True, "cameras": len(matched), "unmatched": unmatched}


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
            raise TalkError("Talk is not enabled. Enable it in Settings → Two-way talk.")
        try:
            current, found = await discover(stored)
        except TalkError as e:
            log.warning("Talk: could not refresh the Ring sign-in through go2rtc: %s", e)
            if e.auth_failed:
                _mark("reauth", "Ring no longer accepts the talk sign-in. Enable talk again.")
            raise
        state = load_state()
        if current != stored:
            state["token"] = current
            state["token_updated_at"] = time.time()
        # The camera list may have changed since talk was enabled.
        if found:
            matched, unmatched = _match_cameras(found)
            if matched:
                state["cameras"], state["unmatched"] = matched, unmatched
        state["status"], state["error"] = "ok", None
        save_state(state)
        _set_key(stored)
        log.info("Talk: Ring sign-in refreshed through go2rtc; stored the rotated token")
        return stored


# ── Ring streams: registration, sharing, linger ───────────────────────────────


def _go2rtc_rtsp_base() -> str:
    if GO2RTC_RTSP_URL:
        return GO2RTC_RTSP_URL.rstrip("/")
    host = urlsplit(config.GO2RTC_URL).hostname or "go2rtc"
    return f"rtsp://{host}:8554"


class _GoHold(stream_holds.RtspHold):
    """A DESCRIBE-only RTSP session on go2rtc's own RTSP server for a Ring
    stream. go2rtc's RTSP server adds a consumer on DESCRIBE
    (internal/rtsp/rtsp.go tcpHandler) and drops its packets until PLAY
    (pkg/rtsp/consumer.go packetWriter), so this keeps the Ring session running
    at no cost while nobody watches, exactly as RtspHold does on ring-mqtt."""

    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self.url = f"{_go2rtc_rtsp_base()}/{quote(stream, safe='')}"

    async def open(self) -> bool:
        parts = urlsplit(self.url)
        host, port = parts.hostname or "go2rtc", parts.port or 8554
        # Only opened once the Ring session is up, so go2rtc answers at once;
        # no retries, which would each be another Ring dial.
        reader, problem, _ = await self._describe(host, port, self.url, "", time.monotonic() + 10)
        if reader is None:
            self.close()
            log.info(
                "Ring stream %s: no keep-alive through go2rtc's RTSP server (%s); "
                "it ends with its last viewer",
                self.device_id,
                problem,
            )
            return False
        self._tasks = [
            asyncio.create_task(self._drain(reader)),
            asyncio.create_task(self._keepalive(self.url, "")),
        ]
        return True


def _make_hold(name: str) -> stream_holds.RtspHold:
    """The keep-alive for Ring stream `name`. A seam for the tests."""
    return _GoHold(name)


class RingStream:
    """One camera's `<stream>_ring` in go2rtc, shared by every live view and
    talk connection on that camera. go2rtc gives a stream one producer for all
    its consumers (internal/streams/add_consumer.go), so two tabs on the same
    camera share one Ring session."""

    def __init__(self, name: str, device_id: str, camera_id: int) -> None:
        self.name = name
        self.device_id = device_id
        self.camera_id = camera_id
        self.viewers = 0
        self.key: str | None = None  # the key it is registered with
        self.hold: stream_holds.RtspHold | None = None
        self.hold_task: asyncio.Task[bool] | None = None
        self.expiry: asyncio.TimerHandle | None = None


class _Sessions:
    """The Ring streams on this event loop."""

    def __init__(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.streams: dict[str, RingStream] = {}
        # Removals in flight: registering the same name waits for them, so a
        # DELETE can never land after a new viewer's PATCH.
        self.removing: dict[str, asyncio.Task[None]] = {}
        self.token_lock = asyncio.Lock()
        self.rollover_task: asyncio.Task[None] | None = None

    def join(self, src: str, device_id: str, camera_id: int) -> RingStream:
        name = f"{src}{RING_SUFFIX}"
        entry = self.streams.get(name)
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
            # Not chained: the cause's request carries the key in its URL.
            raise TalkError(f"go2rtc is not reachable: {e.__class__.__name__}") from None
        if not ok:
            raise TalkError("go2rtc refused the Ring stream. Is go2rtc 1.10.0 or newer running?")
        entry.key = key
        if self.rollover_task is None or self.rollover_task.done():
            self.rollover_task = asyncio.create_task(self._rollover_loop())

    def keep_alive(self, entry: RingStream) -> None:
        """The Ring session is up: hold it through the linger period too."""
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
        # The same grace period as ring-mqtt's streams (SharedHold): the hold
        # keeps the Ring session up, so reopening the view, reloading the page
        # or a second tab within it starts at once. A stream whose session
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
            entry.hold.close()  # go2rtc stops the Ring producer
        entry.hold = entry.hold_task = None
        task = asyncio.ensure_future(_unregister(entry.name))
        self.removing[entry.name] = task

        def done(t: asyncio.Task[None], name: str = entry.name) -> None:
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
                log.warning("Talk: could not roll the Ring sign-in over: %s", e)
            # Last resort: anything else would end the loop for good, and the
            # streams' URLs would go stale. Logged redacted and without a
            # traceback, which could carry a token.
            except Exception as e:  # noqa: BLE001 - see above
                log.warning("Talk: key roll-over failed: %s", redact(e))

    async def close_all(self) -> None:
        for entry in list(self.streams.values()):
            if entry.expiry is not None:
                entry.expiry.cancel()
            self._remove(entry)
        if self.removing:
            await asyncio.wait(set(self.removing.values()), timeout=5)


@dataclass
class _State:
    # The Ring streams, for the event loop they were created on.
    sessions: _Sessions | None = None
    # (monotonic time, answer) of the last go2rtc_renegotiates() check.
    version_checked: tuple[float, bool] | None = None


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
async def talk_status() -> dict[str, Any]:
    return public_status()


@router.delete("/api/talk")
async def talk_disable() -> dict[str, Any]:
    """Forget the talk sign-in. Ring still lists the device until it is
    removed in the Ring app (Control Center → Authorized Client Devices)."""
    await sessions().close_all()
    _set_key(None)
    auth_file().unlink(missing_ok=True)
    log.info("Talk disabled")
    return {"success": True}


class LiveSourceRequest(BaseModel):
    value: str


@router.post("/api/talk/live-source")
async def set_live_source(req: LiveSourceRequest) -> dict[str, Any]:
    """Settings → Two-way talk → Live view source: "auto" plays the live view
    through go2rtc's Ring source where talk is set up (falling back to
    ring-mqtt when that fails); "ring-mqtt" always uses ring-mqtt."""
    if req.value not in LIVE_SOURCES:
        raise HTTPException(422, f"live view source must be one of {', '.join(LIVE_SOURCES)}")
    settings = settings_store.load_settings()
    settings[LIVE_SOURCE_SETTING] = req.value
    settings_store.save_settings(settings)
    return {"success": True, "live_source": req.value}


# How a relayed WebSocket ends: the browser left (Starlette raises
# WebSocketDisconnect, or RuntimeError once the socket is closed, and the
# server may raise OSError) or go2rtc closed its end.
_CLOSED = (WebSocketDisconnect, RuntimeError, OSError, ws_lib.ConnectionClosed)


async def _send_error(websocket: WebSocket, text: str) -> None:
    with contextlib.suppress(*_CLOSED):
        await websocket.send_text(json.dumps({"type": "error", "value": text}))


def _camera_for(src: str) -> tuple[str, dict] | None:
    """The talk-enabled camera behind live stream `src`, if any."""
    device_id = go2rtc.go2rtc_streams().get(src)
    if not device_id or not available(device_id):
        return None
    camera = (load_state().get("cameras") or {}).get(device_id)
    if not camera:
        return None
    return device_id, camera


def _host_header(websocket: WebSocket) -> str:
    forwarded = websocket.headers.get("x-forwarded-host", "").split(",")[0]
    return forwarded or websocket.headers.get("host", "")


@dataclass
class _Viewer:
    """One browser connection to a camera's Ring stream."""

    websocket: WebSocket
    src: str
    kind: str  # "live view" or "talk", for the log
    host_header: str
    sessions: _Sessions
    entry: RingStream


async def _read_client(websocket: WebSocket, inbox: asyncio.Queue[Message | None]) -> None:
    """Queue the browser's messages; None once it has gone."""
    try:
        with contextlib.suppress(*_CLOSED):
            while True:
                message = await websocket.receive()
                if message["type"] == "websocket.disconnect":
                    break
                await inbox.put(message)
    finally:
        inbox.put_nowait(None)


async def _registered_before_leaving(viewer: _Viewer, reader_task: asyncio.Task[None]) -> bool:
    """Register the Ring stream. False if the viewer left first, or if it
    could not be registered, which the browser is told."""
    registering = asyncio.create_task(viewer.sessions.ensure_registered(viewer.entry))
    await asyncio.wait({registering, reader_task}, return_when=asyncio.FIRST_COMPLETED)
    if not registering.done():
        registering.cancel()
        await asyncio.gather(registering, return_exceptions=True)
        return False
    try:
        registering.result()
    except TalkError as e:
        await _send_error(viewer.websocket, str(e))
        return False
    return True


async def _to_upstream(
    inbox: asyncio.Queue[Message | None], upstream: ws_lib.ClientConnection
) -> None:
    with contextlib.suppress(*_CLOSED):
        while (message := await inbox.get()) is not None:
            if message.get("text") is not None:
                await upstream.send(message["text"])


async def _to_client(viewer: _Viewer, upstream: ws_lib.ClientConnection) -> None:
    websocket, entry = viewer.websocket, viewer.entry
    with contextlib.suppress(*_CLOSED):
        async for message in upstream:
            if isinstance(message, bytes):
                continue
            text = redact(message, entry.key)
            await websocket.send_text(text)
            if '"webrtc/answer"' in message:
                # Ring's session is up (go2rtc answers only after pkg/ring
                # Dial connected): keep it for the linger.
                viewer.sessions.keep_alive(entry)
                # Candidates are only accepted once the answer is set, so they
                # follow it directly.
                for candidate in await asyncio.to_thread(
                    webrtc.webrtc_candidates, viewer.host_header
                ):
                    await websocket.send_text(
                        json.dumps({"type": "webrtc/candidate", "value": candidate})
                    )
            elif '"type":"error"' in message.replace(" ", ""):
                log.info("Ring %s on %s: go2rtc reported %s", viewer.kind, viewer.src, text[:300])
                if _AUTH_FAILURE.search(message):
                    # Not proof that the stored token is dead (it was never
                    # given to a dial): go2rtc lost or refused its cached
                    # client. The next viewer rolls over, which says for sure.
                    invalidate_key()


async def _relay(
    viewer: _Viewer,
    inbox: asyncio.Queue[Message | None],
    upstream: ws_lib.ClientConnection,
    max_seconds: float | None,
) -> None:
    """Relay both ways until either side ends or `max_seconds` have passed."""
    tasks = [
        asyncio.create_task(_to_upstream(inbox, upstream)),
        asyncio.create_task(_to_client(viewer, upstream)),
    ]
    done, _ = await asyncio.wait(tasks, timeout=max_seconds, return_when=asyncio.FIRST_COMPLETED)
    if not done:
        await _send_error(viewer.websocket, "Talk session reached its time limit.")
    for task in tasks:
        task.cancel()
    for result in await asyncio.gather(*tasks, return_exceptions=True):
        if isinstance(result, Exception):
            log.warning("Ring %s relay on %s failed: %s", viewer.kind, viewer.src, redact(result))


async def _ring_session(
    websocket: WebSocket, src: str, kind: str, max_seconds: float | None
) -> None:
    """WebRTC signalling between the browser and `<src>_ring` in go2rtc.

    Registers the stream (shared with any other viewer of the camera), relays
    the browser's offers — including later ones on the same connection, which
    go2rtc treats as renegotiation — and go2rtc's answers and candidates,
    redacted. Once go2rtc has answered, the Ring session is up; it is then
    kept through the linger period after the last viewer leaves.
    """
    host_header = _host_header(websocket)
    found = _camera_for(src)
    if found is None:
        await _send_error(
            websocket, "Talk is not enabled for this camera. Enable it in Settings → Two-way talk."
        )
        return
    device_id, camera = found

    # The browser's offer arrives at once, but go2rtc may only be asked once
    # the stream is registered. Reading continuously also notices a viewer
    # who leaves while waiting.
    inbox: asyncio.Queue[Message | None] = asyncio.Queue()
    reader_task = asyncio.create_task(_read_client(websocket, inbox))
    s = sessions()
    entry = s.join(src, device_id, camera["camera_id"])
    viewer = _Viewer(websocket, src, kind, host_header, s, entry)
    started = time.monotonic()
    try:
        if not await _registered_before_leaving(viewer, reader_task):
            return
        # Tells the browser's waiting screen that Ring is being asked now.
        await websocket.send_text(json.dumps({"type": "ringoff/stage", "value": "dialing"}))
        log.info("Ring %s on %s started", kind, src)

        upstream_url = f"{config.GO2RTC_WS}/api/ws?src={quote(entry.name, safe='')}"
        async with ws_lib.connect(upstream_url) as upstream:
            await _relay(viewer, inbox, upstream, max_seconds)
    # Last resort. Expected here: go2rtc's WebSocket refusing or failing, and
    # the browser leaving. Anything else is reported the same way instead of
    # escaping to the ASGI server, whose traceback could carry a token.
    except Exception as e:  # noqa: BLE001 - see above
        log.warning("Ring %s proxy error (%s): %s", kind, src, redact(e))
        await _send_error(websocket, "Could not reach go2rtc.")
    finally:
        reader_task.cancel()
        s.leave(entry)
        log.info("Ring %s on %s ended after %.0fs", kind, src, time.monotonic() - started)
        # Without a linger the stream is removed right away; finish that while
        # this connection's task still runs.
        removal = s.removing.get(entry.name)
        if removal is not None:
            await asyncio.wait({removal}, timeout=5)


@router.websocket("/ws/ring")
async def ring_live_proxy(websocket: WebSocket, src: str) -> None:
    """Live view through go2rtc's Ring source: video, the doorbell's audio and,
    once the user presses Talk, the microphone on one connection. `src` is the
    camera's live stream name; any error before the picture makes the browser
    fall back to /ws/video (ring-mqtt)."""
    if not security.request_is_authorized(websocket.cookies):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    try:
        found = _camera_for(src)
        if found is not None and live_source(found[0]) != "ring":
            await _send_error(websocket, "The live view is set to use ring-mqtt only.")
            return
        if found is not None and not await go2rtc_renegotiates():
            await _send_error(
                websocket,
                "The live view through go2rtc's Ring source needs go2rtc 1.10.0 or newer.",
            )
            return
        await _ring_session(websocket, src, "live view", None)
    finally:
        with contextlib.suppress(*_CLOSED):
            await websocket.close()


@router.websocket("/ws/talk")
async def talk_proxy(websocket: WebSocket, src: str) -> None:
    """Talk while the live view plays from ring-mqtt (the fallback): a
    microphone-only connection to the same `<src>_ring` stream, so with a
    ring-source live view of the camera open elsewhere it joins that session."""
    if not security.request_is_authorized(websocket.cookies):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    try:
        await _ring_session(websocket, src, "talk", TALK_MAX_SECONDS)
    finally:
        with contextlib.suppress(*_CLOSED):
            await websocket.close()
