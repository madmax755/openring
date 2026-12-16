"""Signing in to Ring, including two-factor codes."""

import contextlib
import time
import uuid
from typing import Any

from fastapi import HTTPException
from ring_doorbell import Auth, Requires2FAError

from openring import config, ring_mqtt, talk

# session_id → {auth, captured, email, password, created, target, hardware_id}
pending_auth: dict[str, dict[str, Any]] = {}


PENDING_AUTH_TTL = 300  # a 2FA session holds the password in memory


def prune_pending_auth() -> None:
    """Drop abandoned 2FA sessions — they hold the Ring password in memory."""
    now = time.time()
    for sid, session in list(pending_auth.items()):
        if now - session.get("created", 0) > PENDING_AUTH_TTL:
            del pending_auth[sid]


def capture_token(hardware_id: str | None = None) -> tuple[Auth, dict[str, Any]]:
    """An Auth that records its token through the public updater callback.

    python-ring-doorbell's third constructor argument exists exactly for this.
    Reading `auth._token` instead worked but depended on a private attribute, so
    a routine dependency bump could have broken Ring sign-in silently.

    `hardware_id` is only given for the talk sign-in: Ring keys its authorized
    client devices by it, and talk must not share ring-mqtt's.
    """
    captured: dict[str, Any] = {}
    auth = Auth(config.USER_AGENT, None, captured.update, hardware_id)
    return auth, captured


async def finish_sign_in(
    target: str, token: str, hardware_id: str | None, email: str, password: str
) -> dict[str, Any]:
    """Hand a fresh refresh token to whoever the sign-in was for.

    target: "ring-mqtt"; "talk" for go2rtc's Ring source (live view and talk,
    with a sign-in of its own); or "both", which the setup wizard uses:
    ring-mqtt first, then go2rtc with the same email and password, so only a
    second 2FA code is asked for.
    """
    if target == "talk":
        return await talk.enable(token, hardware_id or talk.hardware_id())
    # config/ring-mqtt-init.sh restarts ring-mqtt inside its container once
    # the token appears.
    ring_mqtt.save_ring_token(token)
    if target != "both":
        return {"success": True}
    # ring-mqtt is signed in whatever happens next: a failure of the live
    # view's sign-in is reported alongside, not as a failed setup step.
    try:
        live = await start_sign_in("talk", email, password)
    except HTTPException as e:
        live = {"success": False, "error": str(e.detail)}
    return {"success": True, "live": live}


async def start_sign_in(target: str, email: str, password: str) -> dict[str, Any]:
    """Email and password to Ring; a pending session if Ring wants a 2FA code."""
    hardware_id = talk.hardware_id() if target == "talk" else None
    auth, captured = capture_token(hardware_id) if hardware_id else capture_token()
    try:
        await auth.async_fetch_token(email, password)
        token = refresh_token_from(auth, captured)
        await auth.async_close()
        return await finish_sign_in(target, token, hardware_id, email, password)
    except Requires2FAError:
        sid = str(uuid.uuid4())
        prune_pending_auth()
        pending_auth[sid] = {
            "auth": auth,
            "captured": captured,
            "email": email,
            "password": password,
            "created": time.time(),
            "target": target,
            "hardware_id": hardware_id,
        }
        return {"needs_2fa": True, "session_id": sid}
    except HTTPException:
        raise
    # Every failure is the user's to see, whatever raised it: Ring (RingError),
    # oauthlib (a bare Warning when the token's scope changed), saving the
    # token, or go2rtc for the live view.
    except Exception as e:
        # Nothing will use this Auth again; left open, every failed sign-in
        # leaked its HTTP session.
        with contextlib.suppress(Exception):
            await auth.async_close()
        raise HTTPException(400, str(e)) from e


def refresh_token_from(auth: Auth, captured: dict[str, Any]) -> str:
    token = captured.get("refresh_token")
    if token:
        return token
    # Older releases only populate the callback on a later refresh.
    token = getattr(auth, "_token", {}).get("refresh_token")
    if not token:
        raise HTTPException(502, "Ring returned no refresh token")
    return token
