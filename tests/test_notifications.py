"""Alerts that are worth getting: the rule deciding who is told and when,
event thumbnails, Web Push and ntfy/Gotify.

Nothing here touches the network: Web Push goes to a local fake push service
(and the payload is decrypted with a real subscription key pair, as a browser
would), ntfy and Gotify to a local fake server, go2rtc to a stub client.
"""

import asyncio
import base64
import json
import os
import secrets
import stat
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import httpx
import pytest

from openring import (
    alert_rules,
    alerts,
    background,
    config,
    event_store,
    faces,
    recognition,
    settings_store,
    storage,
    thumbnails,
    webhooks,
    ws_hub,
)
from openring import push as push_mod
from openring.routes import auth as auth_routes

JPEG = b"\xff\xd8\xff\xe0" + b"event picture" * 20
OLD_JPEG = b"\xff\xd8\xff\xe0" + b"minutes old" * 20
STREAMS = "streams:\n  front: rtsp://ring-mqtt:8554/abc_live\n"


def client(app):
    from fastapi.testclient import TestClient

    return TestClient(app)  # no context manager: skips lifespan/MQTT


def lock(app):
    asyncio.run(auth_routes.set_password(auth_routes.SetPasswordRequest(password="hunter22")))


def settings(app, **values):
    settings_store.save_settings({**settings_store.load_settings(), **values})


def streams(app, text=STREAMS):
    config.GO2RTC_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    config.GO2RTC_CONFIG.write_text(text)


# ── Local fake servers ────────────────────────────────────────────────────────


class FakeServer:
    """A small HTTP server recording every request. `status` maps a path to
    the status to answer with (default 201); `answers`, if not empty, gives
    the status for the next requests in turn and takes precedence."""

    def __init__(self):
        self.requests: list[dict] = []
        self.status: dict[str, int] = {}
        self.answers: list[int] = []
        self.received = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _handle(self):
                length = int(self.headers.get("content-length") or 0)
                body = self.rfile.read(length) if length else b""
                outer.requests.append(
                    {
                        "method": self.command,
                        "path": self.path,
                        "headers": dict(self.headers),
                        "body": body,
                    }
                )
                code = (
                    outer.answers.pop(0)
                    if outer.answers
                    else outer.status.get(urlsplit(self.path).path, 201)
                )
                self.send_response(code)
                self.send_header("content-length", "2")
                self.end_headers()
                self.wfile.write(b"ok")
                outer.received.set()

            do_POST = do_PUT = _handle

            def log_message(self, format, *args):  # noqa: A002  BaseHTTPRequestHandler's signature
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def server(app, monkeypatch):
    # The fake push service is plain http on loopback, which real
    # subscriptions are not allowed to be (see test_push_endpoints_*).
    monkeypatch.setattr(push_mod, "push_endpoint_allowed", lambda endpoint: True)
    servers = []

    def make():
        s = FakeServer()
        servers.append(s)
        return s

    yield make
    for s in servers:
        s.stop()


