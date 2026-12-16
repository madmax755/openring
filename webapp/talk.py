"""
Two-way talk ("answer the door") through go2rtc's native Ring source.

Live video keeps using ring-mqtt's RTSP stream. ring-mqtt's stream is
receive-only, so talking goes through a second, short-lived go2rtc stream per
camera, `<stream>_talk: ring:?camera_id=…&device_id=…&refresh_token=…`, which
exists in go2rtc only while someone is talking. The browser sends its
microphone to that stream over WebRTC; go2rtc forwards it to the doorbell's
speaker (Opus, pkg/ring/client.go in go2rtc).

Why the webapp owns the Ring token (see docs/development/two-way-talk.md):
go2rtc v1.10.0 refreshes the Ring token it is given and keeps the rotated one
in memory only (pkg/ring/client.go:56 passes no onTokenRefresh callback). After
a restart, or once its cached access token has expired, it starts again from
the token in its source URL. So this module:

  * signs in to Ring separately for go2rtc (its own hardware id, so ring-mqtt's
    token chain is never touched),
  * never writes the token into go2rtc.yaml (go2rtc mounts /config read-only
    anyway) but registers the talk stream in memory with PATCH /api/streams
    when a talk session starts and removes it when the last one ends,
  * reads the rotated token back from go2rtc's own `/api/ring` endpoint after
    each session (which answers from go2rtc's in-memory client cache) and
    stores it in talk-auth.json (mode 0600) for the next session.

Nothing here logs or returns a token; `redact()` is applied to every message
that originates from go2rtc or Ring before it is printed or sent anywhere.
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

TALK_SUFFIX = "_talk"
# Hard upper bound for one talk connection, enforced on the server as well as
# in the browser: a forgotten session keeps a Ring live session (and a battery
# doorbell's radio) up.
TALK_MAX_SECONDS = float(os.getenv("TALK_MAX_SECONDS", "300"))
# How long a talk connection may wait for go2rtc to answer its offer. go2rtc's
# Ring source blocks until Ring's WebRTC session is connected, which includes
# waking a battery doorbell.
TALK_CONNECT_TIMEOUT = float(os.getenv("TALK_CONNECT_TIMEOUT", "90"))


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
    state = load_state()
    found = []
    if state.get("token"):
        found.append(state["token"])
        try:
            found.append(decode_token(state["token"])[0])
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


def is_talk_stream(name: str) -> bool:
    return name.endswith(TALK_SUFFIX)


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
    names = _main().load_settings().get("camera_names") or {}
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
        "secure_hint": "Talking needs the dashboard to be opened over HTTPS.",
    }


# ── go2rtc API ────────────────────────────────────────────────────────────────


class TalkError(Exception):
    def __init__(self, message: str, auth_failed: bool = False):
        super().__init__(message)
        self.auth_failed = auth_failed


async def _go2rtc(method: str, path: str, params: dict) -> tuple[int, str]:
    """One request to go2rtc's API. A seam for the tests."""
    m = _main()
    resp = await m.http_client().request(method, f"{m.GO2RTC_URL}{path}", params=params, timeout=60)
    return resp.status_code, resp.text


_AUTH_FAILURE = re.compile(r"invalid_grant|status 40[13]|2FA required|refresh token", re.IGNORECASE)


async def discover(token: str) -> tuple[str, list[dict]]:
    """Ask go2rtc's Ring integration which cameras `token` sees.

    GET /api/ring?refresh_token=… (go2rtc internal/ring/ring.go apiRing) builds
    a client for the token — from go2rtc's cache when it has used that token
    recently — and answers with one source URL per camera. Those URLs carry
    the client's *current* refresh token, which is how a token rotated inside
    go2rtc is read back. Returns (current token, cameras).
    """
    try:
        status, text = await _go2rtc("GET", "/api/ring", {"refresh_token": token})
    except Exception as e:
        raise TalkError(f"go2rtc is not reachable: {e.__class__.__name__}")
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
    except Exception:
        raise TalkError(
            "go2rtc answered /api/ring with something unexpected. Is this go2rtc older than 1.9.13?"
        )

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
    status, _ = await _go2rtc("PATCH", "/api/streams", {"name": name, "src": src})
    return status < 300


