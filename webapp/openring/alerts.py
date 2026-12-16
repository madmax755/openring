"""Turning events and device changes into notifications."""

import asyncio
import logging
import time
from typing import Any

from openring import alert_rules, event_store, push, settings_store, thumbnails, webhooks

log = logging.getLogger(__name__)

low_battery_notified: set[str] = set()  # device_ids already alerted for low battery


device_availability: dict[str, str] = {}  # device_id → "online"/"offline"


def init_notifications() -> None:
    """Startup work for thumbnails and Web Push, on a worker thread."""
    thumbnails.server_secret()
    push.vapid_keys()
    push.push_subscriptions()
    for event in list(event_store.events):
        if not event.get("thumbnail"):
            continue
        if thumbnails.thumb_path(str(event.get("id"))).is_file():
            # Recomputed: a replaced secret.key would otherwise leave every
            # stored URL with a signature that no longer verifies.
            event["thumbnail_url"] = thumbnails.thumbnail_url(str(event["id"]))
        else:
            event["thumbnail"] = False
            event.pop("thumbnail_url", None)
    thumbnails.prune_thumbnails()


# Seconds after the event within which the picture may still update the alert.
PUSH_UPDATE_WINDOW = 60


async def _push_event(event: dict[str, Any], thumbnail: "asyncio.Future[bool]") -> None:
    # Speed matters for a ding: the alert goes out now, and the picture
    # follows as an in-place update of the same notification.
    await push.send_push(push.event_payload(event))
    # Waited for, not awaited: a failed capture is process_event's to log.
    await asyncio.wait({thumbnail})
    # Much later, the first alert has been seen (or swiped away); an update
    # would only bring an old event back.
    if (
        thumbnails.captured(thumbnail)
        and event.get("thumbnail_url")
        and time.time() - thumbnails.event_time(event) <= PUSH_UPDATE_WINDOW
    ):
        await push.send_push(push.event_payload(event, image=event["thumbnail_url"], update=True))


async def process_event(event: dict[str, Any]) -> None:
    """Everything that follows a motion or ding event, on the event loop."""
    alert = alert_rules.should_alert(alert_rules.event_kind(event), event.get("device_id"))
    thumbnail = asyncio.create_task(thumbnails.capture_thumbnail(event))
    jobs: list[asyncio.Task[None]] = []
    if alert:
        jobs = [
            asyncio.create_task(_push_event(event, thumbnail)),
            asyncio.create_task(webhooks.notify_url_event(event, thumbnail)),
        ]
    try:
        await thumbnail
    except Exception:
        # Anything the capture did not handle itself; the alerts above still
        # go out, without the picture.
        log.exception("Thumbnail for event %s failed", event.get("id"))
    for result in await asyncio.gather(*jobs, return_exceptions=True):
        if isinstance(result, Exception):
            log.warning("Alert for event %s failed: %r", event.get("id"), result)


async def send_device_alert(
    kind: str, device_id: str, device_type: str = "camera", battery: object = None
) -> None:
    """Low battery or connection lost, through every configured channel."""
    if kind == "battery" and device_id in low_battery_notified:
        return
    if not alert_rules.should_alert(kind, device_id):
        # Not marked as notified: the battery state is republished
        # regularly, so the alert follows once quiet hours, a snooze or a
        # mute are over.
        return
    if kind == "battery":
        low_battery_notified.add(device_id)
    title = alert_rules.device_title(device_id, device_type)
    if kind == "battery":
        body = f"Battery at {battery}%"
    else:
        body = f"{(device_type or 'camera').title()} offline"
    payload = push.push_payload(
        kind=kind,
        title=title,
        body=body,
        tag=f"device-{device_id}-{kind}",
        url="/",
        camera_id=device_id,
    )
    settings = settings_store.load_settings()
    jobs = [push.send_push(payload)]
    url = str(settings.get("notify_url") or "").strip()
    if url:
        jobs.append(
            webhooks.post_notification(
                url,
                title,
                body,
                tags=[alert_rules.NTFY_TAGS[kind]],
                priority=3,
                click=alert_rules.absolute_url("/", settings),
            )
        )
    for result in await asyncio.gather(*jobs, return_exceptions=True):
        if isinstance(result, Exception):
            log.warning("Device alert failed: %r", result)
        elif isinstance(result, tuple) and not result[0]:
            log.warning("Device alert failed: %s", result[1])