class Browser:
    """A push subscription with a real key pair, so payloads can be decrypted
    exactly as the browser would."""

    def __init__(self, endpoint):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        self.key = ec.generate_private_key(ec.SECP256R1())
        self.auth = secrets.token_bytes(16)
        public = self.key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        self.subscription = {
            "endpoint": endpoint,
            "expirationTime": None,
            "keys": {"p256dh": b64url(public), "auth": b64url(self.auth)},
        }

    def decrypt(self, body: bytes) -> dict:
        import http_ece

        return json.loads(
            http_ece.decrypt(body, private_key=self.key, auth_secret=self.auth, version="aes128gcm")
        )


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def subscribe(app, browser, name="Pixel 8"):
    r = client(app).post(
        "/api/push/subscribe", json={"subscription": browser.subscription, "device_name": name}
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


# ── The rule ──────────────────────────────────────────────────────────────────

LOCAL = timezone(timedelta(hours=1))


def at(hour, minute=0):
    return datetime(2026, 12, 16, hour, minute, tzinfo=LOCAL)


def allowed(app, kind, device="cam1", now=None, last=None, **overrides):
    rules = {**settings_store.SETTINGS_DEFAULTS, **overrides}
    return alert_rules.alert_allowed(kind, device, rules, now or at(12), last)


@pytest.mark.parametrize("kind", ["ding", "motion", "person", "battery", "offline", "test"])
def test_every_kind_alerts_by_default(app, kind):
    assert allowed(app, kind) is True


def test_an_unknown_kind_never_alerts(app):
    assert allowed(app, "fire") is False


@pytest.mark.parametrize(
    ("kind", "setting"),
    [
        ("ding", "notify_on_ding"),
        ("motion", "notify_on_motion"),
        ("battery", "notify_on_low_battery"),
        ("offline", "notify_on_connection_lost"),
    ],
)
def test_each_kind_has_its_switch(app, kind, setting):
    assert allowed(app, kind, **{setting: False}) is False


def test_people_are_reported_even_with_motion_alerts_off(app):
    assert allowed(app, "person", notify_on_motion=False) is True
    assert allowed(app, "motion", notify_on_motion=False) is False


def test_a_person_is_still_motion_when_person_alerts_are_off(app):
    assert allowed(app, "person", notify_on_person=False) is True
    assert allowed(app, "person", notify_on_person=False, notify_on_motion=False) is False


@pytest.mark.parametrize("kind", ["ding", "motion", "person", "battery", "offline"])
def test_a_muted_camera_never_alerts(app, kind):
    assert allowed(app, kind, notify_muted_cameras=["cam1"]) is False
    assert allowed(app, kind, device="cam2", notify_muted_cameras=["cam1"]) is True


@pytest.mark.parametrize("kind", ["ding", "motion", "person", "battery", "offline"])
def test_snooze_silences_everything_including_the_doorbell(app, kind):
    now = at(12)
    assert allowed(app, kind, now=now, notify_snooze_until=now.timestamp() + 60) is False
    assert allowed(app, kind, now=now, notify_snooze_until=now.timestamp()) is True
    assert allowed(app, kind, now=now, notify_snooze_until=now.timestamp() - 60) is True


def test_a_test_notification_ignores_every_rule(app):
    now = at(23)
    assert (
        allowed(
            app,
            "test",
            now=now,
            notify_snooze_until=now.timestamp() + 60,
            notify_muted_cameras=["cam1"],
            quiet_hours_enabled=True,
        )
        is True
    )


QUIET = {"quiet_hours_enabled": True, "quiet_hours_start": "22:00", "quiet_hours_end": "07:00"}


@pytest.mark.parametrize(
    ("hour", "minute", "quiet"),
    [
        (22, 0, True),
        (23, 30, True),
        (0, 0, True),
        (3, 0, True),
        (6, 59, True),
        (7, 0, False),
        (12, 0, False),
        (21, 59, False),
    ],
)
def test_quiet_hours_wrap_midnight(app, hour, minute, quiet):
    assert allowed(app, "motion", now=at(hour, minute), **QUIET) is (not quiet)
    assert (
        alert_rules.in_quiet_hours({**settings_store.SETTINGS_DEFAULTS, **QUIET}, at(hour, minute))
        is quiet
    )


@pytest.mark.parametrize(("hour", "quiet"), [(12, False), (13, True), (14, True), (15, False)])
def test_quiet_hours_within_one_day(app, hour, quiet):
    rules = {**QUIET, "quiet_hours_start": "13:00", "quiet_hours_end": "15:00"}
    assert allowed(app, "motion", now=at(hour), **rules) is (not quiet)


def test_quiet_hours_use_local_time(app):
    """The hour that counts is the local one: 21:30 UTC is 22:30 at UTC+1,
    inside 22:00 to 07:00 there, though not in UTC."""
    late = datetime(2026, 12, 16, 21, 30, tzinfo=UTC).astimezone(LOCAL)  # 22:30
    early = datetime(2026, 12, 16, 20, 30, tzinfo=UTC).astimezone(LOCAL)  # 21:30
    assert allowed(app, "motion", now=late, **QUIET) is False
    assert allowed(app, "motion", now=early, **QUIET) is True


def test_the_doorbell_can_ring_through_quiet_hours(app):
    assert allowed(app, "ding", now=at(23), **QUIET) is True
    assert allowed(app, "ding", now=at(23), quiet_hours_allow_ding=False, **QUIET) is False


@pytest.mark.parametrize("kind", ["motion", "person", "battery", "offline"])
def test_quiet_hours_hold_back_everything_else(app, kind):
    assert allowed(app, kind, now=at(23), **QUIET) is False


@pytest.mark.parametrize(
    ("start", "end"),
    [("07:00", "07:00"), ("25:00", "07:00"), ("", "07:00"), (None, "07:00"), ("7", "8")],
)
def test_empty_or_broken_quiet_hours_are_no_quiet_hours(app, start, end):
    rules = {**QUIET, "quiet_hours_start": start, "quiet_hours_end": end}
    assert allowed(app, "motion", now=at(23), **rules) is True


def test_quiet_hours_are_off_unless_enabled(app):
    assert allowed(app, "motion", now=at(23), **{**QUIET, "quiet_hours_enabled": False}) is True


def test_motion_cooldown(app):
    now = at(12)
    four_min = now.timestamp() - 240
    five_min = now.timestamp() - 300
    assert allowed(app, "motion", now=now, last=four_min) is False
    assert allowed(app, "person", now=now, last=four_min) is False
    assert allowed(app, "motion", now=now, last=five_min) is True
    assert allowed(app, "motion", now=now, last=four_min, notify_motion_cooldown=0) is True
    assert (
        allowed(app, "motion", now=now, last=now.timestamp() - 3000, notify_motion_cooldown=60)
        is False
    )
    assert allowed(app, "motion", now=now, last=None) is True


@pytest.mark.parametrize("kind", ["ding", "battery", "offline"])
def test_the_cooldown_is_for_motion_only(app, kind):
    now = at(12)
    assert allowed(app, kind, now=now, last=now.timestamp() - 1) is True


def test_a_broken_cooldown_setting_falls_back_to_the_default(app):
    now = at(12)
    assert (
        allowed(app, "motion", now=now, last=now.timestamp() - 60, notify_motion_cooldown="soon")
        is False
    )


def test_the_cooldown_is_per_camera_and_starts_only_when_alerting(app):
    now = at(12)
    assert alert_rules.should_alert("motion", "cam1", now) is True
    assert alert_rules.should_alert("motion", "cam1", now + timedelta(minutes=1)) is False
    assert alert_rules.should_alert("person", "cam1", now + timedelta(minutes=2)) is False
    assert alert_rules.should_alert("motion", "cam2", now + timedelta(minutes=1)) is True
    assert alert_rules.should_alert("ding", "cam1", now + timedelta(minutes=1)) is True
    assert alert_rules.should_alert("motion", "cam1", now + timedelta(minutes=5)) is True

    # Held back by quiet hours: no alert, so no cooldown either.
    settings(app, **QUIET)
    assert alert_rules.should_alert("motion", "cam3", at(23)) is False
    assert "cam3" not in alert_rules._last_motion_alert


# ── Settings and snooze ───────────────────────────────────────────────────────

NEW_KEYS = {
    "notify_on_person": True,
    "notify_motion_cooldown": 5,
    "quiet_hours_enabled": False,
    "quiet_hours_start": "22:00",
    "quiet_hours_end": "07:00",
    "quiet_hours_allow_ding": True,
    "notify_muted_cameras": [],
    "notify_snooze_until": 0,
    "dashboard_url": "",
    "quiet_hours_tz": "",
}


def test_new_settings_are_returned_with_their_defaults(app):
    body = client(app).get("/api/settings").json()
    assert {k: body[k] for k in NEW_KEYS} == NEW_KEYS


def test_new_settings_can_be_saved(app):
    session = client(app)
    r = session.post(
        "/api/settings",
        json={
            "notify_on_person": False,
            "notify_motion_cooldown": 10,
            "quiet_hours_enabled": True,
            "quiet_hours_start": "23:15",
            "quiet_hours_end": "06:30",
            "quiet_hours_allow_ding": False,
            "notify_muted_cameras": ["b", "a", "a", ""],
            "notify_snooze_until": 1800000000,
            "quiet_hours_tz": "Europe/Berlin",
            "dashboard_url": " https://ringoff.tail1234.ts.net/ ",
        },
    )
    assert r.status_code == 200
    body = session.get("/api/settings").json()
    assert {k: body[k] for k in NEW_KEYS} == {
        "notify_on_person": False,
        "notify_motion_cooldown": 10,
        "quiet_hours_enabled": True,
        "quiet_hours_start": "23:15",
        "quiet_hours_end": "06:30",
        "quiet_hours_allow_ding": False,
        "notify_muted_cameras": ["a", "b"],
        "notify_snooze_until": 1800000000,
        "dashboard_url": "https://ringoff.tail1234.ts.net",
        "quiet_hours_tz": "Europe/Berlin",
    }


def test_missing_new_settings_are_left_unchanged(app):
    """An older client posts only the keys it knows."""
    session = client(app)
    session.post("/api/settings", json={"quiet_hours_enabled": True, "notify_muted_cameras": ["x"]})
    session.post("/api/settings", json={"notify_url": "https://ntfy.sh/t"})
    body = session.get("/api/settings").json()
    assert body["quiet_hours_enabled"] is True
    assert body["notify_muted_cameras"] == ["x"]
    assert body["notify_url"] == "https://ntfy.sh/t"


def test_the_cooldown_is_clamped(app):
    session = client(app)
    session.post("/api/settings", json={"notify_motion_cooldown": -3})
    assert session.get("/api/settings").json()["notify_motion_cooldown"] == 0
    session.post("/api/settings", json={"notify_motion_cooldown": 99999})
    assert session.get("/api/settings").json()["notify_motion_cooldown"] == 1440


@pytest.mark.parametrize("value", ["24:00", "7:00", "07:60", "noon"])
def test_bad_times_are_refused(app, value):
    assert client(app).post("/api/settings", json={"quiet_hours_start": value}).status_code == 422


@pytest.mark.parametrize("value", ["ringoff.ts.net", "ftp://x", "https://x/?a=1"])
def test_bad_dashboard_urls_are_refused(app, value):
    assert client(app).post("/api/settings", json={"dashboard_url": value}).status_code == 400


def test_the_dashboard_url_can_be_cleared(app):
    session = client(app)
    session.post("/api/settings", json={"dashboard_url": "https://a.example"})
    session.post("/api/settings", json={"dashboard_url": ""})
    assert session.get("/api/settings").json()["dashboard_url"] == ""


def test_snooze_and_unsnooze(app):
    session = client(app)
    before = int(time.time())
    until = session.post("/api/notify/snooze", json={"minutes": 60}).json()["snooze_until"]
    assert before + 3600 <= until <= int(time.time()) + 3600
    assert settings_store.load_settings()["notify_snooze_until"] == until
    assert alert_rules.should_alert("ding", "cam1") is False

    assert session.post("/api/notify/snooze", json={"minutes": 0}).json() == {"snooze_until": 0}
    assert alert_rules.should_alert("ding", "cam1") is True


def test_snooze_is_capped_at_a_week(app):
    until = client(app).post("/api/notify/snooze", json={"minutes": 10**9}).json()["snooze_until"]
    assert until <= time.time() + 7 * 86400 + 5


def test_the_new_routes_need_a_session(app):
    lock(app)
    session = client(app)
    assert session.post("/api/notify/snooze", json={"minutes": 1}).status_code == 401
    for path in ("/api/push/key", "/api/push/devices", "/api/events/x/thumbnail"):
        assert session.get(path).status_code == 401, path


# ── Event thumbnails ──────────────────────────────────────────────────────────


class Go2rtc:
    """Stands in for the HTTP client towards go2rtc's /api/frame.jpeg."""

    def __init__(self, app, monkeypatch, answer=lambda: (200, JPEG)):
        self.calls = []
        self.answer = answer
        outer = self

        class Response:
            def __init__(self, status, content):
                self.status_code, self.content = status, content

        class Client:
            async def get(self, url, params=None, timeout=None, **kw):
                outer.calls.append((url, params))
                result = outer.answer()
                if asyncio.iscoroutine(result):
                    result = await result
                if isinstance(result, Exception):
                    raise result
                return Response(*result)

            async def aclose(self):
                pass

        monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: Client())


@pytest.fixture
def fast(app, monkeypatch):
    """Waits short enough for tests."""
    monkeypatch.setattr(config, "STREAM_WAKE_TIMEOUT", 1.5)
    monkeypatch.setattr(thumbnails, "THUMB_POLL", 0.02)
    monkeypatch.setattr(thumbnails, "THUMB_SNAPSHOT_WAIT", 0.4)
    monkeypatch.setattr(thumbnails, "THUMB_FRAME_TIMEOUT", 0.5)


@pytest.fixture
def updates(app, monkeypatch):
    sent = []

    async def broadcast(message):
        sent.append(message)

    monkeypatch.setattr(ws_hub, "broadcast", broadcast)
    return sent


def new_event(app, kind="motion", device_id="abc", seconds_ago=0, **extra):
    event = {
        "id": uuid.uuid4().__str__(),
        "device_id": device_id,
        "location_id": "loc",
        "kind": kind,
        "person_detected": False,
        "thumbnail": False,
        "timestamp": datetime.fromtimestamp(time.time() - seconds_ago, UTC).isoformat(),
        **extra,
    }
    event_store.events.insert(0, event)
    return event


def test_a_new_event_starts_without_a_thumbnail(app, mqtt_handler, monkeypatch):
    scheduled = []
    monkeypatch.setattr(background, "schedule", lambda coro: scheduled.append(coro) or coro.close())
    mqtt_handler("ring/loc/camera/abc/ding/state", "ON")
    assert event_store.events[0]["thumbnail"] is False
    assert [c.__name__ for c in scheduled] == ["broadcast", "process_event"]


def test_a_frame_is_taken_once_the_stream_is_active(app, fast, updates, monkeypatch, mqtt_handler):
    streams(app)
    go2rtc = Go2rtc(app, monkeypatch)
    event = new_event(app)

    async def run():
        task = asyncio.create_task(thumbnails.capture_thumbnail(event))
        await asyncio.sleep(0.2)
        assert go2rtc.calls == [], "no frame before the stream is up"
        mqtt_handler("ring/loc/camera/abc/stream/attributes", json.dumps({"status": "activating"}))
        await asyncio.sleep(0.1)
        assert go2rtc.calls == []
        mqtt_handler("ring/loc/camera/abc/stream/attributes", json.dumps({"status": "active"}))
        return await task

    assert asyncio.run(run()) is True
    assert go2rtc.calls == [(f"{config.GO2RTC_URL}/api/frame.jpeg", {"src": "front"})]
    assert thumbnails.thumb_path(event["id"]).read_bytes() == JPEG
    assert event["thumbnail"] is True
    assert event["thumbnail_url"] == thumbnails.thumbnail_url(event["id"])
    assert updates == [{"type": "event_update", "data": event}]
    storage.flush_pending_writes()
    assert json.loads(config.EVENTS_FILE.read_text())[0]["thumbnail"] is True


