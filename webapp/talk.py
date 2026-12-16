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
import json
import os
import re
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import websockets as ws_lib
from fastapi import APIRouter, HTTPException, WebSocket

router = APIRouter()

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


def _main():
    """The webapp module. Imported lazily: main imports this module."""
    import main
    return main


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


def redact(text: str, *secrets: str | None) -> str:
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
        try:
            found.append(decode_token(token)[0])
        except Exception:
            pass
    return found


# ── State: talk-auth.json ─────────────────────────────────────────────────────

def auth_file() -> Path:
    env = os.getenv("TALK_AUTH_FILE")
    return Path(env) if env else _main().SETTINGS_FILE.parent / "talk-auth.json"


def load_state() -> dict:
    try:
        data = json.loads(auth_file().read_text())
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_state(state: dict) -> None:
    # 0600: the file holds a credential for the Ring account.
    _main()._atomic_write(auth_file(), json.dumps(state, indent=2), mode=0o600)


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
    return "ring:?" + urlencode({"camera_id": str(camera_id), "device_id": device_id,
                                 "refresh_token": token})


def _dashboard_devices() -> set[str]:
    m = _main()
    return set(m.go2rtc_streams().values()) | set(m.device_states)


def public_status() -> dict:
    """Status of the live view's Ring sign-in for the settings sheet — never
    the token. `cameras` are the ones on this dashboard; `unmatched` are Ring
    cameras go2rtc sees that the dashboard does not show."""
    state = load_state()
    names = (_main().load_settings().get("camera_names") or {})
    cameras = state.get("cameras") or {}
    known = _dashboard_devices()
    return {
        "enabled":          bool(state.get("token")),
        "status":           state.get("status") or ("ok" if state.get("token") else "off"),
        "cameras":          [{"device_id": d, "name": names.get(d) or c.get("name") or d}
                             for d, c in sorted(cameras.items()) if d in known],
        "unmatched":        [c.get("name") or d for d, c in sorted(cameras.items())
                             if d not in known],
        "error":            state.get("error"),
        "enabled_at":       state.get("enabled_at"),
        "token_updated_at": state.get("token_updated_at"),
        "secure_hint":      "Talking needs the dashboard to be opened over HTTPS.",
    }

# ── go2rtc API ────────────────────────────────────────────────────────────────

class TalkError(Exception):
    def __init__(self, message: str, auth_failed: bool = False):
        super().__init__(message)
        self.auth_failed = auth_failed


async def _go2rtc(method: str, path: str, params: dict) -> tuple[int, str]:
    """One request to go2rtc's API. A seam for the tests."""
    m = _main()
    resp = await m.http_client().request(method, f"{m.GO2RTC_URL}{path}", params=params,
                                         timeout=60)
    return resp.status_code, resp.text


_AUTH_FAILURE = re.compile(r"invalid_grant|status 40[13]|2FA required|refresh token",
                           re.IGNORECASE)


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
    except Exception as e:
        raise TalkError(f"go2rtc is not reachable: {e.__class__.__name__}")
    if status == 404 and "no sources" in text:
        raise TalkError("Ring reports no cameras for this account.")
    if status >= 300:
        message = redact(text.strip(), token)[:300] or f"HTTP {status}"
        raise TalkError(f"go2rtc could not use the Ring sign-in: {message}",
                        auth_failed=bool(_AUTH_FAILURE.search(text)))
    try:
        sources = json.loads(text).get("sources") or []
    except Exception:
        raise TalkError("go2rtc answered /api/ring with something unexpected. "
                        "Is this go2rtc older than 1.9.13?")

    current, cameras = token, []
    for source in sources:
        url = source.get("url") or ""
        if not url.startswith("ring:") or "snapshot" in parse_qs(urlsplit(url).query,
                                                                  keep_blank_values=True):
            continue
        query = parse_qs(urlsplit(url).query)
        rotated = (query.get("refresh_token") or [""])[0]
        if rotated:
            current = rotated
        try:
            camera_id = int((query.get("camera_id") or [""])[0])
        except ValueError:
            continue
        cameras.append({"camera_id": camera_id,
                        "device_id": (query.get("device_id") or [""])[0],
                        "name": source.get("name") or ""})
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
    try:
        # Removes it from go2rtc's map; go2rtc's attempt to also drop it from
        # its read-only config fails harmlessly with 400.
        await _go2rtc("DELETE", "/api/streams", {"src": name})
    except Exception:
        pass


