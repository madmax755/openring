"""Settings read from the environment once, at start-up."""

import json
import logging
import os
from pathlib import Path

log = logging.getLogger(__name__)

RING_MQTT_CONFIG = Path(os.getenv("RING_MQTT_CONFIG", "/ring-mqtt-data/config.json"))


# ring-mqtt keeps the Ring refresh token in its state file, not in config.json.
RING_MQTT_STATE = Path(
    os.getenv("RING_MQTT_STATE", str(RING_MQTT_CONFIG.parent / "ring-state.json"))
)


SETTINGS_FILE = Path(os.getenv("SETTINGS_FILE", "/app/data/settings.json"))


GO2RTC_URL = os.getenv("GO2RTC_URL", "http://go2rtc:1984")


GO2RTC_WS = os.getenv("GO2RTC_WS_URL", "ws://go2rtc:1984")


GO2RTC_CONFIG = Path(os.getenv("GO2RTC_CONFIG", "/config/go2rtc.yaml"))


MQTT_HOST = os.getenv("MQTT_HOST", "mosquitto")


MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))


RTSP_HOST = os.getenv("RTSP_HOST", "ring-mqtt")


RTSP_PORT = os.getenv("RTSP_PORT", "8554")


# ring-mqtt's own web UI. Unlike RTSP it is up before a Ring token exists, which
# is exactly the state the setup wizard runs in.
RING_MQTT_UI_PORT = os.getenv("RING_MQTT_UI_PORT", "55123")


# How go2rtc reaches ring-mqtt's RTSP server. go2rtc always runs in Docker, so
# this stays a service name even when the backend itself runs on the host for
# development and needs RTSP_HOST=localhost for its own ffmpeg pulls.
GO2RTC_RTSP_HOST = os.getenv("GO2RTC_RTSP_HOST", "ring-mqtt")


# ring-mqtt's internal RTSP server runs without authentication unless
# livestream_user/livestream_pass are set in its own config.json. These env vars
# are only a fallback for hand-configured setups — see _rtsp_credentials().
RTSP_USER = os.getenv("RTSP_USER", "")


RTSP_PASS = os.getenv("RTSP_PASS", "")


VIDEO_PATH = Path(os.getenv("VIDEO_PATH", "/videos"))


# go2rtc's WebRTC media port as published on the Docker host (docker-compose.yml).
WEBRTC_PORT = int(os.getenv("WEBRTC_PORT", "8555"))


# Address browsers use to reach that port. Blank = the host the browser used to
# reach this app, which is the same machine in the standard compose setup. Set
# it when the app sits behind a reverse proxy on another host, or when browsers
# use a name this container cannot resolve (Tailscale MagicDNS, /etc/hosts).
# Several comma-separated hosts or IPs are allowed: a browser simply ignores the
# candidates it cannot reach.
WEBRTC_CANDIDATE_HOST = os.getenv("WEBRTC_CANDIDATE_HOST", "").strip()


# Optional TURN relay(s) for browsers that cannot reach port 8555 directly
# (e.g. iCloud Private Relay, symmetric mobile NAT, strict firewalls). WebRTC
# only uses TURN when direct host/srflx candidates fail.
WEBRTC_TURN_URLS = os.getenv("WEBRTC_TURN_URLS", "").strip()
WEBRTC_TURN_SECRET = os.getenv("WEBRTC_TURN_SECRET", "").strip()
WEBRTC_TURN_USERNAME = os.getenv("WEBRTC_TURN_USERNAME", "").strip()
WEBRTC_TURN_CREDENTIAL = os.getenv("WEBRTC_TURN_CREDENTIAL", "").strip()

# Optional Cloudflare Calls TURN API credentials (short-lived relays on 443/3478).
CLOUDFLARE_TURN_KEY_ID = os.getenv("CLOUDFLARE_TURN_KEY_ID", "").strip()
CLOUDFLARE_TURN_API_TOKEN = os.getenv("CLOUDFLARE_TURN_API_TOKEN", "").strip()