def test_an_already_active_stream_is_used_at_once(app, fast, updates, monkeypatch):
    streams(app)
    settings(app, record_motion=False)  # a viewer is watching instead
    event_store.stream_statuses["abc"] = "active"
    go2rtc = Go2rtc(app, monkeypatch)
    event = new_event(app)
    assert asyncio.run(thumbnails.capture_thumbnail(event)) is True
    assert len(go2rtc.calls) == 1


def test_the_camera_is_not_woken_just_for_a_thumbnail(app, fast, updates, monkeypatch):
    """Recording off for this kind, nobody watching: fetching a frame would
    wake a battery camera for nothing."""
    streams(app)
    settings(app, record_motion=False)
    go2rtc = Go2rtc(app, monkeypatch)
    event = new_event(app)

    assert asyncio.run(thumbnails.capture_thumbnail(event)) is False
    assert go2rtc.calls == []
    assert event["thumbnail"] is False
    assert updates == []


def test_whether_to_wake_follows_the_events_kind(app):
    streams(app)
    settings(app, record_motion=True, record_ding=False)
    assert thumbnails.stream_will_be_up("abc", "motion") is True
    assert thumbnails.stream_will_be_up("abc", "ding") is False
    event_store.stream_statuses["abc"] = "activating"
    assert thumbnails.stream_will_be_up("abc", "ding") is True


def test_without_a_wake_a_fresh_snapshot_is_used(app, fast, updates, monkeypatch, mqtt_handler):
    streams(app)
    settings(app, record_motion=False)
    go2rtc = Go2rtc(app, monkeypatch)
    event = new_event(app)

    async def run():
        task = asyncio.create_task(thumbnails.capture_thumbnail(event))
        await asyncio.sleep(0.1)
        mqtt_handler("ring/loc/camera/abc/snapshot/image", JPEG)  # arrives after the event
        return await task

    monkeypatch.setattr(background, "schedule", lambda coro: coro.close())
    assert asyncio.run(run()) is True
    assert go2rtc.calls == []
    assert thumbnails.thumb_path(event["id"]).read_bytes() == JPEG


def test_a_stale_snapshot_is_never_used(app, fast, updates):
    event_store.snapshots["abc"] = OLD_JPEG
    thumbnails.snapshot_times["abc"] = time.time() - 120
    event = new_event(app)
    assert asyncio.run(thumbnails.capture_thumbnail(event)) is False
    assert not thumbnails.thumb_path(event["id"]).exists()


def test_a_snapshot_from_just_before_the_event_counts(app, fast, updates):
    event_store.snapshots["abc"] = JPEG
    thumbnails.snapshot_times["abc"] = time.time() - 8
    event = new_event(app)
    assert asyncio.run(thumbnails.capture_thumbnail(event)) is True


def test_a_stream_that_never_comes_up_falls_back_to_a_fresh_snapshot(
    app, fast, updates, monkeypatch
):
    streams(app)
    go2rtc = Go2rtc(app, monkeypatch)
    event_store.snapshots["abc"] = JPEG
    thumbnails.snapshot_times["abc"] = time.time()
    event = new_event(app)

    started = time.monotonic()
    assert asyncio.run(thumbnails.capture_thumbnail(event)) is True
    assert time.monotonic() - started >= 1.4, "it waits for the stream first"
    assert go2rtc.calls == []


def test_a_stream_that_never_comes_up_and_no_snapshot_means_no_thumbnail(
    app, fast, updates, monkeypatch
):
    streams(app)
    Go2rtc(app, monkeypatch)
    event = new_event(app)
    assert asyncio.run(thumbnails.capture_thumbnail(event)) is False
    assert event["thumbnail"] is False


@pytest.mark.parametrize(
    "answer",
    [
        lambda: (500, b"error"),
        lambda: (200, b"<html>not a picture</html>"),
        lambda: OSError("go2rtc down"),
    ],
)
def test_go2rtc_failures_fall_back_to_a_fresh_snapshot(app, fast, updates, monkeypatch, answer):
    streams(app)
    event_store.stream_statuses["abc"] = "active"
    go2rtc = Go2rtc(app, monkeypatch, answer)
    event_store.snapshots["abc"] = OLD_JPEG
    thumbnails.snapshot_times["abc"] = time.time()
    event = new_event(app)

    assert asyncio.run(thumbnails.capture_thumbnail(event)) is True
    assert 1 <= len(go2rtc.calls) <= thumbnails.THUMB_FRAME_ATTEMPTS
    assert thumbnails.thumb_path(event["id"]).read_bytes() == OLD_JPEG


def test_a_hanging_go2rtc_is_given_up_on(app, fast, updates, monkeypatch):
    streams(app)
    event_store.stream_statuses["abc"] = "active"

    async def hang():
        await asyncio.sleep(30)

    Go2rtc(app, monkeypatch, hang)
    event = new_event(app)
    started = time.monotonic()
    assert asyncio.run(thumbnails.capture_thumbnail(event)) is False
    assert time.monotonic() - started < 5


def test_a_second_try_can_succeed(app, fast, updates, monkeypatch):
    streams(app)
    event_store.stream_statuses["abc"] = "active"
    answers = [(404, b""), (200, JPEG)]
    go2rtc = Go2rtc(app, monkeypatch, lambda: answers.pop(0))
    monkeypatch.setattr(config, "STREAM_WAKE_TIMEOUT", 5)
    assert asyncio.run(thumbnails.capture_thumbnail(new_event(app))) is True
    assert len(go2rtc.calls) == 2


def test_an_event_that_left_the_feed_keeps_no_picture(app, fast, updates):
    event_store.snapshots["abc"] = JPEG
    thumbnails.snapshot_times["abc"] = time.time()
    event = new_event(app)
    event_store.events.clear()  # pushed out meanwhile
    assert asyncio.run(thumbnails.capture_thumbnail(event)) is False
    assert not thumbnails.thumb_path(event["id"]).exists()
    assert updates == []


def test_old_thumbnails_are_pruned_with_the_feed(app):
    config.THUMB_DIR.mkdir(parents=True)
    kept, dropped = new_event(app), new_event(app)
    thumbnails.thumb_path(kept["id"]).write_bytes(JPEG)
    thumbnails.thumb_path(dropped["id"]).write_bytes(JPEG)
    event_store.events.remove(dropped)

    event_store.save_events()
    storage.flush_pending_writes()

    assert thumbnails.thumb_path(kept["id"]).exists()
    assert not thumbnails.thumb_path(dropped["id"]).exists()


def test_thumbnails_follow_the_event_cap(app, mqtt_handler, monkeypatch):
    monkeypatch.setattr(event_store, "MAX_EVENTS", 3)
    monkeypatch.setattr(background, "schedule", lambda coro: coro.close())
    config.THUMB_DIR.mkdir(parents=True)
    for _ in range(5):
        mqtt_handler("ring/loc/camera/abc/motion/state", "ON")
        thumbnails.thumb_path(event_store.events[0]["id"]).write_bytes(JPEG)
    storage.flush_pending_writes()
    assert sorted(p.stem for p in config.THUMB_DIR.iterdir()) == sorted(
        e["id"] for e in event_store.events
    )


def test_startup_removes_orphans_and_repairs_the_feed(app):
    config.THUMB_DIR.mkdir(parents=True)
    with_file = new_event(app, thumbnail=True, thumbnail_url="/public/thumb/x.jpg?sig=stale")
    without_file = new_event(app, thumbnail=True, thumbnail_url="/public/thumb/y.jpg?sig=old")
    thumbnails.thumb_path(with_file["id"]).write_bytes(JPEG)
    (config.THUMB_DIR / "orphan.jpg").write_bytes(JPEG)
    young_tmp = config.THUMB_DIR / ".young.jpg.1.tmp"
    old_tmp = config.THUMB_DIR / ".old.jpg.1.tmp"
    young_tmp.write_bytes(b"x")
    old_tmp.write_bytes(b"x")
    os.utime(old_tmp, (time.time() - 7200, time.time() - 7200))

    alerts.init_notifications()

    assert sorted(p.name for p in config.THUMB_DIR.iterdir()) == sorted(
        [f"{with_file['id']}.jpg", young_tmp.name]
    )
    assert with_file["thumbnail_url"] == thumbnails.thumbnail_url(with_file["id"])
    assert without_file["thumbnail"] is False
    assert "thumbnail_url" not in without_file


# ── Thumbnail routes ──────────────────────────────────────────────────────────


@pytest.fixture
def picture(app):
    event = new_event(app, thumbnail=True)
    config.THUMB_DIR.mkdir(parents=True, exist_ok=True)
    thumbnails.thumb_path(event["id"]).write_bytes(JPEG)
    event["thumbnail_url"] = thumbnails.thumbnail_url(event["id"])
    return event


def test_the_thumbnail_is_served_with_long_caching_and_an_etag(app, picture):
    session = client(app)
    r = session.get(f"/api/events/{picture['id']}/thumbnail", headers={"accept-encoding": "gzip"})
    assert r.status_code == 200
    assert r.content == JPEG
    assert r.headers["content-type"] == "image/jpeg"
    assert r.headers["cache-control"] == "private, max-age=86400"
    assert "content-encoding" not in r.headers
    again = session.get(
        f"/api/events/{picture['id']}/thumbnail", headers={"if-none-match": r.headers["etag"]}
    )
    assert again.status_code == 304
    assert again.content == b""


