"""Waking cameras and keeping their streams up while someone watches."""

import asyncio
import base64
import contextlib
import logging
import time
from urllib.parse import unquote, urlsplit

from openring import config, ring_mqtt

log = logging.getLogger(__name__)

# device_id → ring-mqtt's live stream state: inactive/activating/active/failed.
# Lets the player show how far a slow stream start has got.
stream_statuses: dict[str, str] = {}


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
    RETRY_BACKOFF = 1.0
    RETRY_BACKOFF_MAX = 5.0

    def __init__(self, device_id: str) -> None:
        self.device_id = device_id
        self._writer: asyncio.StreamWriter | None = None
        self._tasks: list[asyncio.Task] = []

    def _request(self, method: str, url: str, cseq: int, auth: str) -> bytes:
        extra = "Accept: application/sdp\r\n" if method == "DESCRIBE" else ""
        return (
            f"{method} {url} RTSP/1.0\r\nCSeq: {cseq}\r\n"
            f"User-Agent: {config.USER_AGENT}\r\n{extra}{auth}\r\n"
        ).encode()

    async def open(self) -> bool:
        """True once the camera's stream is up; False if it could not be woken."""
        parts = urlsplit(ring_mqtt.rtsp_url(self.device_id))
        host, port = parts.hostname or config.RTSP_HOST, parts.port or 554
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
        deadline = started + config.STREAM_WAKE_TIMEOUT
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
                log.warning("Stream wake-up for %s failed%s: %s", self.device_id, tries, problem)
                return False
            if problem != reported:
                # Once per distinct reason, not once per attempt.
                log.info("Stream wake-up for %s: %s — retrying", self.device_id, problem)
                reported = problem
            await asyncio.sleep(delay)

        log.info(
            "%s",
            f"Camera {self.device_id} awake after {time.monotonic() - started:.1f}s"
            + (f" ({attempt + 1} attempts)" if attempt else ""),
        )
        self._tasks = [
            asyncio.create_task(self._drain(reader)),
            asyncio.create_task(self._keepalive(url, auth)),
        ]
        return True

    async def _describe(
        self, host: str, port: int, url: str, auth: str, deadline: float
    ) -> tuple[asyncio.StreamReader | None, str, bool]:
        """One DESCRIBE on a fresh connection.

        Returns (reader, "", False) once the stream is up, otherwise
        (None, what went wrong, whether trying again could help).
        """
        try:
            reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(host, port), max(0.1, min(5, deadline - time.monotonic()))
            )
        except (OSError, TimeoutError, ValueError) as e:
            # ring-mqtt itself is not there; waiting will not change that, and
            # failing fast lets go2rtc report the error to the player.
            return None, f"cannot connect: {e!r}", False
        try:
            self._writer.write(self._request("DESCRIBE", url, 1, auth))
            await self._writer.drain()
            status = await asyncio.wait_for(
                reader.readline(), max(0.1, deadline - time.monotonic())
            )
        except TimeoutError:
            return None, f"no answer within {config.STREAM_WAKE_TIMEOUT:.0f}s", False
        except (OSError, ValueError, EOFError) as e:
            # Reset, or (ValueError) an answer line beyond the reader's limit.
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
        # A connection error simply ends it; is_open notices.
        with contextlib.suppress(OSError):
            while await reader.read(65536):
                pass

    async def _keepalive(self, url: str, auth: str) -> None:
        cseq = 2
        # A connection error simply ends it; is_open notices.
        with contextlib.suppress(OSError):
            while self._writer is not None:
                await asyncio.sleep(self.KEEPALIVE_INTERVAL)
                writer = self._writer
                if writer is None:
                    break
                writer.write(self._request("OPTIONS", url, cseq, auth))
                await writer.drain()
                cseq += 1

    @property
    def is_open(self) -> bool:
        """Still holding the stream: ring-mqtt has not closed the connection."""
        return (
            self._writer is not None
            and bool(self._tasks)
            and not any(t.done() for t in self._tasks)
        )

    def close(self) -> None:
        for task in self._tasks:
            task.cancel()
        self._tasks = []
        if self._writer is not None:
            with contextlib.suppress(Exception):
                self._writer.close()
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

    def __init__(self, device_id: str) -> None:
        self.device_id = device_id
        self.viewers = 0
        self.loop = asyncio.get_running_loop()
        self._hold: RtspHold | None = None
        self._wake: asyncio.Task | None = None
        self._expiry: asyncio.TimerHandle | None = None

    @property
    def alive(self) -> bool:
        """Waking, or awake and still connected."""
        wake = self._wake
        if wake is None:
            return False
        if not wake.done():
            return True
        return (
            not wake.cancelled()
            and wake.exception() is None
            and wake.result() is True
            and self._hold is not None
            and self._hold.is_open
        )

    def join(self) -> None:
        self.viewers += 1
        if self._expiry is not None:
            self._expiry.cancel()
            self._expiry = None
        if not self.alive:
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
        if config.STREAM_LINGER_SECONDS <= 0 or not self.alive:
            self.close()
            return
        self._expiry = self.loop.call_later(config.STREAM_LINGER_SECONDS, self._expire)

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
        if holds.get(self.device_id) is self:
            del holds[self.device_id]


holds: dict[str, SharedHold] = {}  # device_id → its shared hold


def join_hold(device_id: str) -> SharedHold:
    shared = holds.get(device_id)
    if shared is None or shared.loop is not asyncio.get_running_loop():
        # (A hold from another loop only ever exists in tests.)
        shared = holds[device_id] = SharedHold(device_id)
    shared.join()
    return shared


def close_all_holds() -> None:
    """End every camera stream we keep up, lingering or not."""
    for shared in list(holds.values()):
        shared.close()