async def _unregister(name: str) -> None:
    try:
        # Removes it from go2rtc's map; go2rtc's attempt to also drop it from
        # its read-only config fails harmlessly with 400.
        await _go2rtc("DELETE", "/api/streams", {"src": name})
    except Exception:
        pass


def _match_cameras(found: list[dict]) -> tuple[dict, list[str]]:
    """Ring cameras (as go2rtc sees them) → ring-mqtt device ids.

    ring-mqtt names cameras by Ring's `device_id` (the MAC-like id in its MQTT
    topics), and go2rtc's source URLs carry the same field, so this is a plain
    lookup. Cameras unknown to this dashboard are reported, not dropped
    silently.
    """
    m = _main()
    known = set(m.go2rtc_streams().values()) | set(m.device_states)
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
        print(f"Talk: enabling failed: {e}")
        raise HTTPException(502, str(e))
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
    print(
        f"Talk enabled for {len(matched)} camera(s)"
        + (f"; {len(unmatched)} Ring camera(s) not on this dashboard" if unmatched else "")
    )
    return {"success": True, "cameras": len(matched), "unmatched": unmatched}


def _mark(status: str, error: str | None) -> None:
    state = load_state()
    if not state:
        return
    state["status"], state["error"] = status, error
    save_state(state)


async def sync_token() -> None:
    """Store the token go2rtc rotated to during the last session(s)."""
    state = load_state()
    token = state.get("token")
    if not token:
        return
    try:
        current, found = await discover(token)
    except TalkError as e:
        print(f"Talk: could not read the Ring token back from go2rtc: {e}")
        if e.auth_failed:
            _mark("reauth", "Ring no longer accepts the talk sign-in. Enable talk again.")
        return
    state = load_state()
    if current != state.get("token"):
        state["token"] = current
        state["token_updated_at"] = time.time()
        print("Talk: stored the Ring token go2rtc rotated to")
    # The camera list may have changed since talk was enabled.
    if found:
        matched, unmatched = _match_cameras(found)
        if matched:
            state["cameras"], state["unmatched"] = matched, unmatched
    state["status"], state["error"] = "ok", None
    save_state(state)


# ── Session bookkeeping ───────────────────────────────────────────────────────


