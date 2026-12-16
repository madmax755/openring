"""The MQTT connection to ring-mqtt and what its messages change."""

import contextlib
import json
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import paho.mqtt.client as mqtt
from paho.mqtt.properties import Properties
from paho.mqtt.reasoncodes import ReasonCode

from openring import (
    alerts,
    background,
    config,
    discovery,
    event_store,
    settings_store,
    stream_holds,
    thumbnails,
    visits,
    ws_hub,
)

log = logging.getLogger(__name__)


@dataclass
class _State:
    connected: bool = False


state = _State()


def _on_connect(
    client: mqtt.Client,
    _userdata: object,
    _flags: mqtt.ConnectFlags,
    reason_code: ReasonCode,
    _properties: Properties | None,
) -> None:
    # A refused connection (bad credentials, broker not ready) also lands
    # here; reporting it as connected hid the problem from the preflight.
    state.connected = not getattr(reason_code, "is_failure", False)
    log.info("MQTT connected (rc=%s)", reason_code)
    if state.connected:
        client.subscribe("ring/#")


def _on_disconnect(
    _client: mqtt.Client,
    _userdata: object,
    _flags: mqtt.DisconnectFlags,
    _reason_code: ReasonCode,
    _properties: Properties | None,
) -> None:
    state.connected = False


def _is_camera_topic(parts: list[str], subject: str, leaf: str) -> bool:
    """ring/<loc>/camera/<device_id>/<subject>/<leaf>"""
    return len(parts) == 6 and parts[2] == "camera" and parts[4] == subject and parts[5] == leaf


def _on_message(_client: mqtt.Client, _userdata: object, msg: mqtt.MQTTMessage) -> None:
    parts = msg.topic.split("/")

    # ── Snapshot: binary JPEG (do NOT decode to string) ───────────────────
    # ring/<loc>/camera/<device_id>/snapshot/image
    if _is_camera_topic(parts, "snapshot", "image"):
        _handle_snapshot(parts[3], bytes(msg.payload))  # already bytes: no copy
        return

    # ── Text-based topics ─────────────────────────────────────────────────
    try:
        _handle_text_message(parts, msg.payload.decode("utf-8", errors="replace"))
    # paho re-raises a callback's exception out of its network loop, which
    # would end MQTT delivery for good over one bad message.
    except Exception:
        log.exception("MQTT message error")


def _handle_snapshot(device_id: str, payload: bytes) -> None:
    # ring-mqtt republishes on a timer whether or not the picture
    # changed; an identical one needs no write and no thumbnail reload.
    if event_store.snapshots.get(device_id) == payload:
        return
    event_store.snapshots[device_id] = payload
    thumbnails.snapshot_times[device_id] = time.time()
    event_store.save_snapshot(device_id)
    background.schedule(
        ws_hub.broadcast(
            {"type": "snapshot", "device_id": device_id, "version": int(time.time() * 1000)}
        )
    )


def _handle_text_message(parts: list[str], payload: str) -> None:
    # motion/attributes: {"personDetected": true/false, ...}
    # ring/<loc>/camera/<device_id>/motion/attributes
    if _is_camera_topic(parts, "motion", "attributes"):
        with contextlib.suppress(ValueError):
            event_store.motion_attrs[parts[3]] = json.loads(payload)
        return

    # Live stream progress: ring/<loc>/camera/<id>/stream/attributes, a JSON
    # object whose "status" is inactive, activating, active or failed.
    if _is_camera_topic(parts, "stream", "attributes"):
        _handle_stream_status(parts[3], payload)
        return

    # motion / ding events  (ring/<loc>/camera/<id>/motion|ding/state ON)
    if (
        len(parts) == 6
        and parts[2] == "camera"
        and parts[5] == "state"
        and payload == "ON"
        and parts[4] in ("motion", "ding")
    ):
        _record_event(parts[1], parts[3], parts[4])

    # info/state: battery, WiFi, firmware
    # ring/<loc>/<camera|chime>/<device_id>/info/state
    if len(parts) == 6 and parts[4] == "info" and parts[5] == "state":
        _handle_info_state(parts[1], parts[2], parts[3], payload)

    # availability: connection lost/restored
    # ring/<loc>/<camera|chime>/<device_id>/status  — five segments, and
    # the segment is "status". ring-mqtt builds it as
    # `${deviceTopic}/status` (devices/base-ring-device.js); matching
    # "availability" over six segments never fired at all.
    if len(parts) == 5 and parts[4] == "status":
        _handle_availability(parts[2], parts[3], payload)

    # Cameras publish info/state on every ring-mqtt startup — use it
    # for auto-discovery so cameras appear without waiting for a
    # motion event.
    if len(parts) == 6 and parts[4] == "info" and parts[2] == "camera":
        discovery.check_auto_discovery(parts[3])


