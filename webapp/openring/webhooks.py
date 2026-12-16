"""ntfy and Gotify notifications."""

import asyncio
import base64
import contextlib
import logging
from typing import Any

import httpx

from openring import alert_rules, httpclient, settings_store, thumbnails

log = logging.getLogger(__name__)

# How long a motion alert to ntfy/Gotify may wait for its picture.
NOTIFY_THUMB_WAIT = 20


# What a send to a user-entered address can fail with: network and HTTP
# trouble, a malformed URL, or text that cannot go into a header.
_SEND_ERRORS = (httpx.HTTPError, httpx.InvalidURL, ValueError, OSError)


def _header_text(text: str) -> str:
    """A header value ntfy reads correctly: HTTP headers are bytes, and a
    camera called "Haustür" arrived as mojibake (or not at all). Non-ASCII is
    sent RFC 2047-encoded, which ntfy decodes."""
    text = " ".join(str(text).split())
    if text.isascii():
        return text
    return f"=?UTF-8?B?{base64.b64encode(text.encode()).decode()}?="


def _gotify_message(
    title: str, body: str, priority: int | None, click: str | None, image_url: str | None
) -> dict[str, Any]:
    message: dict[str, Any] = {"title": title, "message": body, "priority": priority or 5}
    extras: dict[str, Any] = {}
    if click:
        extras["click"] = {"url": click}
    if image_url:
        extras["bigImageUrl"] = image_url
    if extras:
        message["extras"] = {"client::notification": extras}
    return message


def _ntfy_headers(
    title: str,
    tags: list[str] | None,
    priority: int | None,
    click: str | None,
    actions: list[tuple[str, str]] | None,
) -> dict[str, str]:
    headers = {"Title": _header_text(title)}
    if tags:
        headers["Tags"] = ",".join(tags)
    if priority:
        headers["Priority"] = str(priority)
    if click:
        headers["Click"] = click
    if actions:
        headers["Actions"] = "; ".join(f"view, {label}, {link}" for label, link in actions)
    return headers


async def _post_ntfy(
    client: httpx.AsyncClient,
    url: str,
    body: str,
    headers: dict[str, str],
    attachment: bytes | None,
    filename: str,
    attach_url: str | None,
) -> httpx.Response:
    if attach_url:
        # A link the ntfy app fetches itself. Works on any ntfy
        # server, including self-hosted ones that do not accept
        # uploads.
        resp = await client.post(
            url,
            content=body.encode(),
            headers={**headers, "Attach": attach_url, "Filename": filename},
        )
    elif attachment is not None:
        # The picture is the body; the text moves to a header.
        resp = await client.put(
            url,
            content=attachment,
            headers={**headers, "Filename": filename, "Message": _header_text(body)},
        )
    else:
        return await client.post(url, headers=headers, content=body.encode())
    if 400 <= resp.status_code < 500:
        # Self-hosted ntfy refuses attachments (400 "attachments not
        # allowed") unless attachment-cache-dir and base-url are set,
        # which is not the default. The alert matters more than its
        # picture: send it again as text.
        log.warning("ntfy refused the picture (HTTP %s) — sending text only", resp.status_code)
        resp = await client.post(url, headers=headers, content=body.encode())
    return resp


async def post_notification(  # noqa: PLR0913  keyword-only options, one per ntfy/Gotify feature
    url: str,
    title: str,
    body: str,
    *,
    tags: list[str] | None = None,
    priority: int | None = None,
    click: str | None = None,
    actions: list[tuple[str, str]] | None = None,
    attachment: bytes | None = None,
    filename: str = "image.jpg",
    attach_url: str | None = None,
    image_url: str | None = None,
) -> tuple[bool, str]:
    """Deliver one notification to ntfy or Gotify, reporting what happened.

    Gotify is detected by its /message path; anything else is treated as ntfy.
    Returns (ok, detail) so callers can surface a real HTTP status instead of
    failing silently into the log.
    """
    try:
        client = httpclient.http_client()
        if "/message" in url:
            message = _gotify_message(title, body, priority, click, image_url)
            resp = await client.post(url, json=message)
        else:
            headers = _ntfy_headers(title, tags, priority, click, actions)
            resp = await _post_ntfy(client, url, body, headers, attachment, filename, attach_url)
    except _SEND_ERRORS as e:
        return False, f"Could not reach {url.split('/')[2] if '//' in url else url}: {e}"

    if resp.status_code < 300:
        return True, f"HTTP {resp.status_code}"
    return False, f"HTTP {resp.status_code} — {resp.text[:200]}"


async def notify_url_event(
    event: dict[str, Any], thumbnail: "asyncio.Future[bool] | None" = None
) -> None:
    """An event to ntfy/Gotify. Dings go out at once; motion waits briefly
    for its picture, which says far more than "Motion detected"."""
    settings = settings_store.load_settings()
    url = str(settings.get("notify_url") or "").strip()
    if not url:
        return
    kind = alert_rules.event_kind(event)
    device_id = str(event.get("device_id", ""))
    event_id = str(event.get("id", ""))

    image = None
    if kind != "ding" and thumbnail is not None:
        # Waited for, not awaited: the capture carries on past the wait, and
        # a failed one is alerts.process_event's to log.
        await asyncio.wait({thumbnail}, timeout=NOTIFY_THUMB_WAIT)
        if thumbnails.captured(thumbnail):
            with contextlib.suppress(OSError):
                image = await asyncio.to_thread(thumbnails.thumb_path(event_id).read_bytes)

    # Same as Web Push: tapping opens the camera live, the event is a button.
    click = alert_rules.absolute_url(alert_rules.live_link(device_id), settings)
    # Both are None or neither: they hang off the same dashboard_url.
    event_url = alert_rules.absolute_url(alert_rules.event_link(event_id), settings)
    actions = [("See event", event_url)] if click and event_url else None
    image_url = (
        alert_rules.absolute_url(thumbnails.thumbnail_url(event_id), settings)
        if image is not None
        else None
    )
    # Prefer a link ntfy's app can fetch; it needs an address reachable from
    # outside the home network, i.e. the https dashboard URL. Only without
    # one is the picture uploaded.
    linkable = bool(image_url) and image_url.startswith("https://")
    ok, detail = await post_notification(
        url,
        alert_rules.device_title(device_id),
        alert_rules.ALERT_BODIES[kind],
        tags=[alert_rules.NTFY_TAGS[kind]],
        priority=5 if kind == "ding" else 3,
        click=click,
        actions=actions,
        attachment=image if "/message" not in url and not linkable else None,
        attach_url=image_url if "/message" not in url and linkable else None,
        filename=f"{event_id}.jpg",
        image_url=image_url,
    )
    if not ok:
        log.warning("Notification failed: %s", detail)