def test_a_missing_thumbnail_is_a_404(app):
    assert client(app).get("/api/events/nope/thumbnail").status_code == 404
    assert client(app).get("/api/events/..%2F..%2Fsettings/thumbnail").status_code == 404


def test_the_thumbnail_needs_a_session(app, picture):
    lock(app)
    assert client(app).get(f"/api/events/{picture['id']}/thumbnail").status_code == 401


def test_the_signed_url_works_without_a_session(app, picture):
    lock(app)
    r = client(app).get(picture["thumbnail_url"], headers={"accept-encoding": "gzip"})
    assert r.status_code == 200
    assert r.content == JPEG
    assert r.headers["content-type"] == "image/jpeg"
    assert r.headers["cache-control"] == "private, max-age=86400"
    assert "content-encoding" not in r.headers


def test_the_signature_has_the_specified_form(app, picture):
    import hashlib
    import hmac

    expected = hmac.new(
        config.SECRET_FILE.read_bytes(), picture["id"].encode(), hashlib.sha256
    ).hexdigest()[:32]
    assert picture["thumbnail_url"] == f"/public/thumb/{picture['id']}.jpg?sig={expected}"


@pytest.mark.parametrize(
    "query", ["", "?sig=", "?sig=0123456789abcdef0123456789abcdef", "?other=1"]
)
def test_a_bad_or_missing_signature_is_refused(app, picture, query):
    lock(app)
    assert client(app).get(f"/public/thumb/{picture['id']}.jpg{query}").status_code == 403


def test_one_events_signature_does_not_open_another(app, picture):
    other = new_event(app)
    thumbnails.thumb_path(other["id"]).write_bytes(JPEG)
    sig = picture["thumbnail_url"].split("sig=")[1]
    assert client(app).get(f"/public/thumb/{other['id']}.jpg?sig={sig}").status_code == 403


def test_a_signed_url_for_a_missing_picture_is_a_404(app):
    lock(app)
    assert client(app).get(thumbnails.thumbnail_url("gone-event")).status_code == 404


@pytest.mark.parametrize("path", ["/public/thumb/x.png?sig=a", "/public/thumb/..%2Fsecret.key"])
def test_only_thumbnails_live_under_public(app, path):
    assert client(app).get(path).status_code == 404


def test_public_is_the_only_new_hole(app, picture):
    """/public/ needs no session; everything around it still does."""
    lock(app)
    session = client(app)
    for path in (
        "/api/events",
        "/api/settings",
        "/api/push/devices",
        f"/api/events/{picture['id']}/thumbnail",
        "/api/public/thumb/x.jpg",
    ):
        assert session.get(path).status_code == 401, path
    assert session.get(picture["thumbnail_url"]).status_code == 200


def test_the_secret_is_private_and_stable(app, picture):
    assert len(config.SECRET_FILE.read_bytes()) == 32
    assert stat.S_IMODE(config.SECRET_FILE.stat().st_mode) == 0o600
    url = thumbnails.thumbnail_url(picture["id"])
    thumbnails._state.secret = None  # a restart
    assert thumbnails.thumbnail_url(picture["id"]) == url


def test_a_damaged_secret_is_replaced(app):
    config.SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)
    config.SECRET_FILE.write_bytes(b"short")
    assert len(thumbnails.server_secret()) == 32
    assert config.SECRET_FILE.read_bytes() == thumbnails.server_secret()


# ── Web Push: keys and subscriptions ──────────────────────────────────────────


def test_the_public_key_is_an_uncompressed_p256_point(app):
    key = client(app).get("/api/push/key").json()["public_key"]
    assert "=" not in key
    raw = unb64url(key)
    assert len(raw) == 65
    assert raw[0] == 4
    assert stat.S_IMODE(config.VAPID_FILE.stat().st_mode) == 0o600


def test_the_key_pair_survives_a_restart(app):
    first = client(app).get("/api/push/key").json()["public_key"]
    push_mod._state.vapid = None
    assert client(app).get("/api/push/key").json()["public_key"] == first


def test_a_damaged_key_file_is_regenerated(app):
    config.VAPID_FILE.parent.mkdir(parents=True, exist_ok=True)
    config.VAPID_FILE.write_text("{nope")
    assert len(unb64url(client(app).get("/api/push/key").json()["public_key"])) == 65


def test_subscribing_lists_the_device_without_its_secrets(app):
    browser = Browser("https://fcm.googleapis.com/fcm/send/abc123")
    sub_id = subscribe(app, browser)
    devices = client(app).get("/api/push/devices").json()
    assert devices == [
        {
            "id": sub_id,
            "device_name": "Pixel 8",
            "created": devices[0]["created"],
            "last_success": None,
            "last_error": None,
            "endpoint_host": "fcm.googleapis.com",
        }
    ]
    assert "abc123" not in json.dumps(devices)
    assert stat.S_IMODE(config.PUSH_FILE.stat().st_mode) == 0o600
    assert json.loads(config.PUSH_FILE.read_text())[0]["keys"] == browser.subscription["keys"]


def test_subscribing_again_updates_rather_than_duplicates(app):
    browser = Browser("https://push.example/x")
    first = subscribe(app, browser, "Old name")
    keys = browser.subscription["keys"]
    assert keys is not None
    keys["auth"] = b64url(secrets.token_bytes(16))
    assert subscribe(app, browser, "New name") == first
    devices = client(app).get("/api/push/devices").json()
    assert [d["device_name"] for d in devices] == ["New name"]
    assert push_mod.push_subscriptions()[0]["keys"] == browser.subscription["keys"]


def test_subscriptions_survive_a_restart(app):
    sub_id = subscribe(app, Browser("https://push.example/x"))
    push_mod._state.subs = None
    assert [d["id"] for d in client(app).get("/api/push/devices").json()] == [sub_id]


@pytest.mark.parametrize(
    "subscription",
    [
        {},
        {"endpoint": "https://push.example/x"},
        {"endpoint": "ftp://push.example/x", "keys": {"p256dh": "AA", "auth": "AA"}},
        {
            "endpoint": "https://push.example/x",
            "keys": {"p256dh": b64url(b"\x04" + b"a" * 10), "auth": b64url(b"a" * 16)},
        },
        {"endpoint": "https://push.example/x", "keys": {"p256dh": "!!!", "auth": "!!!"}},
        {"endpoint": "https://" + "a" * 3000, "keys": {}},
    ],
)
def test_invalid_subscriptions_are_refused(app, subscription):
    r = client(app).post("/api/push/subscribe", json={"subscription": subscription})
    assert r.status_code == 400
    assert push_mod.push_subscriptions() == []


def test_unsubscribe_and_delete(app):
    a, b = Browser("https://push.example/a"), Browser("https://push.example/b")
    subscribe(app, a)
    b_id = subscribe(app, b)
    session = client(app)
    assert session.post(
        "/api/push/unsubscribe", json={"endpoint": a.subscription["endpoint"]}
    ).json() == {"success": True}
    assert [d["id"] for d in session.get("/api/push/devices").json()] == [b_id]
    assert session.delete(f"/api/push/devices/{b_id}").json() == {"success": True}
    assert session.get("/api/push/devices").json() == []
    assert session.delete(f"/api/push/devices/{b_id}").status_code == 404
    # Unsubscribing twice is harmless.
    assert (
        session.post(
            "/api/push/unsubscribe", json={"endpoint": a.subscription["endpoint"]}
        ).status_code
        == 200
    )


def test_subscriptions_are_capped(app, monkeypatch):
    monkeypatch.setattr(push_mod, "MAX_PUSH_SUBSCRIPTIONS", 3)
    ids = [subscribe(app, Browser(f"https://push.example/{i}")) for i in range(5)]
    assert {s["id"] for s in push_mod.push_subscriptions()} == set(ids[2:])


# ── Web Push: delivery ────────────────────────────────────────────────────────


def decode_jwt(token):
    return json.loads(unb64url(token.split(".")[1]))


def test_a_test_push_arrives_encrypted_and_signed(app, server):
    push = server()
    browser = Browser(f"{push.url}/push/1")
    subscribe(app, browser)

    result = client(app).post("/api/push/test", json={"endpoint": None}).json()

    assert result == {"sent": 1, "failed": 0, "errors": []}
    request = push.requests[0]
    assert request["method"] == "POST"
    assert request["path"] == "/push/1"
    headers = {k.lower(): v for k, v in request["headers"].items()}
    assert headers["content-encoding"] == "aes128gcm"
    assert int(headers["ttl"]) > 0, "TTL 0 drops the push for any phone that is asleep"

    payload = browser.decrypt(request["body"])
    assert payload["v"] == 1
    assert payload["kind"] == "test"
    assert payload["tag"] == "test"
    assert payload["url"] == "/"
    assert payload["camera_id"] is None
    assert payload["image"] is None

    scheme, _, credentials = headers["authorization"].partition(" ")
    assert scheme == "vapid"
    fields = dict(part.strip().split("=", 1) for part in credentials.split(","))
    assert fields["k"] == client(app).get("/api/push/key").json()["public_key"]
    claims = decode_jwt(fields["t"])
    assert claims["aud"] == push.url
    assert claims["sub"] == push_mod.DEFAULT_VAPID_SUB
    assert claims["exp"] > time.time()

    device = client(app).get("/api/push/devices").json()[0]
    assert device["last_success"]
    assert device["last_error"] is None


