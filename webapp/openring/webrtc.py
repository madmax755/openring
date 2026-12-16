"""WebRTC ICE candidates for the browser."""

import contextlib
import logging
import socket
from dataclasses import dataclass

from openring import config

log = logging.getLogger(__name__)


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


state = _State()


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
