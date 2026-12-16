"""Dashboard login, logout and password."""

import asyncio
import secrets
import time

import bcrypt
from fastapi import HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel

from openring import routing, security, settings_store

router = routing.router()


class AppLoginRequest(BaseModel):
    password: str


class SetPasswordRequest(BaseModel):
    password: str
    current_password: str = ""


@router.get("/api/app/status")
async def app_auth_status(request: Request) -> dict[str, bool]:
    settings = settings_store.load_settings()
    has_password = bool(settings.get("app_password_hash"))
    if not has_password:
        return {"auth_required": False, "authenticated": True}
    token = request.cookies.get("ring_session", "")
    return {
        "auth_required": True,
        "authenticated": security.session_is_valid(token),
    }


@router.post("/api/app/login")
async def app_login(req: AppLoginRequest, request: Request, response: Response) -> dict[str, bool]:
    settings = settings_store.load_settings()
    password_hash = settings.get("app_password_hash", "")
    if not password_hash:
        return {"success": True}

    client = request.client.host if request.client else "unknown"
    async with security.password_lock:
        if security.login_blocked(client):
            raise HTTPException(429, "Too many failed attempts — wait a few minutes and try again")

        if not await asyncio.to_thread(security.password_matches, req.password, password_hash):
            security.record_login_failure(client)
            raise HTTPException(401, "Wrong password")

    security.login_attempts.pop(client, None)
    token = secrets.token_urlsafe(32)
    security.app_sessions[security.session_key(token)] = time.time() + security.SESSION_TTL
    security.prune_sessions()
    await asyncio.to_thread(security.save_sessions)
    response.set_cookie(
        "ring_session",
        token,
        httponly=True,
        samesite="lax",
        secure=security.request_is_https(request),
        max_age=security.SESSION_TTL,
    )
    return {"success": True}


@router.post("/api/app/logout")
async def app_logout(request: Request, response: Response) -> dict[str, bool]:
    if security.app_sessions.pop(
        security.session_key(request.cookies.get("ring_session", "")), None
    ):
        await asyncio.to_thread(security.save_sessions)
    response.delete_cookie("ring_session")
    return {"success": True}


@router.post("/api/app/set-password")
async def set_password(req: SetPasswordRequest) -> dict[str, bool]:
    settings = settings_store.load_settings()
    existing = settings.get("app_password_hash", "")

    # Changing or clearing an existing password requires proving you know it —
    # a session alone is not enough, since a borrowed browser would do.
    async with security.password_lock:
        if existing and not await asyncio.to_thread(
            security.password_matches, req.current_password, existing
        ):
            raise HTTPException(403, "Current password is incorrect")

        if req.password:
            if len(req.password) < security.MIN_PASSWORD_LENGTH:
                raise HTTPException(
                    400, f"Use at least {security.MIN_PASSWORD_LENGTH} characters for the password"
                )
            try:
                hashed = await asyncio.to_thread(
                    bcrypt.hashpw, req.password.encode(), bcrypt.gensalt()
                )
            except ValueError:
                # bcrypt 5 refuses what older versions silently truncated.
                raise HTTPException(400, "Password is too long (72 bytes at most)") from None
            settings["app_password_hash"] = hashed.decode()
        else:
            settings["app_password_hash"] = ""
    # Re-read rather than save the copy from before the hashing: that took a
    # second or so off the event loop, and another request may have changed
    # settings in the meantime.
    settings = {
        **settings_store.load_settings(),
        "app_password_hash": settings["app_password_hash"],
    }
    settings_store.save_settings(settings)

    # Any other browser holding a session is now stale.
    security.app_sessions.clear()
    await asyncio.to_thread(security.save_sessions)
    return {"success": True}