def _cameras(found: list[dict]) -> dict:
    """Every Ring camera go2rtc's sign-in sees, by Ring's `device_id`.

    ring-mqtt names cameras by the same `device_id` (the MAC-like id in its
    MQTT topics), so the dashboard looks its cameras up here. All of them are
    kept, not only those the dashboard knows right now: during setup this
    sign-in happens before ring-mqtt has announced a single camera.
    """
    return {cam["device_id"]: {"camera_id": cam["camera_id"], "name": cam["name"]}
            for cam in found if cam["device_id"]}


async def enable(refresh_token: str, hw_id: str) -> dict:
    """Finish the sign-in for go2rtc: hand the fresh token to go2rtc once, so
    it is proven to work there, and store what go2rtc rotated it to."""
    token = encode_token(refresh_token, hw_id)
    try:
        current, found = await discover(token)
    except TalkError as e:
        print(f"Live view: Ring sign-in for go2rtc failed: {e}")
        raise HTTPException(502, str(e))
    now = time.time()
    state = load_state()
    state.update({
        "version": 1, "hardware_id": hw_id, "token": current, "status": "ok",
        "error": None, "cameras": _cameras(found), "enabled_at": now,
        "token_updated_at": now,
    })
    state.pop("unmatched", None)        # older files; now computed when asked for
    save_state(state)
    # go2rtc now has a fresh client cached under the token it was just given:
    # the first live views can use it without another refresh.
    _set_key(token)
    status = public_status()
    print(f"Live view: go2rtc signed in to Ring, {len(found)} camera(s)")
    return {"success": True, "cameras": len(status["cameras"]),
            "unmatched": status["unmatched"]}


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
            print(f"Live view: could not refresh the Ring sign-in through go2rtc: {e}")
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
        print("Live view: Ring sign-in refreshed through go2rtc; stored the rotated token")
        return stored

# ── Ring streams: registration, sharing, linger ───────────────────────────────

def _go2rtc_rtsp_base() -> str:
    if GO2RTC_RTSP_URL:
        return GO2RTC_RTSP_URL.rstrip("/")
    host = urlsplit(_main().GO2RTC_URL).hostname or "go2rtc"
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

    def __init__(self, name: str):
        self.name = name
        self.url = f"{_go2rtc_rtsp_base()}/{quote(name, safe='')}"
        self._writer: asyncio.StreamWriter | None = None
        self._tasks: list[asyncio.Task] = []

    def _request(self, method: str, cseq: int) -> bytes:
        extra = "Accept: application/sdp\r\n" if method == "DESCRIBE" else ""
        return (f"{method} {self.url} RTSP/1.0\r\nCSeq: {cseq}\r\n"
                f"User-Agent: {_main().USER_AGENT}\r\n{extra}\r\n").encode()

    async def open(self) -> bool:
        parts = urlsplit(self.url)
        problem = ""
        try:
            reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(parts.hostname or "go2rtc", parts.port or 8554), 5)
            self._writer.write(self._request("DESCRIBE", 1))
            await self._writer.drain()
            status = await asyncio.wait_for(reader.readline(), 10)
            if not status.startswith(b"RTSP/1.0 200"):
                problem = status.decode(errors="replace").strip() or "closed without an answer"
        except Exception as e:
            problem = f"{e.__class__.__name__}"
        if problem:
            self.close()
            print(f"Ring stream {self.name}: no keep-alive through go2rtc's RTSP server "
                  f"({problem}); it ends with its last viewer")
            return False
        self._tasks = [asyncio.create_task(self._drain(reader)),
                       asyncio.create_task(self._keepalive())]
        return True

    async def _drain(self, reader: asyncio.StreamReader) -> None:
        # The SDP body and OPTIONS replies are of no interest; reading them
        # keeps the server from blocking on a full socket.
        try:
            while await reader.read(65536):
                pass
        except Exception:
            pass

    async def _keepalive(self) -> None:
        cseq = 2
        try:
            while self._writer is not None:
                await asyncio.sleep(self.KEEPALIVE_INTERVAL)
                self._writer.write(self._request("OPTIONS", cseq))
                await self._writer.drain()
                cseq += 1
        except Exception:
            pass

    @property
    def is_open(self) -> bool:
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


