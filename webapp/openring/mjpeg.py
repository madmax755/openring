"""The MJPEG fallback: ffmpeg transcodes of a camera's RTSP stream."""

from fastapi.responses import StreamingResponse
from openring import config, go2rtc

async def _get_device_id(stream_name: str) -> str | None:
    # go2rtc.yaml first: producers is empty unless the stream is already being
    # viewed, which is exactly when the MJPEG fallback is needed.
    device_id = go2rtc.go2rtc_streams().get(stream_name)
    if device_id:
        return device_id
    await go2rtc._query_go2rtc_streams(timeout=3)
    current = go2rtc._go2rtc_runtime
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


_mjpeg_viewers: dict[str, int] = {}  # stream name → running transcodes


def _mjpeg_acquire(stream_name: str) -> bool:
    if config.MJPEG_MAX_TOTAL and sum(_mjpeg_viewers.values()) >= config.MJPEG_MAX_TOTAL:
        return False
    if config.MJPEG_MAX_PER_STREAM and _mjpeg_viewers.get(stream_name, 0) >= config.MJPEG_MAX_PER_STREAM:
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
