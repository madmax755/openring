"""The event feed, event pictures and the events WebSocket."""

import asyncio
import contextlib
import hmac
from typing import Any

from fastapi import HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import Response

from openring import event_store, routing, security, stream_holds, thumbnails, ws_hub
from openring.routes import cameras as cameras_routes

router = routing.router()


@routing.json_route(router, "/api/events")
async def get_events() -> list[dict[str, Any]]:
    return event_store.events


@routing.json_route(router, "/api/devices")
async def get_devices() -> dict[str, Any]:
    return event_store.device_states


def _read_thumbnail(event_id: str) -> tuple[bytes, str] | None:
    try:
        path = thumbnails.thumb_path(event_id)
        st = path.stat()
        return path.read_bytes(), f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
    except OSError:
        return None


async def _thumbnail_response(event_id: str, request: Request) -> Response:
    if not thumbnails.EVENT_ID.match(event_id):
        raise HTTPException(404, "No thumbnail")
    found = await asyncio.to_thread(_read_thumbnail, event_id)
    if found is None:
        raise HTTPException(404, "No thumbnail")
    data, etag = found
    # An event's picture never changes once taken.
    headers = {"ETag": etag, "Cache-Control": "private, max-age=86400"}
    if cameras_routes.etag_matches(request, etag):
        return Response(status_code=304, headers=headers)
    return Response(content=data, media_type="image/jpeg", headers=headers)


@router.get("/api/events/{event_id}/thumbnail")
async def get_event_thumbnail(event_id: str, request: Request) -> Response:
    return await _thumbnail_response(event_id, request)


@router.get("/public/thumb/{filename}")
async def public_thumbnail(filename: str, request: Request, sig: str = "") -> Response:
    """The event picture for notification images, which phones fetch without
    our cookie. Only a URL we handed out (signed per event) works."""
    event_id = filename.removesuffix(".jpg")
    if not filename.endswith(".jpg") or not thumbnails.EVENT_ID.match(event_id):
        raise HTTPException(404, "No thumbnail")
    # Checked before looking for the file, so a guess learns nothing.
    if not sig or not hmac.compare_digest(
        sig.encode(), thumbnails.thumb_signature(event_id).encode()
    ):
        raise HTTPException(403, "Invalid signature")
    return await _thumbnail_response(event_id, request)


@router.websocket("/ws/events")
async def events_ws(websocket: WebSocket) -> None:
    if not security.request_is_authorized(websocket.cookies):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    ws_hub.ws_clients.add(websocket)
    await websocket.send_json({"type": "history", "data": event_store.events})
    # A copy: the MQTT thread may add a camera while this is being encoded.
    await websocket.send_json(
        {"type": "stream_statuses", "data": dict(stream_holds.stream_statuses)}
    )
    await websocket.send_json({"type": "device_states", "data": event_store.device_states})
    try:
        # The browser left: WebSocketDisconnect, or RuntimeError once the
        # socket is closed. KeyError: a binary frame, which receive_text()
        # cannot read.
        with contextlib.suppress(WebSocketDisconnect, RuntimeError, OSError, KeyError):
            while True:
                await websocket.receive_text()  # keep-alive
    finally:
        ws_hub.ws_clients.discard(websocket)