def _make_hold(name: str) -> RtspKeepAlive:
    """A seam for the tests."""
    return RtspKeepAlive(name)


class RingStream:
    """One camera's `<stream>_ring` in go2rtc, shared by every live view of
    that camera. go2rtc gives a stream one producer for all
    its consumers (internal/streams/add_consumer.go), so two tabs on the same
    camera share one Ring session."""

    def __init__(self, name: str, device_id: str, camera_id: int):
        self.name = name
        self.device_id = device_id
        self.camera_id = camera_id
        self.viewers = 0
        self.key: str | None = None          # the key it is registered with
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
        except Exception as e:
            raise TalkError(f"go2rtc is not reachable: {e.__class__.__name__}")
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
        # A grace period: the hold keeps the Ring session up, so reopening the
        # view, reloading the page or a second tab within it starts at once. A stream whose session
        # never came up is kept registered just as long; that costs nothing.
        linger = _main().STREAM_LINGER_SECONDS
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
            entry.hold.close()             # go2rtc stops the Ring producer
        entry.hold = entry.hold_task = None
        task = asyncio.ensure_future(_unregister(entry.name))
        self.removing[entry.name] = task

        def done(t, name=entry.name):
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
                print(f"Live view: could not roll the Ring sign-in over: {e}")
            except Exception as e:
                print(f"Live view: key roll-over failed: {redact(e)}")

    async def close_all(self) -> None:
        for entry in list(self.streams.values()):
            if entry.expiry is not None:
                entry.expiry.cancel()
            self._remove(entry)
        if self.removing:
            await asyncio.wait(set(self.removing.values()), timeout=5)


_sessions: _Sessions | None = None


def sessions() -> _Sessions:
    global _sessions
    if _sessions is None or _sessions.loop is not asyncio.get_running_loop():
        _sessions = _Sessions()
    return _sessions


async def shutdown() -> None:
    """Webapp stopping: end lingering Ring sessions and drop the streams."""
    if _sessions is not None and _sessions.loop is asyncio.get_running_loop():
        await _sessions.close_all()

# ── Routes ────────────────────────────────────────────────────────────────────

@router.get("/api/talk/status")
async def talk_status():
    return public_status()


@router.delete("/api/talk")
async def talk_disable():
    """Forget go2rtc's Ring sign-in; the live view then needs a new one. Ring
    still lists the device until it is removed in the Ring app (Control
    Center → Authorized Client Devices)."""
    await sessions().close_all()
    _set_key(None)
    try:
        auth_file().unlink()
    except FileNotFoundError:
        pass
    print("Live view: go2rtc's Ring sign-in removed")
    return {"success": True}


def _error_value(text: str) -> str:
    try:
        return str(json.loads(text).get("value") or text)
    except Exception:
        return text


async def _send_error(websocket: WebSocket, text: str, code: str | None = None) -> None:
    message = {"type": "error", "value": text}
    if code:
        message["code"] = code
    try:
        await websocket.send_text(json.dumps(message))
    except Exception:
        pass


@router.websocket("/ws/ring")
async def ring_live_proxy(websocket: WebSocket, src: str):
    """The live view: WebRTC signalling between the browser and `<src>_ring`
    in go2rtc. Video and the doorbell's audio, and — once the user presses
    Talk — the microphone, on one connection.

    Registers the stream (shared with any other viewer of the camera), relays
    the browser's offers — including later ones on the same connection, which
    go2rtc treats as renegotiation — and go2rtc's answers and candidates,
    redacted. Once go2rtc has answered, the Ring session is up; it is then
    kept through the linger period after the last viewer leaves.
    """
    m = _main()
    if not m.request_is_authorized(websocket.cookies):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    try:
        await _live_session(websocket, src)
    finally:
        try:
            await websocket.close()
        except Exception:
            pass


