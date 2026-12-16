"""Live video: the go2rtc proxy, WebRTC signalling and MJPEG."""

import asyncio
import contextlib
import hashlib
import json
import logging
import re
import time
from collections.abc import AsyncIterator
from typing import cast
from urllib.parse import quote

import httpx
import websockets as ws_lib
from fastapi import HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import Response
from starlette.types import Message

from openring import (
    config,
    go2rtc,
    httpclient,
    mjpeg,
    ring_mqtt,
    routing,
    security,
    stream_holds,
    webrtc,
)
from openring.routes import cameras as cameras_routes

log = logging.getLogger(__name__)

router = routing.router()


@router.get("/stream/{stream_name}")
async def stream_mjpeg(stream_name: str) -> mjpeg.MjpegResponse:
    device_id = await mjpeg.get_device_id(stream_name)
    if not device_id:
        raise HTTPException(404, f"No RTSP source found for stream '{stream_name}'")

    # Every viewer is its own software transcode. Past a handful the machine
    # stops serving anyone, so further ones are turned away instead.
    # Built before taking a slot: anything that raises between the acquire and
    # the MjpegResponse that releases it would hold the slot until a restart.
    command = mjpeg.mjpeg_command(ring_mqtt.rtsp_url(device_id))

    if not mjpeg.acquire(stream_name):
        raise HTTPException(
            503, "Too many MJPEG viewers — try again shortly", headers={"Retry-After": "5"}
        )

    async def generate() -> AsyncIterator[bytes]:
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout = cast("asyncio.StreamReader", proc.stdout)  # stdout=PIPE
        try:
            while True:
                # Whole frames where possible: 4 KB reads meant a dozen or
                # more wake-ups and ASGI messages per JPEG.
                chunk = await stdout.read(65536)
                if not chunk:
                    break
                yield chunk
        finally:
            with contextlib.suppress(Exception):
                proc.kill()
            await proc.wait()

    return mjpeg.MjpegResponse(
        generate(),
        media_type="multipart/x-mixed-replace; boundary=ffmpeg",
        headers={"Cache-Control": "no-store"},
        stream_name=stream_name,
    )


# go2rtc's player script changes only when go2rtc is updated, yet every page
# load fetched it from go2rtc again and the browser was told nothing about
# caching it.
SCRIPT_CACHE_TTL = 300  # seconds before go2rtc is asked again


SCRIPT_CACHE_ENTRIES = 8


SCRIPT_CACHE_BYTES = 1024 * 1024


# path → (monotonic fetch time, body, content type, etag)
_script_cache: dict[str, tuple[float, bytes, str, str]] = {}


@router.get("/proxy/go2rtc/{path:path}")
async def proxy_go2rtc(request: Request, path: str) -> Response:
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
            resp = await httpclient.http_client().get(f"{config.GO2RTC_URL}/{path}")
        except (httpx.HTTPError, OSError) as e:
            if cached is None:
                raise HTTPException(502, f"go2rtc unreachable: {e}") from e
            # Stale beats broken: the script is what starts the live view.
        else:
            if resp.status_code != 200:
                return Response(
                    content=resp.content,
                    status_code=resp.status_code,
                    media_type=resp.headers.get("content-type"),
                )
            body = resp.content
            cached = (
                time.monotonic(),
                body,
                resp.headers.get("content-type", "text/javascript"),
                f'"{hashlib.blake2s(body, digest_size=12).hexdigest()}"',
            )
            if len(body) <= SCRIPT_CACHE_BYTES and (
                path in _script_cache or len(_script_cache) < SCRIPT_CACHE_ENTRIES
            ):
                _script_cache[path] = cached

    _, body, content_type, etag = cached
    headers = {"ETag": etag, "Cache-Control": "private, max-age=3600"}
    if cameras_routes.etag_matches(request, etag):
        return Response(status_code=304, headers=headers)
    return Response(content=body, media_type=content_type, headers=headers)


# How a relayed WebSocket ends: the browser left (Starlette raises
# WebSocketDisconnect, or RuntimeError once the socket is closed, and the
# server may raise OSError) or go2rtc closed its end.
_CLOSED = (WebSocketDisconnect, RuntimeError, OSError, ws_lib.ConnectionClosed)


# What connecting to go2rtc's WebSocket fails with: refused, timed out, or
# not answered as a WebSocket.
_UPSTREAM_ERRORS = (OSError, TimeoutError, ws_lib.WebSocketException)


