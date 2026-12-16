"""Cameras and their snapshots."""

from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import Response

from openring import event_store, go2rtc, routing, settings_store, talk

router = routing.router()


@routing.json_route(router, "/api/cameras")
async def get_cameras() -> list[dict[str, Any]]:
    # go2rtc.yaml is the source of truth and is always at hand. Waiting on
    # go2rtc's API for the list — as this used to, for up to 5 s, answering
    # "no cameras" if it was slow or down — made the whole dashboard depend
    # on a service that is only needed for streams someone registered by hand.
    go2rtc.refresh_go2rtc_credentials()
    configured = go2rtc.go2rtc_all_streams()
    streams = dict(configured)
    # With cameras to show, go2rtc is not waited for at all. Only an empty
    # config is worth a short pause: go2rtc's answer is then the whole list.
    for name, device_id in (await go2rtc.go2rtc_runtime_streams(wait=not streams)).items():
        if streams.get(name) is None:
            streams[name] = device_id
    friendly_names = settings_store.load_settings().get("camera_names") or {}

    return [
        {
            "id": name,
            "name": (friendly_names.get(device_id) if device_id else None)
            or name.replace("_", " ").title(),
            "stream": name,
            "device_id": device_id,
            "has_snapshot": device_id in event_store.snapshots if device_id else False,
            # Whether the live view (and talk, on the same connection) can
            # start, or what it needs first: see talk.live_state().
            "live": talk.live_state(device_id),
        }
        # By name, which is the order go2rtc's own listing had. Ring streams
        # exist in go2rtc only while someone watches or talks and are not cameras.
        for name, device_id in sorted(streams.items())
        if not talk.is_ring_stream(name, configured)
    ]


def etag_matches(request: Request, etag: str) -> bool:
    candidates = request.headers.get("if-none-match", "")
    return any(c.strip().removeprefix("W/") in (etag, "*") for c in candidates.split(","))


@router.get("/api/snapshot/{device_id}")
async def get_snapshot(device_id: str, request: Request) -> Response:
    """The latest JPEG. A `?v=` query (the version from the WebSocket
    "snapshot" message) is accepted purely as a cache-buster for <img> tags."""
    data = event_store.snapshots.get(device_id)
    if not data:
        raise HTTPException(404, "No snapshot available")
    # Still revalidated every time, but an unchanged picture now costs a 304
    # instead of the whole JPEG — per camera, per dashboard refresh.
    etag = event_store.snapshot_etag(device_id, data)
    headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
    if etag_matches(request, etag):
        return Response(status_code=304, headers=headers)
    return Response(content=data, media_type="image/jpeg", headers=headers)
