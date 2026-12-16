"""Web Push subscriptions."""

import asyncio
from typing import Any
from urllib.parse import urlsplit

from fastapi import HTTPException
from pydantic import BaseModel

from openring import push, routing

router = routing.router()


class PushSubscribeRequest(BaseModel):
    subscription: dict[str, Any]
    device_name: str = ""


class PushUnsubscribeRequest(BaseModel):
    endpoint: str


class PushTestRequest(BaseModel):
    endpoint: str | None = None


@router.get("/api/push/key")
async def push_key() -> dict[str, str]:
    _, public = await asyncio.to_thread(push.vapid_keys)
    return {"public_key": public}


@router.post("/api/push/subscribe")
async def push_subscribe(req: PushSubscribeRequest) -> dict[str, str]:
    try:
        sub_id = await asyncio.to_thread(
            push.upsert_subscription, req.subscription, req.device_name
        )
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"id": sub_id}


@router.post("/api/push/unsubscribe")
async def push_unsubscribe(req: PushUnsubscribeRequest) -> dict[str, bool]:
    await asyncio.to_thread(push.remove_subscription, req.endpoint)
    return {"success": True}


@router.get("/api/push/devices")
async def push_devices() -> list[dict[str, Any]]:
    # Never the keys or the full endpoint: the endpoint is itself a
    # credential for sending to that device.
    return [
        {
            "id": s["id"],
            "device_name": s.get("device_name"),
            "created": s.get("created"),
            "last_success": s.get("last_success"),
            "last_error": s.get("last_error"),
            "endpoint_host": urlsplit(s["endpoint"]).hostname,
        }
        for s in await asyncio.to_thread(push.push_subscriptions)
    ]


@router.delete("/api/push/devices/{sub_id}")
async def push_delete_device(sub_id: str) -> dict[str, bool]:
    if not await asyncio.to_thread(push.remove_subscription, None, sub_id):
        raise HTTPException(404, "No such device")
    return {"success": True}


@router.post("/api/push/test")
async def push_test(req: PushTestRequest) -> dict[str, Any]:
    if req.endpoint is not None and not any(
        s["endpoint"] == req.endpoint for s in await asyncio.to_thread(push.push_subscriptions)
    ):
        raise HTTPException(404, "This device is not subscribed")
    payload = push.push_payload(
        kind="test",
        title="openring",
        body="Test notification — alerts are working.",
        tag="test",
        url="/",
        camera_id=None,
    )
    return await push.send_push(payload, req.endpoint)
