"""ring-mqtt's files: its config, the Ring token, and RTSP URLs for its streams."""

import contextlib
import hashlib
import json
import secrets
from typing import Any
from urllib.parse import quote

from openring import config


def load_ring_config() -> dict[str, Any]:
    # ring-mqtt rewrites this file at startup; a read in that window used to
    # raise out of every caller (and leaked an MJPEG slot, see stream_mjpeg).
    with contextlib.suppress(OSError, ValueError):
        if config.RING_MQTT_CONFIG.exists():
            data = json.loads(config.RING_MQTT_CONFIG.read_text())
            return data if isinstance(data, dict) else {}
    return {}


def load_ring_state() -> dict[str, Any]:
    if config.RING_MQTT_STATE.exists():
        with contextlib.suppress(OSError, ValueError):
            return json.loads(config.RING_MQTT_STATE.read_text())
    return {}


def ring_token_present() -> bool:
    """True once ring-mqtt has a refresh token it will actually use."""
    return bool(
        load_ring_state().get("ring_token")
        # Fallback for older ring-mqtt versions that read config.json.
        or load_ring_config().get("ring_token")
    )


def save_ring_token(refresh_token: str) -> None:
    """Persist the Ring refresh token where ring-mqtt actually reads it.

    ring-mqtt loads the token from ring-state.json (lib/state.js → lib/ring.js),
    not from config.json. Writing it to config.json leaves ring-mqtt
    unauthenticated while the dashboard believes setup succeeded — the login
    appears to work and no cameras ever appear.
    """
    state = load_ring_state()
    state["ring_token"] = refresh_token
    # ring-mqtt regenerates these if absent, but writing a complete file keeps
    # its own schema intact.
    state.setdefault("systemId", hashlib.sha256(secrets.token_bytes(32)).hexdigest())
    state.setdefault("devices", {})
    # In Docker this is a bind mount and always exists; outside it may not.
    config.RING_MQTT_STATE.parent.mkdir(parents=True, exist_ok=True)
    config.RING_MQTT_STATE.write_text(json.dumps(state))


def _rtsp_credentials() -> tuple[str, str]:
    """Credentials for ring-mqtt's internal RTSP server.

    ring-mqtt owns these: it stores them as livestream_user/livestream_pass in
    its own config.json, and runs the RTSP server without authentication when
    they are unset. RTSP_USER/RTSP_PASS remain only as a fallback for setups
    that configure ring-mqtt by hand. They are NOT the Ring account login.
    """
    cfg = load_ring_config()
    user = cfg.get("livestream_user") or config.RTSP_USER
    passwd = cfg.get("livestream_pass") or config.RTSP_PASS
    return user, passwd


def rtsp_url(device_id: str, host: str | None = None) -> str:
    """Build the RTSP URL for a device, percent-encoding the credentials.

    `host` defaults to RTSP_HOST (how this process reaches ring-mqtt). Pass
    GO2RTC_RTSP_HOST for URLs written into go2rtc.yaml, which are resolved
    inside the go2rtc container rather than here.

    Encoding matters: an unescaped '@' (as in an email address) or ':' in the
    userinfo produces a URL that ffmpeg and go2rtc cannot parse at all.
    """
    user, passwd = _rtsp_credentials()
    userinfo = f"{quote(user, safe='')}:{quote(passwd, safe='')}@" if user or passwd else ""
    return f"rtsp://{userinfo}{host or config.RTSP_HOST}:{config.RTSP_PORT}/{device_id}_live"
