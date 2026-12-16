"""Dashboard password, sessions, login throttling and the auth middleware."""

import asyncio
import hashlib
import json
import logging
import threading
import time
from collections.abc import Mapping

import bcrypt
from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Receive, Scope, Send

from openring import config, settings_store, storage

log = logging.getLogger(__name__)

# sha256(session token) → expiry (unix seconds). Keyed by the hash so the same
# dict can be written to disk and restored without ever storing a usable token.
app_sessions: dict[str, float] = {}


login_attempts: dict[str, list[float]] = {}  # client ip → recent failure times


_UNPROTECTED_PATHS = {"/api/app/status", "/api/app/login", "/api/status", "/api/setup/state"}


_PROTECTED_PREFIXES = ("/api/", "/ws/", "/stream/", "/recordings/", "/proxy/")


# Fetched without cookies — by a phone rendering a notification image — so the
# handlers there check a signature instead of a session.
_PUBLIC_PREFIXES = ("/public/",)


def request_is_authorized(cookies: Mapping[str, str]) -> bool:
    """Shared by the HTTP middleware and the WebSocket endpoints.

    The middleware only handles `http` scopes, so the WebSocket routes check
    for themselves — they need to close with a policy code after the handshake
    rather than answer 401.
    """
    if not settings_store.load_settings().get("app_password_hash"):
        return True
    return session_is_valid(cookies.get("ring_session", ""))


class AuthMiddleware:
    """Refuses protected paths without a session.

    A plain ASGI callable rather than Starlette's BaseHTTPMiddleware: that one
    runs every request through an extra task and memory stream and re-wraps
    each body chunk, which is measurable per MJPEG frame and mp4 chunk on a
    Pi, and it hides client disconnects from streaming responses.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            # Routing matches with root_path removed; so must this check, or a
            # --root-path deployment would expose /<root>/api/... unauthenticated.
            path = scope["path"]
            root = scope.get("root_path") or ""
            if root and path.startswith(root):
                path = path[len(root) :] or "/"
            # Anything outside the protected prefixes is the static frontend,
            # which must load for the React app to render the login screen.
            if (
                path.startswith(_PROTECTED_PREFIXES)
                and not path.startswith(_PUBLIC_PREFIXES)
                and path not in _UNPROTECTED_PATHS
                and not request_is_authorized(HTTPConnection(scope).cookies)
            ):
                response = JSONResponse({"detail": "Not authenticated"}, status_code=401)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


# The wizard asks for the same minimum. Existing shorter passwords keep working;
# this only applies when one is set or changed.
MIN_PASSWORD_LENGTH = 8


SESSION_TTL = 86400 * 30  # matches the cookie lifetime


LOGIN_WINDOW = 300  # seconds a failed attempt is remembered


LOGIN_MAX_TRIES = 10  # failures per window before locking out


def session_key(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def prune_sessions() -> None:
    now = time.time()
    for key, expiry in list(app_sessions.items()):
        if expiry <= now:
            del app_sessions[key]


def session_is_valid(token: str) -> bool:
    if not token:
        return False
    # Looks at this one session only. Sweeping the whole table here meant a
    # full copy of it for every HTTP request; login does the sweeping.
    key = session_key(token)
    expiry = app_sessions.get(key)
    if expiry is None:
        return False
    if expiry <= time.time():
        app_sessions.pop(key, None)
        return False
    return True


def load_sessions() -> None:
    """Restore logins from disk, so a restart or update does not sign every
    browser out. Only token hashes are stored: the file cannot be replayed as
    a cookie by anyone who can read the data directory or a backup of it."""
    try:
        stored = json.loads(config.SESSIONS_FILE.read_text())
    except (OSError, ValueError):  # none yet, or not JSON
        return
    if not isinstance(stored, dict) or not isinstance(stored.get("sessions"), dict):
        return
    # Resetting the password by editing settings.json and restarting used to
    # sign everyone out, since sessions lived only in memory. Keep that true.
    if stored.get("password") != _password_fingerprint():
        log.info("App password changed since the last run — sessions discarded")
        return
    now = time.time()
    app_sessions.clear()
    app_sessions.update(
        {
            key: float(expiry)
            for key, expiry in stored["sessions"].items()
            if isinstance(key, str) and isinstance(expiry, (int, float)) and expiry > now
        }
    )
    if app_sessions:
        log.info("Restored %s sessions", len(app_sessions))


_sessions_save_lock = threading.Lock()


def _password_fingerprint() -> str:
    pw_hash = settings_store.load_settings().get("app_password_hash") or ""
    return hashlib.sha256(pw_hash.encode()).hexdigest()[:16]


def save_sessions() -> None:
    # Logins and logouts save from different worker threads; without the lock
    # an older snapshot could be renamed into place last and drop a session.
    with _sessions_save_lock:
        try:
            storage.atomic_write(
                config.SESSIONS_FILE,
                json.dumps(
                    {
                        "password": _password_fingerprint(),
                        "sessions": dict(app_sessions),
                    }
                ),
                mode=0o600,
            )
        except OSError as e:
            log.warning("Could not persist sessions: %s", e)


def login_blocked(client: str) -> bool:
    """True once a client has burned through its failures for this window."""
    now = time.time()
    recent = [t for t in login_attempts.get(client, []) if now - t < LOGIN_WINDOW]
    if recent:
        login_attempts[client] = recent
    else:
        login_attempts.pop(client, None)
    return len(recent) >= LOGIN_MAX_TRIES


def record_login_failure(client: str) -> None:
    now = time.time()
    # Entries were only ever dropped when the same address tried again, so
    # every address that failed once stayed in memory for good.
    for other, times in list(login_attempts.items()):
        if not times or now - times[-1] >= LOGIN_WINDOW:
            del login_attempts[other]
    login_attempts.setdefault(client, []).append(now)


# One hash at a time. bcrypt is deliberately slow — around a second on a Pi
# Zero — so it runs on a worker thread; without the lock a burst of parallel
# guesses would occupy every core and all pass the lockout check before the
# first failure was recorded.
password_lock = asyncio.Lock()


def password_matches(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), password_hash.encode())
    except ValueError:
        # A hash bcrypt cannot parse, or (bcrypt 5+) a password over 72 bytes.
        return False


def request_is_https(request: Request) -> bool:
    """Whether the browser reached us over HTTPS, directly or through a proxy.

    Uvicorn only trusts X-Forwarded-Proto from 127.0.0.1, and a reverse proxy is
    usually another container, so the header is read here as well. Trusting it
    is safe for this purpose: the worst a forged header can do is mark the
    forger's own cookie Secure. Plain-HTTP LAN access keeps working.
    """
    if request.scope.get("scheme") == "https":
        return True
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return proto == "https"
