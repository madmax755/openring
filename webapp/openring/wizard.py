"""Guided setup: preflight checks and adopting an existing install."""

import json
import logging
import socket
from pathlib import Path
from typing import Any

from openring import config, event_store, go2rtc, ring_mqtt, settings_store

log = logging.getLogger(__name__)


def tcp_open(host: str, port: str | int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout):
            return True
    except (OSError, ValueError):  # unreachable, or a port that is not a number
        return False


def writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".ring-off-write-test"
        probe.write_text("")
        probe.unlink()
    except OSError:
        return False
    return True


def setup_is_complete() -> bool:
    return bool(settings_store.load_settings().get("setup_complete"))


def adopt_existing_install() -> None:
    """Mark setup done for deployments that were configured before the wizard.

    Without this, upgrading users would be sent back through onboarding for an
    install that already works. It runs only when the flag has never been
    written: once the user has finished or explicitly restarted setup, that
    choice is theirs, and re-adopting here would undo "Run setup again" on the
    next restart.
    """
    try:
        stored = (
            json.loads(config.SETTINGS_FILE.read_text()) if config.SETTINGS_FILE.exists() else {}
        )
    except (OSError, ValueError) as e:
        # A corrupt file must not take the whole app down at startup;
        # load_settings() already falls back to defaults for it.
        log.warning("Could not read %s: %s", config.SETTINGS_FILE, e)
        return
    if not isinstance(stored, dict) or "setup_complete" in stored:
        return
    if ring_mqtt.ring_token_present():
        settings = settings_store.load_settings()
        settings["setup_complete"] = True
        settings_store.save_settings(settings)
        log.info("Existing Ring configuration detected — skipping guided setup")


def camera_config_list() -> list[dict[str, Any]]:
    """Every known camera with its name and on/off state.

    device_states only holds what MQTT has published since this process started,
    and ring-mqtt re-announces on its own schedule. Cameras already configured,
    named or disabled are merged in, so a restart never makes a working install
    look empty.
    """
    settings = settings_store.load_settings()
    names = settings.get("camera_names") or {}
    disabled = set(settings.get("disabled_cameras") or [])

    chime_ids = {d for d, s in event_store.device_states.items() if s.get("type") == "chime"}
    camera_ids = (
        {d for d, s in event_store.device_states.items() if s.get("type") == "camera"}
        | set(go2rtc.go2rtc_streams().values())
        | set(names)
        | disabled
    ) - chime_ids

    return [
        {
            "device_id": device_id,
            "name": names.get(device_id) or f"Camera {device_id[-6:].upper()}",
            "enabled": device_id not in disabled,
            "battery_level": event_store.device_states.get(device_id, {}).get("battery_level"),
            "wifi_signal": event_store.device_states.get(device_id, {}).get("wifi_signal"),
            "has_snapshot": device_id in event_store.snapshots,
        }
        for device_id in sorted(camera_ids)
    ]
