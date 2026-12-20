"""Manage the household's face templates without exposing biometric data."""

import asyncio
from typing import Any
from urllib.parse import unquote

from fastapi import Body, Header, HTTPException, Request
from pydantic import BaseModel, Field

from openring import clip_faces, event_store, faces, go2rtc, routing, ws_hub

router = routing.router()


class EditPerson(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    rule: faces.Rule | None


async def _publish(library: faces.Library) -> dict[str, Any]:
    # The event feed and recordings carry only stable IDs, so a rename or
    # removal takes effect everywhere without rewriting the history.
    await ws_hub.broadcast({"type": "face_names", "data": {p.id: p.name for p in library.people}})
    return library.public()


@router.get("/api/faces")
async def get_faces() -> dict[str, Any]:
    return (await asyncio.to_thread(faces.load)).public()


@router.post("/api/faces/recognition")
async def set_recognition(enabled: bool = Body(embed=True)) -> dict[str, Any]:
    def change(library: faces.Library) -> None:
        library.enabled = enabled

    return (await asyncio.to_thread(faces.modify, change)).public()


async def _photo(request: Request) -> bytes:
    return await routing.read_limited(request, faces.MAX_PHOTO_BYTES, "Choose a photo under 8 MB.")


@router.post("/api/faces")
async def create_person(
    request: Request, x_face_name: str = Header(max_length=512)
) -> dict[str, Any]:
    # Use a percent-encoded header so names don't end up in HTTP access logs.
    name = unquote(x_face_name)
    library = await asyncio.to_thread(faces.enroll, await _photo(request), name=name)
    return await _publish(library)


@router.post("/api/faces/{ident}/photos")
async def add_photo(ident: str, request: Request) -> dict[str, Any]:
    library = await asyncio.to_thread(faces.enroll, await _photo(request), ident=ident)
    return library.public()


@router.patch("/api/faces/{ident}")
async def edit_person(ident: str, body: EditPerson) -> dict[str, Any]:
    if (
        body.rule
        and body.rule.device_id is not None
        and body.rule.device_id not in go2rtc.go2rtc_streams().values()
    ):
        raise HTTPException(400, "Choose an available Ring camera.")
    library = await asyncio.to_thread(faces.update, ident, body.name, body.rule)
    return await _publish(library)


@router.delete("/api/faces/{ident}")
async def delete_person(ident: str) -> dict[str, Any]:
    library = await asyncio.to_thread(faces.remove, ident)
    for event in list(event_store.events):
        if ident in event.get("face_ids", []):
            event["face_ids"] = [i for i in event["face_ids"] if i != ident]
            event["face_reply_eligible"] = False
    event_store.save_events()
    await asyncio.to_thread(clip_faces.forget, ident)
    return await _publish(library)