def _env_int(name: str, default: int, low: int, high: int) -> int:
    """An integer tuning knob; a typo falls back to the default instead of
    taking the whole app down at import time."""
    try:
        return max(low, min(high, int(os.getenv(name, "") or default)))
    except ValueError:
        log.warning("Ignoring %s: not a number", name)
        return default


WEBRTC_TURN_TTL = _env_int("WEBRTC_TURN_TTL", 3600, 60, 86400)


# One event per doorbell visit (visits.py): anything on the same camera within
# this many seconds of an event's start joins it. 60 s is the default clip
# length, so the visit's first clip covers the same span; long enough for the
# walk up plus a second press, short enough that the next visitor a few
# minutes later is a new event. 0 switches merging off.
EVENT_MERGE_WINDOW = _env_int("EVENT_MERGE_WINDOW", 60, 0, 3600)


# webapp/: version.txt sits here in the image, frontend/ in a checkout.
WEBAPP_DIR = Path(__file__).resolve().parents[1]


def _app_version(base: Path = WEBAPP_DIR) -> str:
    """One version for the UI, the image and the Ring User-Agent.

    Written into the image from the frontend's package.json at build time; the
    env var is an escape hatch and "dev" covers running straight from a checkout.
    """
    if env := os.getenv("APP_VERSION"):
        return env.strip()
    try:  # written into the image at build time
        return (base / "version.txt").read_text().strip() or "dev"
    except OSError:
        pass
    try:  # running from a checkout
        return json.loads((base / "frontend" / "package.json").read_text())["version"]
    except OSError, ValueError, KeyError, TypeError:  # missing, not JSON, or no version
        return "dev"


APP_VERSION = _app_version()


USER_AGENT = f"ring-off/{APP_VERSION}"


EVENTS_FILE = Path(os.getenv("EVENTS_FILE", str(SETTINGS_FILE.parent / "events.json")))


SNAPSHOT_DIR = Path(os.getenv("SNAPSHOT_DIR", str(SETTINGS_FILE.parent / "snapshots")))


SESSIONS_FILE = Path(os.getenv("SESSIONS_FILE", str(SETTINGS_FILE.parent / "sessions.json")))


THUMB_DIR = Path(os.getenv("THUMB_DIR", str(SETTINGS_FILE.parent / "thumbnails")))


SECRET_FILE = Path(os.getenv("SECRET_FILE", str(SETTINGS_FILE.parent / "secret.key")))


VAPID_FILE = Path(os.getenv("VAPID_FILE", str(SETTINGS_FILE.parent / "vapid.json")))


PUSH_FILE = Path(os.getenv("PUSH_FILE", str(SETTINGS_FILE.parent / "push_subscriptions.json")))


# Named doorbell replies recorded in the dashboard and played from the live view.
REPLIES_DIR = Path(os.getenv("REPLIES_DIR", str(SETTINGS_FILE.parent / "replies")))


# How long a viewer may wait for a camera to wake up. Battery doorbells were
# measured at up to ~26 s from request to first frame.
STREAM_WAKE_TIMEOUT = float(os.getenv("STREAM_WAKE_TIMEOUT", "60"))


# How long a camera's stream is kept up after its last viewer leaves. Starting
# one costs ~16 s on a Pi (Ring ticket, worker, ffmpeg, Ring WebRTC); reopening
# a card, reloading the page or switching player within this window is then
# instant. 0 stops the stream as soon as nobody watches.
try:
    STREAM_LINGER_SECONDS = max(0.0, float(os.getenv("STREAM_LINGER_SECONDS", "") or 20))
except ValueError:
    log.warning("Ignoring STREAM_LINGER_SECONDS: not a number")
    STREAM_LINGER_SECONDS = 20.0


# Built by the Docker image at /app/static. Absent when running the backend
# directly for development, where vite serves the frontend on :5173 and proxies
# the API here — mounting unconditionally would crash startup.
STATIC_DIR = Path(os.getenv("STATIC_DIR", "static"))
