"""The MQTT connection to ring-mqtt and what its messages change."""

import json
import paho.mqtt.client as mqtt
import time
import uuid
from datetime import datetime, timezone
from openring import alerts, background, config, discovery, event_store, settings_store, stream_holds, thumbnails, ws_hub

_mqtt_connected: bool = False


def setup_mqtt() -> mqtt.Client:
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)

    def on_connect(client, userdata, flags, reason_code, properties):
        global _mqtt_connected
        # A refused connection (bad credentials, broker not ready) also lands
        # here; reporting it as connected hid the problem from the preflight.
        _mqtt_connected = not getattr(reason_code, "is_failure", False)
        print(f"MQTT connected (rc={reason_code})")
        if _mqtt_connected:
            client.subscribe("ring/#")

    def on_disconnect(client, userdata, flags, reason_code, properties):
        global _mqtt_connected
        _mqtt_connected = False

    def on_message(client, userdata, msg):
        topic = msg.topic
        parts = topic.split("/")

        # ── Snapshot: binary JPEG (do NOT decode to string) ───────────────────
        # ring/<loc>/camera/<device_id>/snapshot/image
        if (
            len(parts) == 6
            and parts[2] == "camera"
            and parts[4] == "snapshot"
            and parts[5] == "image"
        ):
            device_id = parts[3]
            # ring-mqtt republishes on a timer whether or not the picture
            # changed; an identical one needs no write and no thumbnail reload.
            if event_store.snapshots.get(device_id) == msg.payload:
                return
            event_store.snapshots[device_id] = msg.payload
            thumbnails._snapshot_times[device_id] = time.time()
            event_store.save_snapshot(device_id)
            background.schedule(
                ws_hub.broadcast(
                    {"type": "snapshot", "device_id": device_id, "version": int(time.time() * 1000)}
                )
            )
            return

        # ── Text-based topics ─────────────────────────────────────────────────
        try:
            payload = msg.payload.decode("utf-8", errors="replace")

            # motion/attributes: {"personDetected": true/false, ...}
            # ring/<loc>/camera/<device_id>/motion/attributes
            if (
                len(parts) == 6
                and parts[2] == "camera"
                and parts[4] == "motion"
                and parts[5] == "attributes"
            ):
                try:
                    event_store.motion_attrs[parts[3]] = json.loads(payload)
                except Exception:
                    pass
                return

            # Live stream progress: ring/<loc>/camera/<id>/stream/attributes
            # {"status": "inactive"|"activating"|"active"|"failed"}
            if (
                len(parts) == 6
                and parts[2] == "camera"
                and parts[4] == "stream"
                and parts[5] == "attributes"
            ):
                try:
                    status = json.loads(payload).get("status")
                except Exception:
                    return
                device_id = parts[3]
                if isinstance(status, str) and stream_holds._stream_statuses.get(device_id) != status:
                    stream_holds._stream_statuses[device_id] = status
                    background.schedule(
                        ws_hub.broadcast(
                            {"type": "stream_status", "device_id": device_id, "status": status}
                        )
                    )
                return

            # motion / ding events  (ring/<loc>/camera/<id>/motion|ding/state ON)
            if len(parts) == 6 and parts[2] == "camera" and parts[5] == "state" and payload == "ON":
                kind = parts[4]
                if kind in ("motion", "ding"):
                    device_id = parts[3]
                    person = (
                        event_store.motion_attrs.get(device_id, {}).get("personDetected", False)
                        if kind == "motion"
                        else False
                    )
                    event: dict = {
                        "id": str(uuid.uuid4()),
                        "device_id": device_id,
                        "location_id": parts[1],
                        "kind": kind,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "person_detected": person,
                        "thumbnail": False,
                    }
                    event_store.events.insert(0, event)
                    del event_store.events[event_store.MAX_EVENTS:]
                    event_store.save_events()
                    background.schedule(ws_hub.broadcast({"type": "event", "data": event}))
                    # Alerts and the event's thumbnail; all waiting happens
                    # there, on the event loop, never on this thread.
                    background.schedule(alerts.process_event(event))

                    # Auto-discover new cameras
                    discovery._check_auto_discovery(device_id)

            # info/state: battery, WiFi, firmware
            # ring/<loc>/<camera|chime>/<device_id>/info/state
            if len(parts) == 6 and parts[4] == "info" and parts[5] == "state":
                device_type = parts[2]
                device_id = parts[3]
                location_id = parts[1]

                try:
                    data = json.loads(payload)
                    state = event_store.device_states.setdefault(
                        device_id,
                        {
                            "id": device_id,
                            "type": device_type,
                            "location_id": location_id,
                        },
                    )
                    before = dict(state)
                    state.update(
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
                    if state != before:
                        background.schedule(
                            ws_hub.broadcast(
                                {"type": "device_state", "device_id": device_id, "data": state}
                            )
                        )

                    # Low battery alert
                    battery = data.get("batteryLevel")
                    if battery is not None:
                        cfg = settings_store.load_settings()
                        threshold = cfg.get("low_battery_threshold", 20)
                        if cfg.get("notify_on_low_battery", True) and battery <= threshold:
                            # Marked as notified by send_device_alert(), and
                            # only once the alert was actually allowed out.
                            if device_id not in alerts._low_battery_notified:
                                background.schedule(
                                    alerts.send_device_alert("battery", device_id, device_type, battery)
                                )
                        elif battery > threshold:
                            alerts._low_battery_notified.discard(device_id)
                except Exception:
                    pass

            # availability: connection lost/restored
            # ring/<loc>/<camera|chime>/<device_id>/status  — five segments, and
            # the segment is "status". ring-mqtt builds it as
            # `${deviceTopic}/status` (devices/base-ring-device.js); matching
            # "availability" over six segments never fired at all.
            if len(parts) == 5 and parts[4] == "status":
                device_id = parts[3]
                status = payload.strip().lower()
                prev = alerts._device_availability.get(device_id)
                alerts._device_availability[device_id] = status
                if status == "offline" and prev != "offline":
                    cfg = settings_store.load_settings()
                    if cfg.get("notify_on_connection_lost", True):
                        background.schedule(alerts.send_device_alert("offline", device_id, parts[2]))

            # Cameras publish info/state on every ring-mqtt startup — use it
            # for auto-discovery so cameras appear without waiting for a
            # motion event.
            if len(parts) == 6 and parts[4] == "info" and parts[2] == "camera":
                discovery._check_auto_discovery(parts[3])

        except Exception as e:
            print(f"MQTT message error: {e}")

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    # connect_async + loop_start: the network thread keeps retrying until the
    # broker answers. A blocking connect() that failed once (broker still
    # starting, DNS not ready) skipped loop_start(), so the webapp never
    # received a single MQTT message until it was restarted.
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    try:
        client.connect_async(config.MQTT_HOST, config.MQTT_PORT, 60)
    except Exception as e:
        print(f"MQTT connect failed: {e}")
    client.loop_start()
    return client
