"""Adding newly announced Ring cameras to go2rtc."""

import logging
import threading

from openring import config, go2rtc, ring_mqtt, settings_store

log = logging.getLogger(__name__)

discovered_devices: set[str] = set()


discovery_lock = threading.Lock()


def check_auto_discovery(device_id: str) -> None:
    """Add a stream entry for device_id to go2rtc.yaml if it has none yet."""
    if device_id in discovered_devices:
        return
    # A camera the user switched off must not reappear on the next MQTT message.
    if device_id in set(settings_store.load_settings().get("disabled_cameras") or []):
        return

    try:
        with discovery_lock:
            if device_id in discovered_devices:
                return

            go2rtc.ensure_go2rtc_config()
            content = config.GO2RTC_CONFIG.read_text()

            # Already configured?
            if device_id in content:
                discovered_devices.add(device_id)
                return

            # Build a safe stream name from last 6 chars of device_id
            stream_name = f"camera_{device_id[-6:]}"
            src = ring_mqtt.rtsp_url(device_id, config.GO2RTC_RTSP_HOST)

            # Insert after the 'streams:' key
            lines = content.splitlines(keepends=True)
            idx = next((i for i, line in enumerate(lines) if line.strip() == "streams:"), None)
            if idx is None:
                return
            lines.insert(idx + 1, f"  {stream_name}: {src}\n")
            go2rtc.write_config("".join(lines))
            discovered_devices.add(device_id)
            log.info("Auto-discovered device %s → stream '%s'", device_id, stream_name)

        # Register live so the new camera is streamable immediately. If go2rtc
        # refuses, the stream is still in go2rtc.yaml and is picked up the next
        # time go2rtc starts. On its own thread: this runs on the MQTT network
        # thread, and an unreachable go2rtc would otherwise hold up every
        # message behind this one — including the doorbell press — for its
        # full timeout.
        def register() -> None:
            if not go2rtc.put_stream(stream_name, src):
                log.warning(
                    "go2rtc did not accept stream '%s'; it is saved in go2rtc.yaml "
                    "and is loaded when go2rtc next starts",
                    stream_name,
                )

        threading.Thread(target=register, daemon=True).start()

    # Anything else reaches the MQTT message handler, which logs it.
    except (OSError, ValueError) as e:
        log.warning("Auto-discovery error for %s: %s", device_id, e)
