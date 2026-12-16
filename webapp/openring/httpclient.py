"""The shared outbound HTTP client."""

import asyncio
import httpx

HTTP_TIMEOUT = 10


HTTP_CONNECT_TIMEOUT = 5


_http_client: tuple[asyncio.AbstractEventLoop, httpx.AsyncClient] | None = None


def http_client() -> httpx.AsyncClient:
    """The one HTTP client for go2rtc and notifications.

    A client per call meant building a TLS context (parsing the whole CA
    bundle) and a connection pool for every camera-list request and every
    notification — tens of milliseconds of pure CPU on the event loop each
    time on a Pi Zero, and no connection reuse towards go2rtc.

    It is bound to the loop it was created on; a different loop (only ever the
    case in tests) gets a fresh one.
    """
    global _http_client
    loop = asyncio.get_running_loop()
    if _http_client is None or _http_client[0] is not loop:
        _http_client = (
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
    return _http_client[1]


async def close_http_client() -> None:
    global _http_client
    if _http_client is not None:
        client, _http_client = _http_client[1], None
        try:
            await client.aclose()
        except Exception:
            pass
