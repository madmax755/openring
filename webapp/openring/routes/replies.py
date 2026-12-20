"""HTTP for named doorbell replies recorded in the dashboard."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from openring import faces, replies, routing

router = routing.router()


class RenameRequest(BaseModel):
    name: str = Field(min_length=1, max_length=replies.MAX_NAME_LEN)


@routing.json_route(router, "/api/replies")
async def get_replies() -> list[dict[str, Any]]:
    return await asyncio.to_thread(replies.list_replies)


@router.post("/api/replies")
async def create_reply(request: Request, name: str, duration_ms: int = 0) -> dict[str, Any]:
    data = await routing.read_limited(
        request, replies.MAX_AUDIO_BYTES, "That recording is too large."
    )
    declared = request.headers.get("content-type", "")
    return await asyncio.to_thread(replies.create_reply, name, data, declared, duration_ms)


@router.patch("/api/replies/{ident}")
async def rename_reply(ident: str, body: RenameRequest) -> dict[str, Any]:
    return await asyncio.to_thread(replies.rename_reply, ident, body.name)


@router.delete("/api/replies/{ident}")
async def delete_reply(ident: str) -> dict[str, bool]:
    await asyncio.to_thread(replies.delete_reply, ident)
    await asyncio.to_thread(faces.clear_reply, ident)
    return {"success": True}


@router.get("/api/replies/{ident}/audio")
async def serve_reply_audio(ident: str) -> Response:
    def locate() -> tuple[bytes, str]:
        path, mime = replies.audio_path(ident)
        return path.read_bytes(), mime

    try:
        data, mime = await asyncio.to_thread(locate)
    except HTTPException:
        raise
    except OSError as exc:
        raise HTTPException(404, "Reply not found") from exc
    return Response(
        content=data,
        media_type=mime,
        headers={"Cache-Control": "private, max-age=3600"},
    )
