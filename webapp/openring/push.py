"""Web Push: VAPID keys, subscriptions and delivery."""

import asyncio
import base64
import ipaddress
import json
import logging
import secrets
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from openring import alert_rules, config, settings_store, storage

log = logging.getLogger(__name__)


# (subscription id, HTTP status, error) for one delivery.
PushResult = tuple[str, int | None, str | None]

PUSH_TIMEOUT = 10


PUSH_TTL_EVENT = 3600  # a ding delivered hours late only confuses


PUSH_TTL_DEVICE = 86400


MAX_PUSH_SUBSCRIPTIONS = 50


PUSH_PAYLOAD_LIMIT = 3000


DEFAULT_VAPID_SUB = "https://github.com/madmax755/ring-off"


_push_lock = threading.Lock()


class _State:
    """Lazily loaded state; `subs` and `vapid` only under _push_lock."""

    def __init__(self) -> None:
        self.subs: list[dict[str, Any]] | None = None
        self.vapid: tuple[bytes, str] | None = None  # (private key PEM, public key b64url)
        # The push pool, and the PUSH_WORKERS it was made with.
        self.executor: ThreadPoolExecutor | None = None
        self.executor_workers = 0


_state = _State()


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def vapid_keys() -> tuple[bytes, str]:
    """The server's VAPID keypair, generated on first use and kept 0600."""
    # cryptography is only loaded for this; most of the time it is not needed.
    from cryptography.exceptions import UnsupportedAlgorithm  # noqa: PLC0415  see above
    from cryptography.hazmat.primitives import serialization  # noqa: PLC0415  see above
    from cryptography.hazmat.primitives.asymmetric import ec  # noqa: PLC0415  see above

    with _push_lock:
        if _state.vapid is not None:
            return _state.vapid
        pem = b""
        try:
            stored = json.loads(config.VAPID_FILE.read_text())
            pem = stored["private_key"].encode()
            key = serialization.load_pem_private_key(pem, None)
        except OSError, ValueError, KeyError, TypeError, AttributeError, UnsupportedAlgorithm:
            # Missing, unreadable, not JSON, no PEM key in it, or an
            # encrypted or unsupported one.
            key = None
        if not isinstance(key, ec.EllipticCurvePrivateKey):
            key = ec.generate_private_key(ec.SECP256R1())
            pem = key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
            public = _b64url(
                key.public_key().public_bytes(
                    serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
                )
            )
            storage.atomic_write(
                config.VAPID_FILE,
                json.dumps({"private_key": pem.decode(), "public_key": public}),
                mode=0o600,
            )
            log.info("Generated a new VAPID key pair for Web Push")
        public = _b64url(
            key.public_key().public_bytes(
                serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
            )
        )
        _state.vapid = (pem, public)
        return _state.vapid


def push_endpoint_allowed(endpoint: str) -> bool:
    """Whether we are willing to POST to this push endpoint.

    Browsers only ever hand out https URLs of public push services. Anything
    else — plain http, an address on this network, a bare container name
    like "go2rtc" — would let whoever holds a session make this server send
    requests into the LAN, so it is refused.
    """
    try:
        parts = urlsplit(endpoint)
        host = (parts.hostname or "").rstrip(".").lower()
        _ = parts.port  # raises on a bad port
    except ValueError:
        return False
    if parts.scheme != "https" or not host:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        # A name: needs a dot, and none of the names reserved for local use.
        return "." in host and not host.endswith(
            (".localhost", ".local", ".internal", ".lan", ".home.arpa")
        )
    return address.is_global


def _valid_subscription(sub: object) -> dict[str, Any] | None:
    """The parts of a PushSubscription.toJSON() we keep, if they are sound.
    Garbage stored here would fail on every single event."""
    if not isinstance(sub, dict):
        return None
    endpoint = sub.get("endpoint")
    keys = sub.get("keys")
    if not isinstance(keys, dict):
        keys = {}
    if not isinstance(endpoint, str) or len(endpoint) > 2048 or not push_endpoint_allowed(endpoint):
        return None
    try:
        p256dh = _b64url_decode(str(keys.get("p256dh", "")))
        auth = _b64url_decode(str(keys.get("auth", "")))
    except ValueError:  # binascii.Error, or not ASCII
        return None
    if len(p256dh) != 65 or p256dh[0] != 4 or len(auth) < 16:
        return None
    return {"endpoint": endpoint, "keys": {"p256dh": keys["p256dh"], "auth": keys["auth"]}}


def _load_push_subs_locked() -> list[dict[str, Any]]:
    if _state.subs is None:
        try:
            stored = json.loads(config.PUSH_FILE.read_text())
        except OSError, ValueError:
            stored = []
        _state.subs = (
            [
                s
                for s in stored
                if isinstance(s, dict) and _valid_subscription(s) and isinstance(s.get("id"), str)
            ]
            if isinstance(stored, list)
            else []
        )
    return _state.subs


