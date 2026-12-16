"""The MJPEG fallback: ffmpeg transcodes of a camera's RTSP stream."""

import asyncio
import contextlib
from collections.abc import Mapping

from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask
from starlette.responses import ContentStream
from starlette.types import Receive, Scope, Send

from openring import config, go2rtc


async def get_device_id(stream_name: str) -> str | None:
    # go2rtc.yaml first: producers is empty unless the stream is already being
    # viewed, which is exactly when the MJPEG fallback is needed.
    device_id = go2rtc.go2rtc_streams().get(stream_name)
    if device_id:
        return device_id
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(3):
            await go2rtc.query_streams()
    current = go2rtc.state.runtime_cache
    return current[1].get(stream_name) if current else None


def mjpeg_command(src: str) -> list[str]:
    """ffmpeg arguments for the MJPEG fallback.

    Decoding cannot be avoided, but everything after it can be made cheap:
    frames are dropped to MJPEG_FPS *before* scaling and JPEG encoding, and
    scaled down to MJPEG_HEIGHT (never up) with the fastest scaler. The
    previous full-resolution 15 fps at quality 5 pinned a Pi Zero's CPU for a
    single viewer and starved the rest of the stack.
    """
    filters = [f"fps={config.MJPEG_FPS}"]
    if config.MJPEG_HEIGHT:
        # -2 keeps the aspect ratio with an even width.
        filters.append(f"scale=-2:'min({config.MJPEG_HEIGHT},ih)':flags=fast_bilinear")
    return [
        "ffmpeg",
        "-loglevel",
        "error",
        "-rtsp_transport",
        "tcp",
        # Socket timeout, which also bounds the wait for DESCRIBE: a
        # waking battery camera needs well over 20 s.
        "-timeout",
        str(int(config.STREAM_WAKE_TIMEOUT * 1_000_000)),
        "-i",
        src,
        "-an",
        "-vf",
        ",".join(filters),
        "-f",
        "mpjpeg",
        "-q:v",
        str(config.MJPEG_QUALITY),
        "pipe:1",
    ]


viewers: dict[str, int] = {}  # stream name → running transcodes


def acquire(stream_name: str) -> bool:
    if config.MJPEG_MAX_TOTAL and sum(viewers.values()) >= config.MJPEG_MAX_TOTAL:
        return False
    if config.MJPEG_MAX_PER_STREAM and viewers.get(stream_name, 0) >= config.MJPEG_MAX_PER_STREAM:
        return False
    viewers[stream_name] = viewers.get(stream_name, 0) + 1
    return True


def release(stream_name: str) -> None:
    left = viewers.get(stream_name, 0) - 1
    if left > 0:
        viewers[stream_name] = left
    else:
        viewers.pop(stream_name, None)


class MjpegResponse(StreamingResponse):
    """Gives its transcode slot back however the response ends.

    Releasing in the generator's `finally` is not enough: a client that
    disconnects before the first chunk is requested never starts the
    generator, and the slot would stay taken until the next restart.
    """

    def __init__(
        self,
        content: ContentStream,
        status_code: int = 200,
        headers: Mapping[str, str] | None = None,
        media_type: str | None = None,
        background: BackgroundTask | None = None,
        *,
        stream_name: str,
    ) -> None:
        super().__init__(content, status_code, headers, media_type, background)
        self.stream_name = stream_name

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            release(self.stream_name)