class _Sessions:
    """Talk connections on this event loop. All talk streams share the one
    token: they are registered with it while the first connection dials, and
    the rotated token is read back once the last connection has ended."""

    def __init__(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.active = 0
        self.registered: set[str] = set()
        # Held from registering a stream until go2rtc has answered the offer
        # (i.e. its Ring client exists and is cached). A second camera dialling
        # at the same moment would otherwise make go2rtc refresh the same
        # refresh token twice (pkg/ring/api.go:178-206 only reuses a client
        # once it has an access token).
        self.dial_lock = asyncio.Lock()
        self.end_lock = asyncio.Lock()


_sessions: _Sessions | None = None


def sessions() -> _Sessions:
    global _sessions
    if _sessions is None or _sessions.loop is not asyncio.get_running_loop():
        _sessions = _Sessions()
    return _sessions


# ── Routes ────────────────────────────────────────────────────────────────────


@router.get("/api/talk/status")
async def talk_status():
    return public_status()


@router.delete("/api/talk")
async def talk_disable():
    """Forget the talk sign-in. Ring still lists the device until it is
    removed in the Ring app (Control Center → Authorized Client Devices)."""
    s = sessions()
    for name in list(s.registered):
        await _unregister(name)
    s.registered.clear()
    try:
        auth_file().unlink()
    except FileNotFoundError:
        pass
    print("Talk disabled")
    return {"success": True}


async def _send_error(websocket: WebSocket, text: str) -> None:
    try:
        await websocket.send_text(json.dumps({"type": "error", "value": text}))
    except Exception:
        pass


@router.websocket("/ws/talk")
async def talk_proxy(websocket: WebSocket, src: str):
    """WebRTC signalling for one talk session, `src` being the camera's live
    stream name. Registers `<src>_talk` in go2rtc, relays the browser's offer,
    and cleans up (token read-back, stream removal) when the session ends."""
    m = _main()
    if not m.request_is_authorized(websocket.cookies):
        await websocket.close(code=1008)
        return
    await websocket.accept()

    device_id = m.go2rtc_streams().get(src)
    state = load_state()
    camera = (state.get("cameras") or {}).get(device_id or "")
    if not camera or not available(device_id):
        await _send_error(
            websocket, "Talk is not enabled for this camera. Enable it in Settings → Two-way talk."
        )
        await websocket.close()
        return

    s = sessions()
    name = f"{src}{TALK_SUFFIX}"
    host_header = websocket.headers.get("x-forwarded-host", "").split(",")[
        0
    ] or websocket.headers.get("host", "")
    s.active += 1
    dialing = False
    started = time.monotonic()
    try:
        # A cleanup in progress (token read-back, stream removal) finishes
        # first, so it cannot remove the stream this session is about to use.
        async with s.end_lock:
            pass
        await s.dial_lock.acquire()
        dialing = True
        # Re-read: a session that just ended may have stored a rotated token.
        token = load_state().get("token") or ""
        if name not in s.registered or s.active == 1:
            if not await _register(name, talk_source(device_id, camera["camera_id"], token)):
                await _send_error(
                    websocket, "go2rtc refused the talk stream. Is go2rtc 1.9.13 or newer running?"
                )
                return
            s.registered.add(name)
        print(f"Talk session started on {src}")

        upstream_url = f"{m.GO2RTC_WS}/api/ws?src={quote(name, safe='')}"
        async with ws_lib.connect(upstream_url) as upstream:

            async def to_upstream():
                try:
                    while True:
                        message = await websocket.receive()
                        if message["type"] == "websocket.disconnect":
                            break
                        if message.get("text") is not None:
                            await upstream.send(message["text"])
                except Exception:
                    pass

            async def to_client():
                nonlocal dialing
                try:
                    async for message in upstream:
                        if isinstance(message, bytes):
                            continue
                        text = redact(message, token)
                        await websocket.send_text(text)
                        if '"webrtc/answer"' in message or '"type":"error"' in message:
                            if dialing:
                                dialing = False
                                s.dial_lock.release()
                        if '"webrtc/answer"' in message:
                            for candidate in await asyncio.to_thread(
                                m.webrtc_candidates, host_header
                            ):
                                await websocket.send_text(
                                    json.dumps({"type": "webrtc/candidate", "value": candidate})
                                )
                        elif '"type":"error"' in message:
                            print(f"Talk on {src}: go2rtc reported {redact(message, token)[:300]}")
                            if _AUTH_FAILURE.search(message):
                                _mark(
                                    "reauth",
                                    "Ring no longer accepts the talk sign-in. Enable talk again.",
                                )
                except Exception:
                    pass

            async def dial_timeout():
                nonlocal dialing
                await asyncio.sleep(TALK_CONNECT_TIMEOUT)
                if dialing:
                    dialing = False
                    s.dial_lock.release()

            tasks = [asyncio.create_task(to_upstream()), asyncio.create_task(to_client())]
            watchdog = asyncio.create_task(dial_timeout())
            done, _ = await asyncio.wait(
                tasks, timeout=TALK_MAX_SECONDS, return_when=asyncio.FIRST_COMPLETED
            )
            if not done:
                await _send_error(websocket, "Talk session reached its time limit.")
            for task in [*tasks, watchdog]:
                task.cancel()
            await asyncio.gather(*tasks, watchdog, return_exceptions=True)
    except Exception as e:
        print(f"Talk proxy error ({src}): {redact(e)}")
        await _send_error(websocket, "Could not reach go2rtc for talking.")
    finally:
        if dialing:
            s.dial_lock.release()
        s.active -= 1
        print(f"Talk session on {src} ended after {time.monotonic() - started:.0f}s")
        if s.active == 0:
            await _end_all(s)
        try:
            await websocket.close()
        except Exception:
            pass


async def _end_all(s: _Sessions) -> None:
    """Last talker gone: keep go2rtc's rotated token, drop the streams."""
    async with s.end_lock:
        if s.active:
            return
        try:
            await sync_token()
        except Exception as e:
            print(f"Talk: token sync failed: {redact(e)}")
        for name in list(s.registered):
            if s.active:
                return
            await _unregister(name)
            s.registered.discard(name)