def _save_push_subs_locked() -> None:
    try:
        storage.atomic_write(config.PUSH_FILE, json.dumps(_state.subs or []), mode=0o600)
    except OSError as e:
        log.warning("Could not persist push subscriptions: %s", e)


def push_subscriptions() -> list[dict[str, Any]]:
    with _push_lock:
        return [dict(s) for s in _load_push_subs_locked()]


def upsert_subscription(subscription: object, device_name: str) -> str:
    sub = _valid_subscription(subscription)
    if sub is None:
        raise ValueError("Not a valid push subscription")
    name = " ".join(str(device_name or "").split())[:100] or "Unnamed device"
    with _push_lock:
        subs = _load_push_subs_locked()
        existing = next((s for s in subs if s["endpoint"] == sub["endpoint"]), None)
        if existing is not None:
            # Same browser, possibly with rotated keys.
            existing.update(keys=sub["keys"], device_name=name, last_error=None)
            sub_id = existing["id"]
        else:
            sub_id = secrets.token_hex(8)
            subs.append(
                {
                    "id": sub_id,
                    **sub,
                    "device_name": name,
                    "created": datetime.now(UTC).isoformat(),
                    "last_success": None,
                    "last_error": None,
                }
            )
            # Phones re-subscribe now and then; old endpoints nobody removed
            # must not pile up for ever.
            while len(subs) > MAX_PUSH_SUBSCRIPTIONS:
                subs.remove(
                    min(subs, key=lambda s: s.get("last_success") or s.get("created") or "")
                )
        _save_push_subs_locked()
        return sub_id


def remove_subscription(endpoint: str | None = None, sub_id: str | None = None) -> bool:
    with _push_lock:
        subs = _load_push_subs_locked()
        keep = [
            s
            for s in subs
            if not ((endpoint and s["endpoint"] == endpoint) or (sub_id and s["id"] == sub_id))
        ]
        if len(keep) == len(subs):
            return False
        subs[:] = keep
        _save_push_subs_locked()
        return True


def _vapid_sub(settings: dict[str, Any]) -> str:
    base = str(settings.get("dashboard_url") or "").rstrip("/")
    # Push services want an https: (or mailto:) contact; a plain-http
    # dashboard address would get every push rejected.
    return base if base.startswith("https://") else DEFAULT_VAPID_SUB


def _send_one_push(
    sub: dict[str, Any], data: str, ttl: int, urgency: str, pem: bytes, claim_sub: str
) -> PushResult:
    """Deliver one push; runs on a worker thread. → (id, HTTP status, error)."""
    # Imported here: pywebpush pulls in requests and aiohttp, megabytes that
    # an install without push subscribers never needs.
    from cryptography.hazmat.primitives import serialization  # noqa: PLC0415  see above
    from py_vapid import Vapid  # noqa: PLC0415  see above
    from pywebpush import WebPushException, webpush  # noqa: PLC0415  see above

    # no-strict: py_vapid only accepts a bare https://host as `sub`, though
    # RFC 8292 allows any https: URI.
    vapid = Vapid(
        private_key=serialization.load_pem_private_key(pem, None), conf={"no-strict": True}
    )
    try:
        resp = webpush(
            {"endpoint": sub["endpoint"], "keys": sub["keys"]},
            data=data,
            vapid_private_key=vapid,
            # A fresh dict per call: webpush() writes this
            # endpoint's `aud` into it.
            vapid_claims={"sub": claim_sub},
            # (connect, read): a dead host fails fast. pywebpush hands this
            # straight to requests, which takes the pair.
            timeout=(min(5, PUSH_TIMEOUT), PUSH_TIMEOUT),  # ty: ignore[invalid-argument-type]
            ttl=ttl,
            headers={"Urgency": urgency},
        )
        return sub["id"], getattr(resp, "status_code", 201), None
    except WebPushException as e:
        status = getattr(e.response, "status_code", None)
        text = (getattr(e.response, "text", "") or "")[:150]
        return sub["id"], status, f"HTTP {status} {text}".strip() if status else str(e)[:200]
    except (OSError, ValueError, TypeError) as e:
        # Network trouble (requests' errors are OSErrors) or keys the
        # encryption refuses. Anything else is reported the same way by
        # send_push().
        return sub["id"], None, f"{type(e).__name__}: {e}"[:200]


def _record_push_results(results: list[PushResult]) -> None:
    now = datetime.now(UTC).isoformat()
    with _push_lock:
        subs = _load_push_subs_locked()
        by_id = {s["id"]: s for s in subs}
        gone = set()
        for sub_id, status, error in results:
            sub = by_id.get(sub_id)
            if sub is None:
                continue
            if error is None:
                sub["last_success"], sub["last_error"] = now, None
            elif status in (404, 410):
                # The browser unsubscribed or the app was removed.
                gone.add(sub_id)
            else:
                sub["last_error"] = error
        subs[:] = [s for s in subs if s["id"] not in gone]
        _save_push_subs_locked()