def test_each_push_service_gets_its_own_audience(app, server):
    """webpush() writes `aud` into the claims it is given; a shared dict sent
    the first service's audience to every other one."""
    one, two = server(), server()
    subscribe(app, Browser(f"{one.url}/a"))
    subscribe(app, Browser(f"{two.url}/b"))
    assert client(app).post("/api/push/test", json={}).json()["sent"] == 2
    for service in (one, two):
        auth = {k.lower(): v for k, v in service.requests[0]["headers"].items()}["authorization"]
        token = auth.split("t=")[1].split(",")[0]
        assert decode_jwt(token)["aud"] == service.url


def test_an_https_dashboard_url_is_the_contact(app, server):
    push = server()
    subscribe(app, Browser(f"{push.url}/a"))
    settings(app, dashboard_url="https://ringoff.tail1234.ts.net")
    client(app).post("/api/push/test", json={})
    auth = {k.lower(): v for k, v in push.requests[0]["headers"].items()}["authorization"]
    assert decode_jwt(auth.split("t=")[1].split(",")[0])["sub"] == "https://ringoff.tail1234.ts.net"


def test_a_plain_http_dashboard_url_is_not_used_as_contact(app):
    assert push_mod._vapid_sub({"dashboard_url": "http://pi:8080"}) == push_mod.DEFAULT_VAPID_SUB


def test_a_test_push_can_target_one_device(app, server):
    push = server()
    a, b = Browser(f"{push.url}/a"), Browser(f"{push.url}/b")
    subscribe(app, a)
    subscribe(app, b)
    result = client(app).post("/api/push/test", json={"endpoint": b.subscription["endpoint"]})
    assert result.json()["sent"] == 1
    assert [r["path"] for r in push.requests] == ["/b"]


def test_testing_an_unknown_device_is_a_404(app):
    r = client(app).post("/api/push/test", json={"endpoint": "https://push.example/nope"})
    assert r.status_code == 404


@pytest.mark.parametrize("status", [404, 410])
def test_a_gone_subscription_is_removed(app, server, status):
    push = server()
    push.status["/gone"] = status
    subscribe(app, Browser(f"{push.url}/gone"))
    keep = subscribe(app, Browser(f"{push.url}/fine"))

    result = client(app).post("/api/push/test", json={}).json()

    assert result["sent"] == 1
    assert result["failed"] == 1
    assert [s["id"] for s in push_mod.push_subscriptions()] == [keep]
    assert [s["id"] for s in json.loads(config.PUSH_FILE.read_text())] == [keep]


def test_other_failures_are_reported_and_kept(app, server):
    push = server()
    push.status["/broken"] = 500
    subscribe(app, Browser(f"{push.url}/broken"), "Old iPad")

    result = client(app).post("/api/push/test", json={}).json()

    assert result["sent"] == 0
    assert result["failed"] == 1
    assert result["errors"][0].startswith("Old iPad: HTTP 500")
    device = client(app).get("/api/push/devices").json()[0]
    assert device["last_error"].startswith("HTTP 500")
    assert device["last_success"] is None


def test_an_unreachable_push_service_is_reported(app, monkeypatch):
    monkeypatch.setattr(push_mod, "push_endpoint_allowed", lambda endpoint: True)
    subscribe(app, Browser("http://127.0.0.1:9/unreachable"))
    result = client(app).post("/api/push/test", json={}).json()
    assert result["failed"] == 1
    assert result["errors"]
    assert len(push_mod.push_subscriptions()) == 1


def test_pushing_happens_off_the_event_loop(app, server, monkeypatch):
    push = server()
    subscribe(app, Browser(f"{push.url}/a"))
    real = push_mod._send_one_push
    threads = []

    def probe(*args):
        threads.append(threading.current_thread() is threading.main_thread())
        return real(*args)

    monkeypatch.setattr(push_mod, "_send_one_push", probe)
    asyncio.run(
        push_mod.send_push(
            push_mod.push_payload(
                kind="test", title="t", body="b", tag="t", url="/", camera_id=None
            )
        )
    )
    assert threads == [False]


def test_no_subscribers_means_no_work(app, monkeypatch):
    monkeypatch.setattr(push_mod, "_send_one_push", None)  # would raise if used
    result = asyncio.run(push_mod.send_push({"kind": "test"}))
    assert result == {"sent": 0, "failed": 0, "errors": []}


def test_the_payload_stays_small(app):
    event = new_event(app, kind="ding", device_id="d" * 64)
    settings(app, camera_names={"d" * 64: "X" * 500})
    payload = push_mod.event_payload(
        event, image=thumbnails.thumbnail_url(event["id"]), update=True
    )
    assert len(json.dumps(payload)) < 3000


# ── Event alerts end to end ───────────────────────────────────────────────────


@pytest.fixture
def push_service(app, server):
    push = server()
    browser = Browser(f"{push.url}/phone")
    subscribe(app, browser)
    settings(app, camera_names={"abc": "Front Door"})

    def received():
        return [browser.decrypt(r["body"]) for r in push.requests]

    return received


def test_a_ding_pushes_at_once_then_updates_with_its_picture(
    app, fast, push_service, updates, monkeypatch
):
    streams(app)
    Go2rtc(app, monkeypatch)
    event = new_event(app, kind="ding")

    async def run():
        task = asyncio.create_task(alerts.process_event(event))
        for _ in range(200):
            if push_service():
                break
            await asyncio.sleep(0.02)
        first = push_service()
        event_store.stream_statuses["abc"] = "active"
        await task
        return first

    first = asyncio.run(run())
    assert len(first) == 1, "the alert must not wait for the picture"
    pushes = push_service()
    assert len(pushes) == 2
    alert, update = pushes
    assert alert == {
        "v": 1,
        "title": "Front Door",
        "body": "Someone rang the doorbell",
        "tag": f"event-{event['id']}",
        "url": "/#/live/abc",
        "image": None,
        "kind": "ding",
        "camera_id": "abc",
        "timestamp": event["timestamp"],
        "actions": [{"action": "event", "title": "See event", "url": f"/#/event/{event['id']}"}],
        "renotify": True,
        "require_interaction": True,
    }
    assert update == {**alert, "image": event["thumbnail_url"], "renotify": False}
    assert update["image"].startswith(f"/public/thumb/{event['id']}.jpg?sig=")
    assert [u["type"] for u in updates] == ["event_update"]


@pytest.mark.parametrize(
    ("person", "kind", "body"),
    [(False, "motion", "Motion detected"), (True, "person", "Person at the door")],
)
def test_motion_and_person_payloads(app, fast, push_service, updates, person, kind, body):
    event = new_event(app, person_detected=person)
    asyncio.run(alerts.process_event(event))
    (alert,) = push_service()  # no picture, so no update
    assert (alert["kind"], alert["body"]) == (kind, body)
    assert alert["require_interaction"] is False
    assert alert["renotify"] is True


def test_no_alert_still_gets_a_thumbnail(app, fast, push_service, updates):
    settings(app, notify_snooze_until=int(time.time()) + 600)
    event_store.snapshots["abc"] = JPEG
    thumbnails.snapshot_times["abc"] = time.time()
    event = new_event(app)
    asyncio.run(alerts.process_event(event))
    assert push_service() == []
    assert event["thumbnail"] is True
    assert [u["type"] for u in updates] == ["event_update"]


def test_a_burst_of_motion_alerts_once(app, fast, push_service, updates):
    for _ in range(3):
        asyncio.run(alerts.process_event(new_event(app)))
    assert len(push_service()) == 1


def test_device_alerts_are_pushed(app, push_service):
    asyncio.run(alerts.send_device_alert("battery", "abc", "camera", 18))
    asyncio.run(alerts.send_device_alert("offline", "abc", "camera"))
    battery, offline = push_service()
    assert battery["title"] == "Front Door"
    assert battery["body"] == "Battery at 18%"
    assert battery["kind"] == "battery"
    assert battery["tag"] == "device-abc-battery"
    assert battery["url"] == "/"
    assert battery["camera_id"] == "abc"
    assert battery["image"] is None
    assert offline["body"] == "Camera offline"
    assert offline["tag"] == "device-abc-offline"


def test_device_alerts_follow_the_rules(app, push_service):
    settings(app, notify_muted_cameras=["abc"])
    asyncio.run(alerts.send_device_alert("battery", "abc", "camera", 18))
    assert push_service() == []


# ── ntfy and Gotify ───────────────────────────────────────────────────────────


def header(request, name):
    return {k.lower(): v for k, v in request["headers"].items()}.get(name.lower())


def rfc2047(value):
    import email.header

    return str(email.header.make_header(email.header.decode_header(value)))


@pytest.fixture
def ntfy(app, server):
    service = server()
    service.status["/topic"] = 200
    settings(
        app,
        notify_url=f"{service.url}/topic",
        camera_names={"abc": "Front Door"},
        dashboard_url="https://ringoff.tail1234.ts.net",
    )
    return service


def test_a_ding_goes_to_ntfy_at_once_with_links(app, ntfy):
    event = new_event(app, kind="ding")
    never = asyncio.Future  # a thumbnail that would never arrive

    async def run():
        await webhooks.notify_url_event(event, never())

    started = time.monotonic()
    asyncio.run(run())
    assert time.monotonic() - started < 2, "a ding must not wait for its picture"
    (request,) = ntfy.requests
    assert request["method"] == "POST"
    assert request["body"] == b"Someone rang the doorbell"
    assert header(request, "Title") == "Front Door"
    assert header(request, "Tags") == "bell"
    assert header(request, "Priority") == "5"
    base = "https://ringoff.tail1234.ts.net"
    # A tap opens the camera live (to answer); the event is a button.
    assert header(request, "Click") == f"{base}/#/live/abc"
    assert header(request, "Actions") == f"view, See event, {base}/#/event/{event['id']}"
    assert header(request, "Filename") is None


