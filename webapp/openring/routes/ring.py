"""Ring sign-in."""

from typing import TYPE_CHECKING, Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel

from openring import ring_auth, routing

if TYPE_CHECKING:
    from ring_doorbell import Auth

router = routing.router()


class RingLoginRequest(BaseModel):
    email: str
    password: str
    # Who the token is for: see ring_auth.finish_sign_in().
    target: Literal["ring-mqtt", "talk", "both"] = "ring-mqtt"


class RingVerifyRequest(BaseModel):
    session_id: str
    code: str


@router.post("/api/auth/ring")
async def ring_login(req: RingLoginRequest) -> dict[str, Any]:
    return await ring_auth.start_sign_in(req.target, req.email, req.password)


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
    except HTTPException:
        raise
    except Exception as e:  # reported to the user, as in ring_auth.start_sign_in()
        # The session is deliberately kept: a mistyped code should not force
        # the user back through email and password. Abandoned sessions are
        # cleaned up by their TTL.
        raise HTTPException(400, str(e)) from e
    return await ring_auth.finish_sign_in(
        session.get("target", "ring-mqtt"),
        token,
        session.get("hardware_id"),
        session["email"],
        session["password"],
    )