def _host_header(websocket: WebSocket) -> str:
    forwarded = websocket.headers.get("x-forwarded-host", "").split(",")[0]
    return forwarded or websocket.headers.get("host", "")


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


async def _to_upstream(
    inbox: asyncio.Queue[Message | None], upstream: ws_lib.ClientConnection
) -> None:
    # go2rtc's signaling is JSON *text* frames. Forward whatever
    # frame type actually arrives — iter_bytes() used to raise on
    # text and silently drop the browser's WebRTC offer.
    with contextlib.suppress(*_CLOSED):
        while (message := await inbox.get()) is not None:
            if message.get("text") is not None:
                await upstream.send(message["text"])
            elif message.get("bytes") is not None:
                await upstream.send(message["bytes"])


async def _to_client(
    websocket: WebSocket, upstream: ws_lib.ClientConnection, host_header: str
) -> None:
    with contextlib.suppress(*_CLOSED):
        async for message in upstream:
            if isinstance(message, bytes):
                await websocket.send_bytes(message)
                continue
            await websocket.send_text(message)
            # Candidates are only accepted once the answer is set,
            # so they follow it directly.
            if '"webrtc/answer"' in message:
                for candidate in await asyncio.to_thread(webrtc.webrtc_candidates, host_header):
                    await websocket.send_text(
                        json.dumps({"type": "webrtc/candidate", "value": candidate})
                    )


async def _relay(
    websocket: WebSocket,
    src: str,
    inbox: asyncio.Queue[Message | None],
    upstream: ws_lib.ClientConnection,
) -> None:
    # Whichever side ends first ends the session. gather() waited for
    # both: once WebRTC is up go2rtc sends nothing more over this
    # socket, so after the browser left, to_client() blocked forever,
    # the go2rtc consumer stayed open and so did the Ring livestream —
    # draining the doorbell's battery with nobody watching.
    tasks = [
        asyncio.create_task(_to_upstream(inbox, upstream)),
        asyncio.create_task(_to_client(websocket, upstream, _host_header(websocket))),
    ]
    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for task in tasks:
        task.cancel()
    for result in await asyncio.gather(*tasks, return_exceptions=True):
        if isinstance(result, Exception):
            log.warning("Video relay on %s failed: %r", src, result)


async def _woke_before_leaving(
    shared: stream_holds.SharedHold, reader_task: asyncio.Task[None]
) -> bool:
    """Wait for the camera to wake; False if the viewer left first."""
    waking = asyncio.create_task(shared.ready())
    await asyncio.wait({waking, reader_task}, return_when=asyncio.FIRST_COMPLETED)
    if waking.done():
        # Awake, or not within the limit: either way go2rtc is asked, which
        # reports an error to the player instead of leaving it waiting silently.
        return True
    # The viewer left before the camera woke. Stop waiting; the
    # wake-up itself carries on through the linger period (see
    # SharedHold) in case they are back in a moment.
    waking.cancel()
    await asyncio.gather(waking, return_exceptions=True)
    return False


@router.websocket("/ws/video")
async def video_proxy(websocket: WebSocket, src: str) -> None:
    if not security.request_is_authorized(websocket.cookies):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    # Encoded: a raw "&" or "#" in src would inject extra upstream parameters.
    upstream_url = f"{config.GO2RTC_WS}/api/ws?src={quote(src, safe='')}"

    # The browser's messages are queued, not forwarded directly: its offer
    # arrives at once, but go2rtc may only be asked once the camera is awake.
    # Reading continuously also notices a viewer who leaves while waiting.
    inbox: asyncio.Queue[Message | None] = asyncio.Queue()
    reader_task = asyncio.create_task(_read_client(websocket, inbox))
    device_id = go2rtc.go2rtc_streams().get(src)
    shared = stream_holds.join_hold(device_id) if device_id else None
    try:
        if shared is not None and not await _woke_before_leaving(shared, reader_task):
            return
        async with ws_lib.connect(upstream_url) as upstream:
            await _relay(websocket, src, inbox, upstream)
    except _UPSTREAM_ERRORS as e:
        log.warning("Video proxy error (%s): %s", src, e)
    finally:
        reader_task.cancel()
        if shared is not None:
            shared.leave()
        with contextlib.suppress(Exception):
            await websocket.close()