async def _live_session(websocket: WebSocket, src: str) -> None:
    m = _main()
    host_header = (websocket.headers.get("x-forwarded-host", "").split(",")[0]
                   or websocket.headers.get("host", ""))
    device_id = m.go2rtc_streams().get(src)
    state = live_state(device_id)
    if state == "missing":
        # A camera added to the Ring account after the sign-in: rolling the
        # key over asks go2rtc for the camera list again.
        invalidate_key()
        try:
            await fresh_key()
        except TalkError:
            pass
        state = live_state(device_id)
    if state != "ready":
        await _send_error(websocket, {
            "unsupported": "This stream is not a Ring camera.",
            "setup": "The live view is not set up yet: go2rtc needs its own Ring sign-in.",
            "reauth": "Ring no longer accepts go2rtc's sign-in. Sign in again.",
            "missing": "go2rtc's Ring sign-in does not include this camera. Sign in again.",
        }[state], None if state == "unsupported" else SETUP_NEEDED)
        return
    camera = load_state()["cameras"][device_id]

    # The browser's offer arrives at once, but go2rtc may only be asked once
    # the stream is registered. Reading continuously also notices a viewer
    # who leaves while waiting.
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
    s = sessions()
    entry = s.join(src, device_id, camera["camera_id"])
    started = time.monotonic()
    try:
        registering = asyncio.create_task(s.ensure_registered(entry))
        await asyncio.wait({registering, reader_task}, return_when=asyncio.FIRST_COMPLETED)
        if not registering.done():
            registering.cancel()
            await asyncio.gather(registering, return_exceptions=True)
            return
        try:
            registering.result()
        except TalkError as e:
            await _send_error(websocket, str(e),
                              SETUP_NEEDED if live_state(device_id) != "ready" else None)
            return
        # Tells the browser's waiting screen that Ring is being asked now.
        await websocket.send_text(json.dumps({"type": "ringoff/stage", "value": "dialing"}))
        print(f"Ring live view on {src} started")

        upstream_url = f"{m.GO2RTC_WS}/api/ws?src={quote(entry.name, safe='')}"
        async with ws_lib.connect(upstream_url) as upstream:
            async def to_upstream():
                try:
                    while (message := await inbox.get()) is not None:
                        if message.get("text") is not None:
                            await upstream.send(message["text"])
                except Exception:
                    pass

            async def to_client():
                try:
                    async for message in upstream:
                        if isinstance(message, bytes):
                            continue
                        text = redact(message, entry.key)
                        if ('"type":"error"' in message.replace(" ", "")
                                and _AUTH_FAILURE.search(message)):
                            # Not proof that the stored token is dead (it was
                            # never given to a dial): go2rtc lost or refused its
                            # cached client — after a go2rtc restart, typically.
                            # The next viewer rolls over, which says for sure;
                            # "retry" lets this one be that viewer at once.
                            print(f"Ring live view on {src}: go2rtc reported {text[:300]}")
                            invalidate_key()
                            await _send_error(websocket, _error_value(text), RETRY)
                            continue
                        await websocket.send_text(text)
                        if '"webrtc/answer"' in message:
                            # Ring's session is up (go2rtc answers only after
                            # pkg/ring Dial connected): keep it for the linger.
                            s.keep_alive(entry)
                            # Candidates are only accepted once the answer is
                            # set, so they follow it directly.
                            for candidate in await asyncio.to_thread(
                                    m.webrtc_candidates, host_header):
                                await websocket.send_text(json.dumps(
                                    {"type": "webrtc/candidate", "value": candidate}))
                        elif '"type":"error"' in message.replace(" ", ""):
                            print(f"Ring live view on {src}: go2rtc reported {text[:300]}")
                except Exception:
                    pass

            # Whichever side ends first ends the session: once WebRTC is up
            # go2rtc sends nothing more over this socket unless the browser
            # renegotiates, so waiting for both would keep the go2rtc consumer
            # (and the Ring session) open after the viewer left.
            tasks = [asyncio.create_task(to_upstream()), asyncio.create_task(to_client())]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    except Exception as e:
        print(f"Ring live view proxy error ({src}): {redact(e)}")
        await _send_error(websocket, "Could not reach go2rtc.")
    finally:
        reader_task.cancel()
        s.leave(entry)
        print(f"Ring live view on {src} ended after {time.monotonic() - started:.0f}s")
        # Without a linger the stream is removed right away; finish that while
        # this connection's task still runs.
        removal = s.removing.get(entry.name)
        if removal is not None:
            await asyncio.wait({removal}, timeout=5)
