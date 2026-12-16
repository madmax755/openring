"""Live video: the go2rtc proxy, WebRTC signalling and MJPEG."""

import asyncio
import hashlib
import json
import re
import time
import websockets as ws_lib
from fastapi import HTTPException, Request, WebSocket
from fastapi.responses import Response
from urllib.parse import quote
from fastapi import APIRouter
from openring import config, go2rtc, httpclient, mjpeg, ring_mqtt, security, stream_holds, webrtc
from openring.routes import cameras as cameras_routes

router = APIRouter()

@router.get("/stream/{stream_name}")
async def stream_mjpeg(stream_name: str):
    device_id = await mjpeg._get_device_id(stream_name)
    if not device_id:
        raise HTTPException(404, f"No RTSP source found for stream '{stream_name}'")

    # Every viewer is its own software transcode. Past a handful the machine
    # stops serving anyone, so further ones are turned away instead.
    # Built before taking a slot: anything that raises between the acquire and
    # the MjpegResponse that releases it would hold the slot until a restart.
    command = mjpeg.mjpeg_command(ring_mqtt.rtsp_url(device_id))

    if not mjpeg._mjpeg_acquire(stream_name):
        raise HTTPException(
            503, "Too many MJPEG viewers — try again shortly", headers={"Retry-After": "5"}
        )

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
            resp = await httpclient.http_client().get(f"{config.GO2RTC_URL}/{path}")
        except Exception as e:
            if cached is None:
                raise HTTPException(502, f"go2rtc unreachable: {e}")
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
    if cameras_routes._etag_matches(request, etag):
        return Response(status_code=304, headers=headers)
    return Response(content=body, media_type=content_type, headers=headers)


@router.websocket("/ws/video")
async def video_proxy(websocket: WebSocket, src: str):
    if not security.request_is_authorized(websocket.cookies):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    host_header = websocket.headers.get("x-forwarded-host", "").split(",")[
        0
    ] or websocket.headers.get("host", "")
    # Encoded: a raw "&" or "#" in src would inject extra upstream parameters.
    upstream_url = f"{config.GO2RTC_WS}/api/ws?src={quote(src, safe='')}"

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
    device_id = go2rtc.go2rtc_streams().get(src)
    shared = stream_holds.join_hold(device_id) if device_id else None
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
                                webrtc.webrtc_candidates, host_header
                            ):
                                await websocket.send_text(
                                    json.dumps({"type": "webrtc/candidate", "value": candidate})
                                )
                except Exception:
                    pass

            # Whichever side ends first ends the session. gather() waited for
            # both: once WebRTC is up go2rtc sends nothing more over this
            # socket, so after the browser left, to_client() blocked forever,
            # the go2rtc consumer stayed open and so did the Ring livestream —
            # draining the doorbell's battery with nobody watching.
            tasks = [asyncio.create_task(to_upstream()), asyncio.create_task(to_client())]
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