def motion_with_picture(app, monkeypatch):
    event = new_event(app)
    event_store.snapshots["abc"] = JPEG
    thumbnails.snapshot_times["abc"] = time.time()

    async def no_broadcast(message):
        pass

    monkeypatch.setattr(ws_hub, "broadcast", no_broadcast)
    asyncio.run(alerts.process_event(event))
    return event


def test_motion_waits_for_its_picture_and_links_it(app, ntfy, fast, monkeypatch):
    """With an https dashboard the ntfy app fetches the picture itself, so
    no ntfy server needs attachments enabled."""
    event = motion_with_picture(app, monkeypatch)

    (request,) = ntfy.requests
    assert request["method"] == "POST"
    assert request["body"] == b"Motion detected"
    assert header(request, "Attach") == (
        "https://ringoff.tail1234.ts.net" + thumbnails.thumbnail_url(event["id"])
    )
    assert header(request, "Filename") == f"{event['id']}.jpg"
    assert header(request, "Message") is None
    assert header(request, "Title") == "Front Door"
    assert header(request, "Tags") == "walking"
    assert header(request, "Priority") == "3"
    # And the link really opens without a session.
    lock(app)
    path = header(request, "Attach").removeprefix("https://ringoff.tail1234.ts.net")
    assert client(app).get(path).content == JPEG


@pytest.mark.parametrize("dashboard", ["", "http://pi:8080"])
def test_without_an_https_dashboard_the_picture_is_uploaded(
    app, ntfy, fast, monkeypatch, dashboard
):
    settings(app, dashboard_url=dashboard)
    event = motion_with_picture(app, monkeypatch)

    (request,) = ntfy.requests
    assert request["method"] == "PUT"
    assert request["body"] == JPEG
    assert header(request, "Filename") == f"{event['id']}.jpg"
    assert header(request, "Message") == "Motion detected"
    assert header(request, "Attach") is None
    assert header(request, "Title") == "Front Door"


@pytest.mark.parametrize(
    ("dashboard", "method"), [("", "PUT"), ("https://ringoff.tail1234.ts.net", "POST")]
)
def test_a_refused_picture_still_delivers_the_alert(
    app, ntfy, fast, monkeypatch, caplog, dashboard, method
):
    """Self-hosted ntfy answers 400 "attachments not allowed" by default."""
    settings(app, dashboard_url=dashboard)
    ntfy.answers = [400]
    motion_with_picture(app, monkeypatch)

    first, retry = ntfy.requests
    assert first["method"] == method
    assert retry["method"] == "POST"
    assert retry["body"] == b"Motion detected"
    for name in ("Attach", "Filename", "Message"):
        assert header(retry, name) is None
    assert header(retry, "Title") == "Front Door"
    assert header(retry, "Tags") == "walking"
    out = caplog.text
    assert "sending text only" in out
    assert "Notification failed" not in out


def test_a_server_error_is_not_retried_as_text(app, ntfy, fast, monkeypatch, caplog):
    settings(app, dashboard_url="")
    ntfy.answers = [500]
    motion_with_picture(app, monkeypatch)
    assert len(ntfy.requests) == 1
    assert "Notification failed: HTTP 500" in caplog.text


def test_a_text_alert_is_not_sent_twice_on_a_4xx(app, ntfy, caplog):
    ntfy.answers = [403]
    asyncio.run(webhooks.notify_url_event(new_event(app, kind="ding")))
    assert len(ntfy.requests) == 1
    assert "Notification failed: HTTP 403" in caplog.text


def test_a_person_is_tagged_as_one(app, ntfy):
    asyncio.run(webhooks.notify_url_event(new_event(app, person_detected=True)))
    assert header(ntfy.requests[0], "Tags") == "bust_in_silhouette"
    assert ntfy.requests[0]["body"] == b"Person at the door"


def test_motion_without_a_picture_in_time_is_sent_as_text(app, ntfy, monkeypatch):
    monkeypatch.setattr(webhooks, "NOTIFY_THUMB_WAIT", 0.02)
    received = []

    async def slow_capture(event):
        received.append(await asyncio.to_thread(ntfy.received.wait, 2))
        return False

    monkeypatch.setattr(thumbnails, "capture_thumbnail", slow_capture)
    asyncio.run(alerts.process_event(new_event(app)))
    assert received == [True]
    (request,) = ntfy.requests
    assert request["method"] == "POST"
    assert request["body"] == b"Motion detected"


def test_without_a_dashboard_url_there_are_no_links(app, ntfy):
    settings(app, dashboard_url="")
    asyncio.run(webhooks.notify_url_event(new_event(app, kind="ding")))
    assert header(ntfy.requests[0], "Click") is None
    assert header(ntfy.requests[0], "Actions") is None


def test_non_ascii_names_reach_ntfy_intact(app, ntfy):
    settings(app, camera_names={"abc": "Haustür 🚪"})
    asyncio.run(webhooks.notify_url_event(new_event(app, kind="ding")))
    title = header(ntfy.requests[0], "Title")
    assert title.isascii()
    assert rfc2047(title) == "Haustür 🚪"


def test_device_alerts_reach_ntfy(app, ntfy):
    asyncio.run(alerts.send_device_alert("battery", "abc", "camera", 18))
    (request,) = ntfy.requests
    assert header(request, "Title") == "Front Door"
    assert header(request, "Tags") == "battery"
    assert request["body"] == b"Battery at 18%"
    assert header(request, "Click") == "https://ringoff.tail1234.ts.net/"


def test_rules_apply_to_ntfy_too(app, ntfy, fast, monkeypatch):
    settings(app, notify_muted_cameras=["abc"])

    async def no_broadcast(message):
        pass

    monkeypatch.setattr(ws_hub, "broadcast", no_broadcast)
    asyncio.run(alerts.process_event(new_event(app, kind="ding")))
    assert ntfy.requests == []


@pytest.fixture
def gotify(app, server):
    service = server()
    service.status["/message"] = 200
    settings(
        app,
        notify_url=f"{service.url}/message?token=t",
        camera_names={"abc": "Front Door"},
        dashboard_url="https://ringoff.tail1234.ts.net",
    )
    return service


def test_gotify_gets_a_click_link_and_the_picture(app, gotify, fast, monkeypatch):
    event = new_event(app)
    event_store.snapshots["abc"] = JPEG
    thumbnails.snapshot_times["abc"] = time.time()

    async def no_broadcast(message):
        pass

    monkeypatch.setattr(ws_hub, "broadcast", no_broadcast)
    asyncio.run(alerts.process_event(event))

    (request,) = gotify.requests
    message = json.loads(request["body"])
    assert message["title"] == "Front Door"
    assert message["message"] == "Motion detected"
    extras = message["extras"]["client::notification"]
    base = "https://ringoff.tail1234.ts.net"
    assert extras["click"] == {"url": f"{base}/#/live/abc"}
    assert extras["bigImageUrl"] == base + thumbnails.thumbnail_url(event["id"])


def test_gotify_without_a_dashboard_url_stays_plain(app, gotify):
    settings(app, dashboard_url="")
    asyncio.run(webhooks.notify_url_event(new_event(app, kind="ding")))
    message = json.loads(gotify.requests[0]["body"])
    assert "extras" not in message
    assert message["message"] == "Someone rang the doorbell"


# ── Recognized visitors ───────────────────────────────────────────────────────


@pytest.fixture
def max_at_door(app, monkeypatch):
    vector = [1.0, *([0.0] * 127)]
    monkeypatch.setattr(faces, "embeddings", lambda data: [vector])
    monkeypatch.setattr(recognition, "SAMPLE_GAP", 0)
    faces.modify(lambda library: setattr(library, "enabled", True))
    person = faces.enroll(JPEG, name="Max").people[0]
    event_store.snapshots["abc"] = JPEG
    thumbnails.snapshot_times["abc"] = time.time()
    return person.id


@pytest.mark.parametrize("person", [False, True])
def test_motion_adds_the_name_to_the_picture(app, max_at_door, push_service, ntfy, person):
    event = new_event(app, person_detected=person)
    asyncio.run(alerts.process_event(event))
    first, update = push_service()
    assert first["body"] == ("Person at the door" if person else "Motion detected")
    assert update == {
        **first,
        "image": event["thumbnail_url"],
        "body": "Looks like Max is at the door",
        "renotify": False,
    }
    (request,) = ntfy.requests
    assert request["body"].decode() == update["body"]
    assert header(request, "Attach").endswith(event["thumbnail_url"])
    assert max_at_door not in json.dumps(update)
    assert "Max" not in json.dumps(event)