def _handle_stream_status(device_id: str, payload: str) -> None:
    try:
        data = json.loads(payload)
    except ValueError:
        return
    status = data.get("status") if isinstance(data, dict) else None
    if isinstance(status, str) and stream_holds.stream_statuses.get(device_id) != status:
        stream_holds.stream_statuses[device_id] = status
        background.schedule(
            ws_hub.broadcast({"type": "stream_status", "device_id": device_id, "status": status})
        )


def _record_event(location_id: str, device_id: str, kind: str) -> None:
    person = bool(
        event_store.motion_attrs.get(device_id, {}).get("personDetected", False)
        if kind == "motion"
        else False
    )
    now = datetime.now(UTC)
    timestamp = now.isoformat()
    # Motion and the ding of one visit are one event: the same id, picture
    # and notification tag.
    visit = visits.merge_target(device_id, now.timestamp())
    if visit is not None:
        raised = visits.merge_into(visit, kind, person=person, timestamp=timestamp)
        event_store.save_events()
        background.schedule(
            ws_hub.broadcast(
                {"type": "event_update", "data": visit, "escalated": raised is not None}
            )
        )
        if raised is not None:
            background.schedule(alerts.process_event(visit, merged=True))
        return
    event: dict[str, Any] = {
        "id": str(uuid.uuid4()),
        "device_id": device_id,
        "location_id": location_id,
        "kind": kind,
        "timestamp": timestamp,
        "person_detected": person,
        "thumbnail": False,
        # Every key a merge may set exists from the start (see visits.merge_into).
        "kinds": [kind],
        "parts": [{"kind": kind, "timestamp": timestamp, "person_detected": person}],
    }
    event_store.events.insert(0, event)
    del event_store.events[event_store.MAX_EVENTS :]
    event_store.save_events()
    background.schedule(ws_hub.broadcast({"type": "event", "data": event}))
    # Alerts and the event's thumbnail; all waiting happens
    # there, on the event loop, never on this thread.
    background.schedule(alerts.process_event(event))

    # Auto-discover new cameras
    discovery.check_auto_discovery(device_id)


def _handle_info_state(location_id: str, device_type: str, device_id: str, payload: str) -> None:
    try:
        data = json.loads(payload)
    except ValueError:
        return
    if not isinstance(data, dict):
        return
    device = event_store.device_states.setdefault(
        device_id,
        {
            "id": device_id,
            "type": device_type,
            "location_id": location_id,
        },
    )
    before = dict(device)
    device.update(
        {
            "battery_level": data.get("batteryLevel"),
            "firmware": data.get("firmwareStatus"),
            "last_update": data.get("lastUpdate"),
            "wifi_network": data.get("wirelessNetwork"),
            "wifi_signal": data.get("wirelessSignal"),
        }
    )
    # Only when something changed: a republished, identical
    # state woke every connected browser for nothing.
    if device != before:
        background.schedule(
            ws_hub.broadcast({"type": "device_state", "device_id": device_id, "data": device})
        )

    # A battery level or threshold that is not a number cannot be compared.
    with contextlib.suppress(TypeError):
        _check_battery(device_type, device_id, data.get("batteryLevel"))


def _check_battery(device_type: str, device_id: str, battery: float | None) -> None:
    """Low battery alert."""
    if battery is None:
        return
    cfg = settings_store.load_settings()
    threshold = cfg.get("low_battery_threshold", 20)
    if cfg.get("notify_on_low_battery", True) and battery <= threshold:
        # Marked as notified by send_device_alert(), and
        # only once the alert was actually allowed out.
        if device_id not in alerts.low_battery_notified:
            background.schedule(
                alerts.send_device_alert("battery", device_id, device_type, battery)
            )
    elif battery > threshold:
        alerts.low_battery_notified.discard(device_id)


def _handle_availability(device_type: str, device_id: str, payload: str) -> None:
    status = payload.strip().lower()
    prev = alerts.device_availability.get(device_id)
    alerts.device_availability[device_id] = status
    if status == "offline" and prev != "offline":
        cfg = settings_store.load_settings()
        if cfg.get("notify_on_connection_lost", True):
            background.schedule(alerts.send_device_alert("offline", device_id, device_type))


def setup_mqtt() -> mqtt.Client:
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.on_connect = _on_connect
    client.on_disconnect = _on_disconnect
    client.on_message = _on_message
    # connect_async + loop_start: the network thread keeps retrying until the
    # broker answers. A blocking connect() that failed once (broker still
    # starting, DNS not ready) skipped loop_start(), so the webapp never
    # received a single MQTT message until it was restarted.
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    try:
        client.connect_async(config.MQTT_HOST, config.MQTT_PORT, 60)
    except (OSError, ValueError) as e:
        log.warning("MQTT connect failed: %s", e)
    client.loop_start()
    return client
