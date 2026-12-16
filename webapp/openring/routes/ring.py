"""Ring sign-in."""

import contextlib
import time
import uuid
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel
from ring_doorbell import Auth, Requires2FAError

from openring import ring_auth, routing, talk

router = routing.router()


class RingLoginRequest(BaseModel):
    email: str
    password: str
    # Who the token is for: ring-mqtt (the default, used by setup) or
    # go2rtc's talk stream, which gets a sign-in of its own (webapp/talk.py).
    target: Literal["ring-mqtt", "talk"] = "ring-mqtt"


class RingVerifyRequest(BaseModel):
    session_id: str
    code: str


@router.post("/api/auth/ring")
async def ring_login(req: RingLoginRequest) -> dict[str, Any]:
    hardware_id = talk.hardware_id() if req.target == "talk" else None
    auth, captured = (
        ring_auth.capture_token(hardware_id) if hardware_id else ring_auth.capture_token()
    )
    try:
        await auth.async_fetch_token(req.email, req.password)
        token = ring_auth.refresh_token_from(auth, captured)
        await auth.async_close()
        return await ring_auth.finish_sign_in(req.target, token, hardware_id)
    except Requires2FAError:
        sid = str(uuid.uuid4())
        ring_auth.prune_pending_auth()
        ring_auth.pending_auth[sid] = {
            "auth": auth,
            "captured": captured,
            "email": req.email,
            "password": req.password,
            "created": time.time(),
            "target": req.target,
            "hardware_id": hardware_id,
        }
        return {"needs_2fa": True, "session_id": sid}
    except HTTPException:
        raise
    # Every failure is the user's to see, whatever raised it: Ring (RingError),
    # oauthlib (a bare Warning when the token's scope changed), saving the
    # token, or go2rtc for talk.
    except Exception as e:
        # Nothing will use this Auth again; left open, every failed sign-in
        # leaked its HTTP session.
        with contextlib.suppress(Exception):
            await auth.async_close()
        raise HTTPException(400, str(e)) from e


@router.post("/api/auth/ring/verify")
async def ring_verify(req: RingVerifyRequest) -> dict[str, Any]:
    ring_auth.prune_pending_auth()
    session = ring_auth.pending_auth.get(req.session_id)
    if not session:
        raise HTTPException(400, "Invalid or expired session — please log in again")
    auth: Auth = session["auth"]
    try:
        await auth.async_fetch_token(session["email"], session["password"], req.code)
        token = ring_auth.refresh_token_from(auth, session.get("captured", {}))
        await auth.async_close()
        ring_auth.pending_auth.pop(req.session_id, None)
        return await ring_auth.finish_sign_in(
            session.get("target", "ring-mqtt"), token, session.get("hardware_id")
        )
    except HTTPException:
        raise
    except Exception as e:  # reported to the user, as in ring_login()
        # The session is deliberately kept: a mistyped code, or a failure while
        # saving the token, should not force the user back through email and
        # password. Abandoned sessions are cleaned up by their TTL.
        raise HTTPException(400, str(e)) from e
