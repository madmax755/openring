"""Signing in to Ring, including two-factor codes."""

import time
from typing import Any

from fastapi import HTTPException
from ring_doorbell import Auth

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


async def finish_sign_in(target: str, token: str, hardware_id: str | None) -> dict[str, Any]:
    """Hand a fresh refresh token to whoever the sign-in was for."""
    if target == "talk":
        return await talk.enable(token, hardware_id or talk.hardware_id())
    # config/ring-mqtt-init.sh restarts ring-mqtt inside its container once
    # the token appears.
    ring_mqtt.save_ring_token(token)
    return {"success": True}


def refresh_token_from(auth: Auth, captured: dict[str, Any]) -> str:
    token = captured.get("refresh_token")
    if token:
        return token
    # Older releases only populate the callback on a later refresh.
    token = getattr(auth, "_token", {}).get("refresh_token")
    if not token:
        raise HTTPException(502, "Ring returned no refresh token")
    return token
