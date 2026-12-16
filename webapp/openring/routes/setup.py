"""The setup wizard's API and the overall status."""

import asyncio
from typing import Any

import httpx
from fastapi import HTTPException
from pydantic import BaseModel

from openring import (
    config,
    event_store,
    go2rtc,
    httpclient,
    mqtt_bridge,
    ring_mqtt,
    routing,
    settings_store,
    webhooks,
    webrtc,
    wizard,
)

router = routing.router()


class TestNotificationRequest(BaseModel):
    notify_url: str = ""


class CameraSelection(BaseModel):
    device_id: str
    name: str = ""
    enabled: bool = True


class CameraSelectionRequest(BaseModel):
    cameras: list[CameraSelection]


@router.get("/api/status")
async def get_status() -> dict[str, bool]:
    return {
        "ring_configured": ring_mqtt.ring_token_present(),
    }


@router.get("/api/setup/state")
async def setup_state() -> dict[str, Any]:
    cameras = [d for d in event_store.device_states.values() if d.get("type") == "camera"]
    return {
        "complete": wizard.setup_is_complete(),
        "ring_authenticated": ring_mqtt.ring_token_present(),
        "app_password_set": bool(settings_store.load_settings().get("app_password_hash")),
        "cameras_found": len(cameras),
    }


@router.get("/api/setup/preflight")
async def setup_preflight() -> dict[str, Any]:
    """Health of everything onboarding depends on, with a fix for each failure."""
    checks: list[dict[str, Any]] = []

    def add(key: str, label: str, ok: bool, hint: str, required: bool = True) -> None:
        checks.append(
            {
                "key": key,
                "label": label,
                "ok": ok,
                "required": required,
                "hint": None if ok else hint,
            }
        )

    mqtt_ok = mqtt_bridge.state.connected or await asyncio.to_thread(
        wizard.tcp_open, config.MQTT_HOST, config.MQTT_PORT
    )
    add(
        "mqtt",
        "MQTT broker",
        mqtt_ok,
        f"No broker at {config.MQTT_HOST}:{config.MQTT_PORT}. Run `docker compose ps mosquitto` "
        f"— without it no events or devices arrive.",
    )

    # RTSP alone is not enough: ring-mqtt only starts its RTSP server after it
    # has authenticated with Ring, so on a fresh install this check failed, the
    # wizard's Continue stayed disabled, and the Ring sign-in step — the thing
    # that would bring RTSP up — was unreachable.
    ring_mqtt_ok = await asyncio.to_thread(
        wizard.tcp_open, config.RTSP_HOST, config.RING_MQTT_UI_PORT
    ) or await asyncio.to_thread(wizard.tcp_open, config.RTSP_HOST, config.RTSP_PORT)
    add(
        "ring_mqtt",
        "ring-mqtt bridge",
        ring_mqtt_ok,
        "ring-mqtt is not answering. It shuts down on startup when "
        "data/ring-mqtt/config.json is missing — check `docker compose logs ring-mqtt`.",
    )

    add(
        "go2rtc",
        "go2rtc streaming",
        await _go2rtc_answers(),
        f"No response from {config.GO2RTC_URL}. Everything else works; live video will not.",
        required=False,
    )

    # On a worker thread: the recordings folder is often a network mount, and
    # creating a file on one that has gone away can hang for a long time.
    add(
        "config",
        "Camera config writable",
        await asyncio.to_thread(wizard.writable, config.GO2RTC_CONFIG.parent),
        f"Cannot write to {config.GO2RTC_CONFIG.parent}. Cameras cannot be added automatically.",
    )

    add(
        "videos",
        "Recordings folder writable",
        await asyncio.to_thread(wizard.writable, config.VIDEO_PATH),
        f"Cannot write to {config.VIDEO_PATH}. Event clips cannot be saved.",
        required=False,
    )

    # Only ever fails after a viewer actually hit the problem; until then
    # there is nothing to judge it by.
    add(
        "webrtc",
        "WebRTC address",
        webrtc.state.unresolved_hosts is None,
        f"Browsers open this dashboard as '{webrtc.state.unresolved_hosts}', a name this "
        f"container cannot resolve, so live video cannot connect over WebRTC and "
        f"falls back to much heavier playback. Set WEBRTC_CANDIDATE_HOST to this "
        f"machine's IP address (several may be given, comma-separated).",
        required=False,
    )

    return {
        "ok": all(c["ok"] for c in checks if c["required"]),
        "checks": checks,
    }


async def _go2rtc_answers() -> bool:
    try:
        resp = await asyncio.wait_for(
            httpclient.http_client().get(f"{config.GO2RTC_URL}/api/streams"), 3
        )
    except (TimeoutError, httpx.HTTPError, OSError):
        return False
    return resp.status_code < 400


@router.get("/api/cameras/config")
async def get_camera_config() -> list[dict[str, Any]]:
    """Camera names and toggles, for the wizard and the settings sheet alike."""
    return wizard.camera_config_list()


@router.post("/api/cameras/config")
async def save_camera_config(req: CameraSelectionRequest) -> dict[str, int]:
    # Rewrites go2rtc.yaml and then calls go2rtc once per camera with a
    # multi-second timeout; inline, a stopped go2rtc froze every other request
    # and WebSocket for the duration.
    return await asyncio.to_thread(go2rtc.apply_camera_selection, req.cameras)


@router.get("/api/setup/discovered")
async def setup_discovered() -> dict[str, Any]:
    """Devices seen on MQTT so far, for live progress during onboarding."""
    chime_ids = {d for d, s in event_store.device_states.items() if s.get("type") == "chime"}
    cameras = wizard.camera_config_list()
    chimes = [
        {
            "device_id": device_id,
            "name": f"Chime {device_id[-4:].upper()}",
            "enabled": True,
            "battery_level": event_store.device_states[device_id].get("battery_level"),
            "wifi_signal": event_store.device_states[device_id].get("wifi_signal"),
            "has_snapshot": False,
        }
        for device_id in sorted(chime_ids)
    ]
    return {
        "ring_authenticated": ring_mqtt.ring_token_present(),
        "mqtt_connected": mqtt_bridge.state.connected,
        "cameras": cameras,
        "chimes": chimes,
    }


@router.post("/api/setup/test-notification")
async def setup_test_notification(req: TestNotificationRequest) -> dict[str, Any]:
    """Prove the notification URL works before relying on it for a real event."""
    url = (req.notify_url or settings_store.load_settings().get("notify_url", "")).strip()
    if not url:
        raise HTTPException(400, "Enter a notification URL first")
    ok, detail = await webhooks.post_notification(
        url, "openring", "Test notification — alerts are working."
    )
    return {"ok": ok, "detail": detail}


@router.post("/api/setup/complete")
async def setup_finish() -> dict[str, bool]:
    settings = settings_store.load_settings()
    settings["setup_complete"] = True
    settings_store.save_settings(settings)
    return {"success": True}


@router.post("/api/setup/reset")
async def setup_reset() -> dict[str, bool]:
    """Re-run the wizard from the settings sheet."""
    settings = settings_store.load_settings()
    settings["setup_complete"] = False
    settings_store.save_settings(settings)
    return {"success": True}