def test_ring_during_matching_updates_only_the_ring(
    app, max_at_door, push_service, gotify, monkeypatch
):
    event = new_event(app)

    async def run():
        sampling = asyncio.Event()
        resume = asyncio.Event()

        async def second_frame(*args, **kwargs):
            sampling.set()
            await resume.wait()

        monkeypatch.setattr(thumbnails, "additional_frame", second_frame)
        async with asyncio.timeout(5):
            motion = asyncio.create_task(alerts.process_event(event))
            await sampling.wait()
            while not push_service():
                await asyncio.sleep(0.01)
            event["kind"] = "ding"
            ding = asyncio.create_task(alerts.process_event(event, merged=True))
            while not gotify.requests or len(push_service()) < 2:
                await asyncio.sleep(0.01)
            resume.set()
            await asyncio.gather(motion, ding)

    asyncio.run(run())
    first, ring, update = push_service()
    assert first["kind"] == "motion"
    assert first["tag"] == ring["tag"]
    assert ring["kind"] == "ding"
    assert ring["body"] == "Someone rang the doorbell"
    assert ring["image"] == event["thumbnail_url"]
    assert update == {**ring, "body": "Looks like Max rang the doorbell", "renotify": False}
    messages = [json.loads(r["body"]) for r in gotify.requests]
    assert [(m["message"], m["priority"]) for m in messages] == [
        (ring["body"], 5),
        (update["body"], 2),
    ]
    assert not recognition._running
    assert not alerts.active_alerts


@pytest.mark.parametrize("change", ["rename", "disable", "forget"])
def test_merged_ring_uses_current_library_without_an_extra_alert(
    app, max_at_door, push_service, ntfy, change
):
    settings(app, notify_on_motion=False)
    event = new_event(app)
    asyncio.run(alerts.process_event(event))
    assert event["face_ids"] == [max_at_door]
    assert not push_service()
    assert not ntfy.requests
    if change == "rename":
        faces.update(max_at_door, "Zoë", None)
    elif change == "disable":
        faces.modify(lambda library: setattr(library, "enabled", False))
    else:
        faces.remove(max_at_door)
    event["kind"] = "ding"
    asyncio.run(alerts.process_event(event, merged=True))
    (ring,) = push_service()
    (request,) = ntfy.requests
    body = "Looks like Zoë rang the doorbell" if change == "rename" else "Someone rang the doorbell"
    assert ring["body"] == request["body"].decode() == body
    assert ring["renotify"] is True
    assert header(request, "Priority") == "5"


def test_match_from_a_later_frame_without_a_thumbnail(
    app, max_at_door, push_service, ntfy, monkeypatch
):
    async def no_picture(event):
        return False

    async def second_frame(*args, **kwargs):
        return JPEG

    monkeypatch.setattr(thumbnails, "capture_thumbnail", no_picture)
    monkeypatch.setattr(thumbnails, "additional_frame", second_frame)
    asyncio.run(alerts.process_event(new_event(app, kind="ding")))
    first, update = push_service()
    assert first["image"] is None
    assert update == {**first, "body": "Looks like Max rang the doorbell", "renotify": False}
    assert [(r["body"].decode(), header(r, "Priority")) for r in ntfy.requests] == [
        (first["body"], "5"),
        (update["body"], "2"),
    ]


def test_slow_match_keeps_the_picture_and_skips_a_changed_topic(
    app, max_at_door, push_service, ntfy, monkeypatch
):
    monkeypatch.setattr(alerts, "PUSH_MATCH_WAIT", 0.02)
    monkeypatch.setattr(webhooks, "NOTIFY_THUMB_WAIT", 0.02)
    event = new_event(app)

    async def run():
        resume = asyncio.Event()

        async def second_frame(*args, **kwargs):
            await resume.wait()

        monkeypatch.setattr(thumbnails, "additional_frame", second_frame)
        async with asyncio.timeout(5):
            motion = asyncio.create_task(alerts.process_event(event))
            while not ntfy.requests or len(push_service()) < 2:
                await asyncio.sleep(0.01)
            settings(app, notify_url=f"{ntfy.url}/other-topic")
            resume.set()
            await motion

    asyncio.run(run())
    first, picture, match = push_service()
    assert picture == {**first, "image": event["thumbnail_url"], "renotify": False}
    assert match == {**picture, "body": "Looks like Max is at the door"}
    (request,) = ntfy.requests
    assert request["body"] == b"Motion detected"


@pytest.mark.parametrize("case", ["unknown", "failure", "late"])
def test_no_name_update_for_unknown_failed_or_late_matches(
    app, max_at_door, push_service, ntfy, monkeypatch, case
):
    def unknown(data):
        if case == "failure":
            raise ValueError
        return [[0.0] * 128]

    if case != "late":
        monkeypatch.setattr(faces, "embeddings", unknown)
    event = new_event(app, kind="ding", seconds_ago=61 if case == "late" else 0)
    asyncio.run(alerts.process_event(event))
    assert bool(event.get("face_ids")) == (case == "late")
    assert [p["renotify"] for p in push_service()] == ([True] if case == "late" else [True, False])
    assert all(p["body"] == "Someone rang the doorbell" for p in push_service())
    (request,) = ntfy.requests
    assert request["body"] == b"Someone rang the doorbell"


def test_group_alerts_keep_the_body_short():
    assert (
        alert_rules.event_body("person", ["Max", "Sam"]) == "Looks like Max and Sam are at the door"
    )
    assert (
        alert_rules.event_body("motion", ["Max", "Sam", "Ben"])
        == "Looks like Max and 2 others are at the door"
    )


# ── Review fixes ──────────────────────────────────────────────────────────────

# Low battery: only marked as notified once the alert actually went out.


def run_scheduled(app, monkeypatch):
    """Collects what the MQTT handler schedules; run() executes it."""
    pending = []
    monkeypatch.setattr(background, "schedule", pending.append)

    def run():
        async def drain():
            for coro in pending:
                if coro.__name__ == "send_device_alert":
                    await coro
                else:
                    coro.close()

        asyncio.run(drain())
        names = [c.__name__ for c in pending]
        pending.clear()
        return names

    return run


def test_a_held_back_battery_alert_follows_later(app, mqtt_handler, push_service, monkeypatch):
    run = run_scheduled(app, monkeypatch)
    low = json.dumps({"batteryLevel": 5})
    settings(app, notify_snooze_until=int(time.time()) + 600)

    mqtt_handler("ring/loc/camera/abc/info/state", low)
    assert "send_device_alert" in run()
    assert push_service() == []
    assert "abc" not in alerts.low_battery_notified, "a snoozed alert must not count as sent"

    settings(app, notify_snooze_until=0)
    mqtt_handler("ring/loc/camera/abc/info/state", low)  # ring-mqtt republishes
    run()
    assert [p["body"] for p in push_service()] == ["Battery at 5%"]
    assert "abc" in alerts.low_battery_notified

    mqtt_handler("ring/loc/camera/abc/info/state", low)
    assert "send_device_alert" not in run(), "once is enough"
    assert len(push_service()) == 1


@pytest.mark.parametrize(
    "block",
    [
        {"quiet_hours_enabled": True, "quiet_hours_start": "00:00", "quiet_hours_end": "23:59"},
        {"notify_muted_cameras": ["abc"]},
    ],
)
def test_quiet_hours_and_mute_do_not_use_up_the_battery_alert(app, push_service, block):
    settings(app, **block)
    asyncio.run(alerts.send_device_alert("battery", "abc", "camera", 5))
    assert "abc" not in alerts.low_battery_notified
    settings(app, quiet_hours_enabled=False, notify_muted_cameras=[])
    asyncio.run(alerts.send_device_alert("battery", "abc", "camera", 5))
    assert len(push_service()) == 1
    assert "abc" in alerts.low_battery_notified


def test_two_quick_battery_reports_alert_once(app, push_service):
    async def run():
        await asyncio.gather(
            alerts.send_device_alert("battery", "abc", "camera", 5),
            alerts.send_device_alert("battery", "abc", "camera", 5),
        )

    asyncio.run(run())
    assert len(push_service()) == 1


# Quiet hours in the user's time zone.

BERLIN = {
    "quiet_hours_enabled": True,
    "quiet_hours_start": "22:00",
    "quiet_hours_end": "07:00",
    "quiet_hours_tz": "Europe/Berlin",
}


def utc(*args):
    return datetime(*args, tzinfo=UTC)


@pytest.mark.parametrize(
    ("instant", "quiet"),
    [
        # In winter Berlin is one hour ahead of UTC.
        (utc(2026, 1, 15, 5, 30), True),  # 06:30
        (utc(2026, 1, 15, 6, 0), False),  # 07:00
        (utc(2026, 1, 15, 20, 59), False),  # 21:59
        (utc(2026, 1, 15, 21, 0), True),  # 22:00
        # Summer (CEST, UTC+2): the same UTC times mean something else
        (utc(2026, 7, 15, 5, 30), False),  # 07:30
        (utc(2026, 7, 15, 4, 59), True),  # 06:59
        (utc(2026, 7, 15, 20, 0), True),  # 22:00
        (utc(2026, 7, 15, 19, 59), False),  # 21:59
        # Spring forward, 29 Mar 2026: 02:00 CET jumps to 03:00 CEST at 01:00 UTC
        (utc(2026, 3, 29, 0, 59), True),  # 01:59 CET
        (utc(2026, 3, 29, 1, 0), True),  # 03:00 CEST
        (utc(2026, 3, 29, 4, 59), True),  # 06:59 CEST
        (utc(2026, 3, 29, 5, 0), False),  # 07:00 CEST
        (utc(2026, 3, 28, 21, 0), True),  # 22:00 CET, the evening before
        # Fall back, 25 Oct 2026: 03:00 CEST returns to 02:00 CET at 01:00 UTC
        (utc(2026, 10, 25, 0, 30), True),  # 02:30 CEST
        (utc(2026, 10, 25, 1, 30), True),  # 02:30 CET, the repeated hour
        (utc(2026, 10, 25, 5, 59), True),  # 06:59 CET
        (utc(2026, 10, 25, 6, 0), False),  # 07:00 CET
        (utc(2026, 10, 24, 19, 59), False),  # 21:59 CEST, the evening before
        (utc(2026, 10, 24, 20, 0), True),  # 22:00 CEST
    ],
)
def test_quiet_hours_follow_berlin_through_dst(app, instant, quiet):
    rules = {**settings_store.SETTINGS_DEFAULTS, **BERLIN}
    assert alert_rules.in_quiet_hours(rules, instant) is quiet
    assert alert_rules.alert_allowed("motion", "cam1", rules, instant) is (not quiet)


