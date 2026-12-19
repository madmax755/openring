"""WebRTC ICE candidates and optional TURN relay configuration for the browser."""

import base64
import contextlib
import hashlib
import hmac
import logging
import socket
import time
from dataclasses import dataclass

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from openring import config, httpclient

log = logging.getLogger(__name__)

DEFAULT_STUN_URLS: tuple[str, ...] = (
    "stun:stun.cloudflare.com:3478",
    "stun:stun.l.google.com:19302",
)


class IceServer(BaseModel):
    """One RTCIceServer entry returned to the browser."""

    urls: list[str]
    username: str | None = None
    credential: str | None = None


class IceServersResponse(BaseModel):
    """Response payload for GET /api/webrtc/ice-servers."""

    model_config = ConfigDict(populate_by_name=True)

    ice_servers: list[IceServer] = Field(alias="iceServers")


class _CloudflareIceServer(BaseModel):
    urls: str | list[str]
    username: str | None = None
    credential: str | None = None


class _CloudflareIceResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    ice_servers: list[_CloudflareIceServer] | _CloudflareIceServer = Field(alias="iceServers")


def _split_host(host_header: str) -> str:
    """'nas:8080' → 'nas', '[fe80::1]:8080' → 'fe80::1'."""
    host = host_header.strip()
    if host.startswith("["):
        return host[1:].split("]", 1)[0]
    if host.count(":") == 1:
        return host.split(":", 1)[0]
    return host


# The host the last viewer used, if it could not be turned into a candidate —
# surfaced by the preflight, because the log line alone left users with a
# player that quietly never used WebRTC.
@dataclass
class _State:
    unresolved_hosts: str | None = None
    cloudflare_cache: tuple[list[IceServer], float] | None = None


state = _State()


def clear_ice_cache() -> None:
    """Drop cached Cloudflare TURN credentials (used by tests)."""
    state.cloudflare_cache = None


def _turn_hmac_credentials(secret: str, ttl: int, now: float | None = None) -> tuple[str, str]:
    """Mint coturn REST API (use-auth-secret) time-limited credentials."""
    expiry = int((time.time() if now is None else now) + ttl)
    username = f"{expiry}:openring"
    digest = hmac.new(secret.encode(), username.encode(), hashlib.sha1).digest()
    credential = base64.b64encode(digest).decode("ascii")
    return username, credential


def _configured_turn_server() -> IceServer | None:
    urls = [u.strip() for u in config.WEBRTC_TURN_URLS.split(",") if u.strip()]
    if not urls:
        return None
    if config.WEBRTC_TURN_SECRET:
        username, credential = _turn_hmac_credentials(
            config.WEBRTC_TURN_SECRET, config.WEBRTC_TURN_TTL
        )
        return IceServer(urls=urls, username=username, credential=credential)
    return IceServer(
        urls=urls,
        username=config.WEBRTC_TURN_USERNAME or None,
        credential=config.WEBRTC_TURN_CREDENTIAL or None,
    )


async def _cloudflare_turn_servers() -> list[IceServer]:
    key_id = config.CLOUDFLARE_TURN_KEY_ID
    token = config.CLOUDFLARE_TURN_API_TOKEN
    if not key_id or not token:
        return []

    now = time.monotonic()
    cached = state.cloudflare_cache
    if cached is not None and now < cached[1]:
        return list(cached[0])

    url = f"https://rtc.live.cloudflare.com/v1/turn/keys/{key_id}/credentials/generate-ice-servers"
    try:
        response = await httpclient.http_client().post(
            url,
            headers={"Authorization": f"Bearer {token}"},
            json={"ttl": config.WEBRTC_TURN_TTL},
        )
        response.raise_for_status()
        parsed = _CloudflareIceResponse.model_validate(response.json())
    except (httpx.HTTPError, ValidationError, ValueError) as exc:
        log.warning("Cloudflare TURN credential request failed: %s", type(exc).__name__)
        return []

    raw_list = parsed.ice_servers if isinstance(parsed.ice_servers, list) else [parsed.ice_servers]
    servers: list[IceServer] = []
    for item in raw_list:
        urls = [item.urls] if isinstance(item.urls, str) else list(item.urls)
        if urls:
            servers.append(IceServer(urls=urls, username=item.username, credential=item.credential))
    if servers:
        state.cloudflare_cache = (servers, now + max(30.0, config.WEBRTC_TURN_TTL / 2))
    return servers


async def ice_servers() -> list[IceServer]:
    """STUN defaults plus any configured TURN relay servers."""
    servers: list[IceServer] = [IceServer(urls=list(DEFAULT_STUN_URLS))]
    configured = _configured_turn_server()
    if configured is not None:
        servers.append(configured)
    servers.extend(await _cloudflare_turn_servers())
    return servers


def _candidate_addresses(host: str) -> list[str] | None:
    """Addresses a browser could reach `host` on; None if it means nothing here."""
    with contextlib.suppress(OSError):  # raised for a name rather than an address
        socket.inet_pton(socket.AF_INET6 if ":" in host else socket.AF_INET, host)
        return [host]
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        return list(dict.fromkeys(str(i[4][0]) for i in infos))
    except OSError:
        # mDNS names do not resolve inside a container, but browsers resolve
        # .local candidates themselves.
        return [host] if host.endswith(".local") else None


def webrtc_candidates(host_header: str) -> list[str]:
    """ICE candidates pointing at go2rtc's published WebRTC port.

    go2rtc runs on a Docker bridge network and only knows its container IP and,
    via STUN, the public IP — neither of which a browser on the LAN can use. So
    WebRTC never connected: the player fell back to MSE, which macOS/Safari's
    hardware decoder rejects for Ring's H.264 after a second ("played briefly,
    then error"). The browser already told us how it reaches this machine, and
    the compose file publishes 8555 on that same machine.

    WEBRTC_CANDIDATE_HOST adds to that rather than replacing it: the same box
    is often reached under several addresses (LAN, VPN), and a candidate the
    browser cannot reach is simply ignored.
    """
    addresses: list[str] = []
    for host in (h.strip() for h in config.WEBRTC_CANDIDATE_HOST.split(",")):
        if host:
            found = _candidate_addresses(host)
            if found is None:
                log.warning("WebRTC: cannot resolve '%s' from WEBRTC_CANDIDATE_HOST", host)
            addresses += found or []

    browser_host = _split_host(host_header)
    if browser_host:
        found = _candidate_addresses(browser_host)
        addresses += found or []
        if found is None and not addresses:
            if state.unresolved_hosts != browser_host:  # once, not per viewer
                log.warning("WebRTC: cannot resolve '%s' — set WEBRTC_CANDIDATE_HOST", browser_host)
            state.unresolved_hosts = browser_host
        else:
            state.unresolved_hosts = None

    candidates = []
    for n, address in enumerate(dict.fromkeys(addresses)):
        candidates.append(
            f"candidate:ro{n}u 1 udp 2130706431 {address} {config.WEBRTC_PORT} typ host"
        )
        candidates.append(
            f"candidate:ro{n}t 1 tcp 1518280447 {address} {config.WEBRTC_PORT} "
            "typ host tcptype passive"
        )
    return candidates
