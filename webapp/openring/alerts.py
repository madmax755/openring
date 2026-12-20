"""Turning events and device changes into notifications."""

import asyncio
import logging
import time
from typing import Any

from openring import (
    alert_rules,
    event_store,
    push,
    recognition,
    settings_store,
    thumbnails,
    visits,
    webhooks,
)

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


# Don't revive an old alert just because a picture or match finally arrived.
PUSH_UPDATE_WINDOW = 60
# Allow the normal second frame plus a second for matching before sending
# a picture on its own.
PUSH_MATCH_WAIT = recognition.SAMPLE_GAP + 1

# Only the latest alert for a visit can send updates. A ring supersedes motion.
active_alerts: dict[str, _Alert] = {}
# event id → its thumbnail capture while that runs, so a merged part reuses it.
thumb_tasks: dict[str, asyncio.Task[bool]] = {}
# event id → rank of the highest kind an alert was decided for. Bounded: only
# events still inside their merge window matter.
alert_rank: dict[str, int] = {}
ALERT_RANK_ENTRIES = 64


class _Alert:
    def __init__(
        self, visit: dict[str, Any], thumbnail: asyncio.Future[bool], matched: asyncio.Future[None]
    ) -> None:
        self.visit = visit
        # Keep the kind that passed the alert rules, even if a muted ring
        # changes the visit while we wait for the picture.
        self.event = visit.copy()
        self.thumbnail = thumbnail
        self.matched = matched

    def current(self) -> bool:
        return active_alerts.get(self.event["id"]) is self

    def can_update(self) -> bool:
        age = time.time() - thumbnails.event_time(self.event)
        return self.current() and age <= PUSH_UPDATE_WINDOW

    async def send_push(self) -> None:
        # Never wait for a new picture or face match before the initial alert.
        sent_image = self.event.get("thumbnail_url")
        visitors = await recognition.visitor_names(self.visit)
        await push.send_push(push.event_payload(self.event, image=sent_image, visitors=visitors))

        # Usually one silent update can carry both the picture and the name.
        # Give the second frame time to arrive, but don't hold the picture
        # back for a slow camera or inference.
        await asyncio.wait({self.thumbnail})
        if not self.can_update():
            return
        image = self.visit.get("thumbnail_url")
        if image and not sent_image:
            await asyncio.wait({self.matched}, timeout=PUSH_MATCH_WAIT)
            if not self.matched.done() and self.can_update():
                await push.send_push(
                    push.event_payload(self.event, image=image, visitors=visitors, update=True)
                )
                sent_image = image

        await asyncio.wait({self.matched})
        names = await recognition.visitor_names(self.visit)
        if self.can_update() and (names != visitors or image != sent_image):
            await push.send_push(
                push.event_payload(self.event, image=image, visitors=names, update=True)
            )

    async def send_webhook(self) -> None:
        url = str(settings_store.load_settings().get("notify_url") or "").strip()
        if not url:
            return
        if self.event["kind"] != "ding":
            # Motion already waits briefly for a picture. Use the same budget
            # for recognition so the server normally gets one message.
            await asyncio.wait({self.thumbnail, self.matched}, timeout=webhooks.NOTIFY_THUMB_WAIT)
        pending = not self.matched.done()
        visitors = await recognition.visitor_names(self.visit)
        if not self.current():
            return
        await webhooks.notify_url_event(
            self.event, self.thumbnail, visitors=visitors, expected_url=url
        )
        if not pending:
            return

        # ntfy and Gotify don't use Web Push's replacement tag. For a ring
        # or a late match, send just the new information at low priority.
        await asyncio.wait({self.matched})
        names = await recognition.visitor_names(self.visit)
        if names and names != visitors and self.can_update():
            await webhooks.notify_url_event(
                self.event, visitors=names, update=True, expected_url=url
            )


def alert_due(event: dict[str, Any]) -> bool:
    """Whether this event, at its current kind, should alert now.

    An event alerts once per kind it rises to: motion and then the ding of the
    same visit alert twice (the ding replaces the motion notification, same
    tag), a ding and then motion only once, and further motion never again.
    """
    kind = alert_rules.event_kind(event)
    event_id = str(event.get("id", ""))
    rank = visits.KIND_RANK.get(kind, 0)
    if alert_rank.get(event_id, -1) >= rank:
        return False
    alert_rank.pop(event_id, None)
    alert_rank[event_id] = rank
    while len(alert_rank) > ALERT_RANK_ENTRIES:
        del alert_rank[next(iter(alert_rank))]
    return alert_rules.should_alert(kind, event.get("device_id"))


def _thumbnail_for(event: dict[str, Any], *, merged: bool) -> asyncio.Future[bool]:
    """The event's picture: a new capture, or for a merged part the visit's."""
    event_id = str(event.get("id", ""))
    if merged:
        running = thumb_tasks.get(event_id)
        if running is not None:
            return running
        done: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        done.set_result(bool(event.get("thumbnail")))
        return done
    task = asyncio.create_task(thumbnails.capture_thumbnail(event))
    thumb_tasks[event_id] = task

    def forget(finished: asyncio.Task[bool]) -> None:
        if thumb_tasks.get(event_id) is finished:
            del thumb_tasks[event_id]

    task.add_done_callback(forget)
    return task


async def process_event(event: dict[str, Any], *, merged: bool = False) -> None:
    """Everything that follows a motion or ding event, on the event loop.

    `merged`: a later part of the visit raised the event's kind. It may alert
    again, but shares the event's picture instead of taking a second one.
    """
    due = alert_due(event)
    thumbnail = _thumbnail_for(event, merged=merged)
    matched, task = recognition.start_visit(event, thumbnail, merged=merged)
    jobs = [task] if task else []
    alert = None
    if due:
        alert = active_alerts[event["id"]] = _Alert(event, thumbnail, matched)
        jobs.append(asyncio.create_task(alert.send_push()))
        jobs.append(asyncio.create_task(alert.send_webhook()))
    try:
        if not merged:
            try:
                await thumbnail
            except Exception:
                # Anything the capture did not handle itself; the alerts above
                # still go out, without the picture.
                log.exception("Thumbnail for event %s failed", event.get("id"))
        for result in await asyncio.gather(*jobs, return_exceptions=True):
            if isinstance(result, Exception):
                log.warning("Alert for event %s failed: %r", event.get("id"), result)
    finally:
        if alert and alert.current():
            del active_alerts[event["id"]]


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
