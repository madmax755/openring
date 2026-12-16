"""The shared outbound HTTP client."""

import asyncio
import contextlib
from dataclasses import dataclass

import httpx

HTTP_TIMEOUT = 10


HTTP_CONNECT_TIMEOUT = 5


@dataclass
class _State:
    # The shared client and the loop it was created on.
    client: tuple[asyncio.AbstractEventLoop, httpx.AsyncClient] | None = None


_state = _State()


def http_client() -> httpx.AsyncClient:
    """The one HTTP client for go2rtc and notifications.

    A client per call meant building a TLS context (parsing the whole CA
    bundle) and a connection pool for every camera-list request and every
    notification — tens of milliseconds of pure CPU on the event loop each
    time on a Pi Zero, and no connection reuse towards go2rtc.

    It is bound to the loop it was created on; a different loop (only ever the
    case in tests) gets a fresh one.
    """
    loop = asyncio.get_running_loop()
    current = _state.client
    if current is None or current[0] is not loop:
        current = _state.client = (
            loop,
            httpx.AsyncClient(
                # A host that is down should fail the connect quickly rather
                # than use up the whole allowance.
                timeout=httpx.Timeout(HTTP_TIMEOUT, connect=HTTP_CONNECT_TIMEOUT),
                limits=httpx.Limits(
                    max_connections=10, max_keepalive_connections=4, keepalive_expiry=60
                ),
            ),
        )
    return current[1]


async def close_http_client() -> None:
    if _state.client is not None:
        client, _state.client = _state.client[1], None
        with contextlib.suppress(Exception):
            await client.aclose()