def push_payload(  # noqa: PLR0913  keyword-only, one per field the service worker reads
    *,
    kind: str,
    title: str,
    body: str,
    tag: str,
    url: str,
    camera_id: str | None,
    image: str | None = None,
    actions: list[dict[str, str]] | None = None,
    renotify: bool = True,
    require_interaction: bool = False,
    timestamp: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "v": 1,
        "title": title[:120],
        "body": body[:300],
        "tag": tag,
        "url": url,
        "image": image,
        "kind": kind,
        "camera_id": camera_id,
        "timestamp": timestamp or datetime.now(UTC).isoformat(),
        "actions": actions or [],
        "renotify": renotify,
        "require_interaction": require_interaction,
    }
    if len(json.dumps(payload)) > PUSH_PAYLOAD_LIMIT:
        payload["actions"] = []
    return payload


def event_payload(
    event: dict[str, Any],
    image: str | None = None,
    update: bool = False,
    *,
    visitors: list[str] | None = None,
) -> dict[str, Any]:
    kind = alert_rules.event_kind(event)
    device_id = str(event.get("device_id", ""))
    event_id = str(event.get("id", ""))
    # A tap opens the camera live, with the Talk button: after a ring the point
    # is to see and answer whoever is there, and the camera is awake already
    # (the recorder woke it). The event itself is one button away.
    return push_payload(
        kind=kind,
        title=alert_rules.device_title(device_id),
        body=alert_rules.event_body(kind, visitors),
        tag=f"event-{event_id}",
        url=alert_rules.live_link(device_id),
        camera_id=device_id,
        image=image,
        timestamp=event.get("timestamp"),
        actions=[
            {"action": "event", "title": "See event", "url": alert_rules.event_link(event_id)}
        ],
        # Add the picture and visitor names without buzzing a second time.
        renotify=not update,
        require_interaction=kind == "ding",
    )


# Pushes have their own few threads: on the shared default pool a slow or
# dead push service could occupy every worker that DNS lookups, file writes
# and the other to_thread() users need.
PUSH_WORKERS = 4


# Beyond requests' own timeouts (which do not bound e.g. a hanging DNS
# lookup), how long one send may run before it is reported as failed.
PUSH_SEND_MARGIN = 5


def _push_pool() -> ThreadPoolExecutor:
    executor = _state.executor
    if executor is None or _state.executor_workers != PUSH_WORKERS:
        if executor is not None:
            executor.shutdown(wait=False)
        executor = ThreadPoolExecutor(PUSH_WORKERS, thread_name_prefix="webpush")
        _state.executor, _state.executor_workers = executor, PUSH_WORKERS
    return executor


async def _run_push[T](fn: Callable[..., T], *args: object) -> T:
    """fn(*args) on the push pool, timed from when it starts running.

    Timing the whole wait instead counted the time spent queued behind other
    sends, so one slow device made every healthy one behind it "time out".
    """
    loop = asyncio.get_running_loop()
    started = asyncio.Event()

    def job() -> T:
        loop.call_soon_threadsafe(started.set)
        return fn(*args)

    future = loop.run_in_executor(_push_pool(), job)
    waiting = asyncio.ensure_future(started.wait())
    try:
        await asyncio.wait({waiting, future}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        waiting.cancel()
    # Shielded: the thread cannot be interrupted anyway, and its result is
    # simply dropped if it arrives too late.
    return await asyncio.wait_for(asyncio.shield(future), PUSH_TIMEOUT + PUSH_SEND_MARGIN)


async def send_push(payload: dict[str, Any], endpoint: str | None = None) -> dict[str, Any]:
    """Deliver to every subscribed device (or one), off the event loop."""
    subs = await asyncio.to_thread(push_subscriptions)
    if endpoint is not None:
        subs = [s for s in subs if s["endpoint"] == endpoint]
    if not subs:
        return {"sent": 0, "failed": 0, "errors": []}
    pem, _ = await asyncio.to_thread(vapid_keys)
    data = json.dumps(payload, separators=(",", ":"))
    ttl = PUSH_TTL_EVENT if payload.get("kind") in ("ding", "motion", "person") else PUSH_TTL_DEVICE
    urgency = "high" if payload.get("kind") in ("ding", "person") else "normal"
    claim_sub = _vapid_sub(settings_store.load_settings())

    async def one(sub: dict[str, Any]) -> PushResult:
        # Whatever one device's send raises is recorded on it and logged
        # below; the others still get theirs.
        try:
            return await _run_push(_send_one_push, sub, data, ttl, urgency, pem, claim_sub)
        except Exception as e:  # noqa: BLE001  reported per device, see above
            return sub["id"], None, f"{type(e).__name__}: {e}"[:200]

    results = await asyncio.gather(*(one(s) for s in subs))
    await asyncio.to_thread(_record_push_results, results)
    names = {s["id"]: s["device_name"] for s in subs}
    errors = [f"{names.get(i, i)}: {err}" for i, _, err in results if err]
    for message in errors:
        log.warning("Web Push failed — %s", message)
    return {"sent": len(results) - len(errors), "failed": len(errors), "errors": errors}