def test_a_window_inside_the_skipped_hour_never_starts(app):
    """02:00 to 02:30 does not exist on 29 Mar 2026 in Berlin."""
    rules = {
        **settings_store.SETTINGS_DEFAULTS,
        **BERLIN,
        "quiet_hours_start": "02:00",
        "quiet_hours_end": "02:30",
    }
    day = [utc(2026, 3, 28, 23, 0) + timedelta(minutes=10 * i) for i in range(12 * 6)]
    assert not any(alert_rules.in_quiet_hours(rules, t) for t in day)
    assert alert_rules.in_quiet_hours(rules, utc(2026, 3, 30, 0, 15))  # 02:15 CEST next night


def test_without_a_zone_the_servers_time_applies(app):
    rules = {**settings_store.SETTINGS_DEFAULTS, **BERLIN, "quiet_hours_tz": ""}
    assert alert_rules.in_quiet_hours(rules, at(23)) is True  # read as given
    assert alert_rules.in_quiet_hours(rules, utc(2026, 7, 15, 21, 30)) is False  # 21:30 as given


def test_an_unknown_stored_zone_falls_back_to_server_time(app):
    rules = {**settings_store.SETTINGS_DEFAULTS, **BERLIN, "quiet_hours_tz": "Mars/Olympus"}
    assert alert_rules.in_quiet_hours(rules, at(23)) is True


def test_should_alert_uses_the_zone(app):
    settings(app, **BERLIN)
    assert alert_rules.should_alert("motion", "cam1", utc(2026, 7, 15, 20, 30)) is False  # 22:30
    assert alert_rules.should_alert("motion", "cam1", utc(2026, 7, 15, 12, 0)) is True


def test_the_zone_is_saved_and_validated(app):
    session = client(app)
    assert (
        session.post("/api/settings", json={"quiet_hours_tz": "Europe/Berlin"}).status_code == 200
    )
    assert session.get("/api/settings").json()["quiet_hours_tz"] == "Europe/Berlin"
    for bad in ("Mars/Olympus", "../../etc/passwd", "x" * 65):
        assert session.post("/api/settings", json={"quiet_hours_tz": bad}).status_code == 422, bad
    assert session.get("/api/settings").json()["quiet_hours_tz"] == "Europe/Berlin"
    assert session.post("/api/settings", json={"quiet_hours_tz": ""}).status_code == 200
    assert session.get("/api/settings").json()["quiet_hours_tz"] == ""


def test_zone_data_does_not_depend_on_the_system(app):
    """python:3.11-slim may have no /usr/share/zoneinfo; tzdata provides it."""
    import importlib.util

    assert importlib.util.find_spec("tzdata") is not None
    assert "tzdata" in (config.WEBAPP_DIR / "requirements.txt").read_text()


# Push sends: their own pool, timed from when they start.


def test_sends_run_on_their_own_pool(app, server, monkeypatch):
    push = server()
    subscribe(app, Browser(f"{push.url}/a"))
    real = push_mod._send_one_push
    names = []

    def probe(*args):
        names.append(threading.current_thread().name)
        return real(*args)

    monkeypatch.setattr(push_mod, "_send_one_push", probe)
    assert asyncio.run(push_mod.send_push({"kind": "test"}))["sent"] == 1
    assert names
    assert names[0].startswith("webpush")


def fake_sends(app, monkeypatch, durations):
    def send(sub, *args):
        time.sleep(durations[sub["endpoint"].rsplit("/", 1)[1]])
        return sub["id"], 201, None

    monkeypatch.setattr(push_mod, "_send_one_push", send)


def test_queued_sends_are_not_timed_out_while_waiting(app, server, monkeypatch):
    """Two 0.4 s sends on one worker: the second waits 0.4 s for its turn,
    longer than the whole allowance, and must still succeed."""
    push = server()
    monkeypatch.setattr(push_mod, "PUSH_WORKERS", 1)
    monkeypatch.setattr(push_mod, "PUSH_TIMEOUT", 0.1)
    monkeypatch.setattr(push_mod, "PUSH_SEND_MARGIN", 0.5)
    for name in ("a", "b"):
        subscribe(app, Browser(f"{push.url}/{name}"))
    fake_sends(app, monkeypatch, {"a": 0.4, "b": 0.4})
    assert asyncio.run(push_mod.send_push({"kind": "test"})) == {
        "sent": 2,
        "failed": 0,
        "errors": [],
    }


def test_a_hanging_send_fails_alone(app, server, monkeypatch):
    push = server()
    monkeypatch.setattr(push_mod, "PUSH_WORKERS", 2)
    monkeypatch.setattr(push_mod, "PUSH_TIMEOUT", 0.1)
    monkeypatch.setattr(push_mod, "PUSH_SEND_MARGIN", 0.3)
    for name in ("slow", "fast"):
        subscribe(app, Browser(f"{push.url}/{name}"), name)
    fake_sends(app, monkeypatch, {"slow": 1.5, "fast": 0.01})

    started = time.monotonic()
    result = asyncio.run(push_mod.send_push({"kind": "test"}))
    assert time.monotonic() - started < 1.4
    assert result["sent"] == 1
    assert result["failed"] == 1
    assert result["errors"][0].startswith("slow: TimeoutError")
    devices = {d["device_name"]: d for d in client(app).get("/api/push/devices").json()}
    assert devices["fast"]["last_success"]
    assert devices["slow"]["last_error"]


# Push endpoints: public https push services only.


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://fcm.googleapis.com/fcm/send/abc",
        "https://updates.push.services.mozilla.com/wpush/v2/abc",
        "https://web.push.apple.com/QO-abc",
        "https://wns2-db5p.notify.windows.com/w/?token=abc",
        "https://push.example.com:8443/x",
        "https://8.8.8.8/x",
    ],
)
def test_push_endpoints_on_public_services_are_accepted(app, endpoint):
    assert push_mod.push_endpoint_allowed(endpoint) is True
    assert subscribe(app, Browser(endpoint))


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://fcm.googleapis.com/fcm/send/abc",  # not https
        "https://go2rtc/api/streams",  # single label
        "https://localhost/x",
        "https://localhost./x",
        "https://ring-mqtt:8554/x",
        "https://router.local/x",
        "https://nas.lan/x",
        "https://x.localhost/x",
        "https://127.0.0.1/x",
        "https://10.0.0.5/x",
        "https://192.168.1.1/x",
        "https://172.16.0.1/x",
        "https://169.254.169.254/latest/meta-data",
        "https://100.64.0.7/x",  # CGNAT / Tailscale
        "https://0.0.0.0/x",
        "https://[::1]/x",
        "https://[fd7a:115c:a1e0::1]/x",
        "https://[fe80::1]/x",
        "https://[::ffff:127.0.0.1]/x",
        "https://push.example.com:99999/x",
        "ftp://push.example.com/x",
        "push.example.com/x",
        "",
    ],
)
def test_push_endpoints_into_the_lan_are_refused(app, endpoint):
    assert push_mod.push_endpoint_allowed(endpoint) is False
    r = client(app).post(
        "/api/push/subscribe", json={"subscription": Browser(endpoint).subscription}
    )
    assert r.status_code == 400
    assert push_mod.push_subscriptions() == []


def test_stored_subscriptions_to_forbidden_endpoints_are_dropped(app):
    good = Browser("https://fcm.googleapis.com/fcm/send/abc").subscription
    bad = Browser("http://192.168.1.1/x").subscription
    config.PUSH_FILE.parent.mkdir(parents=True, exist_ok=True)
    config.PUSH_FILE.write_text(json.dumps([{"id": "g", **good}, {"id": "b", **bad}]))
    assert [s["id"] for s in push_mod.push_subscriptions()] == ["g"]


# A late picture does not update an alert nobody is looking at any more.


def test_a_late_picture_does_not_update_the_alert(app, fast, push_service, updates, monkeypatch):
    monkeypatch.setattr(alerts, "PUSH_UPDATE_WINDOW", 60)
    event_store.snapshots["abc"] = JPEG
    thumbnails.snapshot_times["abc"] = time.time()
    event = new_event(app, kind="ding", seconds_ago=61)
    asyncio.run(alerts.process_event(event))
    assert event["thumbnail"] is True
    assert [p["renotify"] for p in push_service()] == [True]


def test_a_timely_picture_does_update_the_alert(app, fast, push_service, updates):
    event_store.snapshots["abc"] = JPEG
    thumbnails.snapshot_times["abc"] = time.time()
    event = new_event(app, kind="ding", seconds_ago=30)
    asyncio.run(alerts.process_event(event))
    assert [p["renotify"] for p in push_service()] == [True, False]


def test_a_live_view_does_not_count_as_awake(app):
    """The live view runs on go2rtc's own Ring session, not ring-mqtt's
    stream: a frame of the latter would wake the camera a second time."""
    settings(app, record_ding=False)
    assert thumbnails.stream_will_be_up("abc", "ding") is False
