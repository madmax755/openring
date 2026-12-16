"""Keeping a Raspberry Pi Zero responsive.

One uvicorn process serves everything, so anything slow inside a request —
a disk walk, bcrypt, a go2rtc that does not answer — used to stall every
other viewer and WebSocket with it. These pin down what was moved off the
event loop, cached, compressed or made cheaper.
"""

import asyncio
import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import threading
import time

import bcrypt
import httpx
import pytest
import yaml

from openring import alerts as alerts_mod
from openring import app as app_module
from openring import (
    background,
    config,
    discovery,
    event_store,
    go2rtc,
    httpclient,
    mjpeg,
    mqtt_bridge,
    recordings,
    ring_auth,
    ring_mqtt,
    security,
    settings_store,
    storage,
    webhooks,
    wizard,
    ws_hub,
)
from openring.routes import auth as auth_routes
from openring.routes import cameras as cameras_routes
from openring.routes import events as events_routes
from openring.routes import recordings as recordings_routes
from openring.routes import ring as ring_routes
from openring.routes import setup as setup_routes
from openring.routes import stream as stream_routes


def client(app):
    from fastapi.testclient import TestClient

    return TestClient(app)  # no context manager: skips lifespan/MQTT


def lock(app):
    asyncio.run(auth_routes.set_password(auth_routes.SetPasswordRequest(password="hunter22")))


def streams(app, text="streams:\n  front: rtsp://ring-mqtt:8554/abc_live\n"):
    config.GO2RTC_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    config.GO2RTC_CONFIG.write_text(text)


class FakeResponse:
    def __init__(self, payload=None, status_code=200, content=b"", headers=None):
        self._payload, self.status_code = payload, status_code
        self.content, self.headers = content, headers or {}
        self.text = ""

    def json(self):
        return self._payload


def fake_http(app, monkeypatch, handler):
    """Route every outbound request through `handler(url)`; returns the call log."""
    calls = []

    class Client:
        async def get(self, url, **kwargs):
            calls.append(url)
            result = handler(url)
            if asyncio.iscoroutine(result):
                result = await result
            if isinstance(result, Exception):
                raise result
            return result

        post = get

        async def aclose(self):
            pass

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: Client())
    return calls


def off_loop_probe(monkeypatch, target, name, result=None):
    """Replace target.name with a stub that records whether it ran on the
    event-loop thread (the main thread, under asyncio.run)."""
    on_loop = []

    def stub(*args, **kwargs):
        on_loop.append(threading.current_thread() is threading.main_thread())
        return result() if callable(result) else result

    monkeypatch.setattr(target, name, stub)
    return on_loop


# ── Camera list ───────────────────────────────────────────────────────────────


def test_cameras_are_listed_while_go2rtc_is_down(app, monkeypatch):
    """The list came from go2rtc's API and was empty ("No cameras found")
    whenever go2rtc was slow or stopped, though go2rtc.yaml had it all along."""
    streams(app)
    fake_http(app, monkeypatch, lambda url: OSError("connection refused"))

    cameras = asyncio.run(cameras_routes.get_cameras())

    assert [(c["id"], c["stream"], c["device_id"]) for c in cameras] == [("front", "front", "abc")]


def test_a_hanging_go2rtc_never_delays_a_list_that_has_cameras(app, monkeypatch):
    streams(app)

    async def hang(url):
        await asyncio.sleep(30)

    calls = fake_http(app, monkeypatch, hang)

    async def run():
        started = time.monotonic()
        cameras = await cameras_routes.get_cameras()
        took = time.monotonic() - started
        await asyncio.sleep(0)  # let the background query start
        await cameras_routes.get_cameras()
        return cameras, took

    cameras, took = asyncio.run(run())
    assert cameras[0]["device_id"] == "abc"
    assert took < 0.2
    assert len(calls) == 1, "asked in the background, and only once"


def test_hand_registered_streams_appear_once_go2rtc_has_answered(app, monkeypatch):
    streams(app)
    fake_http(app, monkeypatch, lambda url: FakeResponse({"garage": {"producers": []}}))

    async def run():
        first = await cameras_routes.get_cameras()
        task = go2rtc.state.runtime_task
        assert task is not None
        await task
        return first, await cameras_routes.get_cameras()

    first, second = asyncio.run(run())
    assert [c["id"] for c in first] == ["front"]
    assert [c["id"] for c in second] == ["front", "garage"]


def test_an_empty_config_waits_for_go2rtc_once_and_briefly(app, monkeypatch):
    streams(app, "streams:\n")
    monkeypatch.setattr(go2rtc, "GO2RTC_LIST_TIMEOUT", 0.2)

    async def hang(url):
        await asyncio.sleep(30)

    calls = fake_http(app, monkeypatch, hang)

    async def run():
        started = time.monotonic()
        first = await cameras_routes.get_cameras()
        middle = time.monotonic()
        second = await cameras_routes.get_cameras()
        return first, second, middle - started, time.monotonic() - middle

    first, second, first_took, second_took = asyncio.run(run())
    assert first == second == []
    assert 0.15 < first_took < 1.0
    assert second_took < 0.1, "the unanswered call must be remembered, not repeated"
    assert len(calls) == 1


def test_hand_registered_streams_are_merged_in(app, monkeypatch):
    streams(app)
    monkeypatch.setattr(go2rtc.state, "runtime_cache", (time.monotonic() - 3600, {}))  # stale
    fake_http(
        app,
        monkeypatch,
        lambda url: FakeResponse(
            {
                "front": {"producers": None},  # idle: go2rtc sends null
                "garage": {"producers": [{"url": "rtsp://ring-mqtt:8554/zzz_live"}]},
                "shed": {"producers": []},
            }
        ),
    )

    async def run():
        await cameras_routes.get_cameras()
        task = go2rtc.state.runtime_task
        assert task is not None
        await task
        return await cameras_routes.get_cameras()

    cameras = {c["id"]: c for c in asyncio.run(run())}

    assert cameras["front"]["device_id"] == "abc"
    assert cameras["garage"]["device_id"] == "zzz"
    assert cameras["shed"]["device_id"] is None
    assert list(cameras) == sorted(cameras)


def test_foreign_yaml_streams_are_listed_without_go2rtc(app, monkeypatch):
    streams(
        app,
        "streams:\n  front: rtsp://ring-mqtt:8554/abc_live\n  garage: rtsp://192.168.1.50/stream\n",
    )
    fake_http(app, monkeypatch, lambda url: OSError("down"))

    cameras = {c["id"]: c for c in asyncio.run(cameras_routes.get_cameras())}

    assert cameras["garage"] == {
        "id": "garage",
        "name": "Garage",
        "stream": "garage",
        "device_id": None,
        "has_snapshot": False,
        "talk": False,
        "live_source": "ring-mqtt",
    }
    assert go2rtc.go2rtc_streams() == {"front": "abc"}, "only Ring cameras have a device id"


def test_the_camera_list_does_not_wait_for_the_credential_sync(app, monkeypatch, ring_config):
    """It used to run synchronously inside the request, go2rtc calls included."""
    streams(app, "streams:\n  front: rtsp://ring-mqtt:8554/abc_live\n")
    ring_config(livestream_user="u", livestream_pass="p")
    fake_http(app, monkeypatch, lambda url: OSError("down"))
    on_loop = off_loop_probe(monkeypatch, go2rtc, "put_stream", True)

    async def run():
        await cameras_routes.get_cameras()
        task = go2rtc.state.credentials_task
        assert task is not None
        await task

    asyncio.run(run())

    assert "u:p@" in config.GO2RTC_CONFIG.read_text(), "the sync must still happen"
    assert on_loop == [False]


def test_an_unchanged_config_is_not_synced_again(app, monkeypatch):
    streams(app)
    go2rtc.sync_go2rtc_credentials()
    monkeypatch.setattr(asyncio, "to_thread", None)  # any use would raise

    async def run():
        go2rtc.refresh_go2rtc_credentials()

    asyncio.run(run())
    assert go2rtc.state.credentials_task is None


# ── go2rtc.yaml cache ─────────────────────────────────────────────────────────


def test_the_stream_config_is_parsed_once_until_it_changes(app, monkeypatch):
    streams(app)
    parses = []
    real = yaml.safe_load
    monkeypatch.setattr(yaml, "safe_load", lambda text: parses.append(1) or real(text))

    for _ in range(5):
        assert go2rtc.go2rtc_streams() == {"front": "abc"}
    assert len(parses) == 1

    streams(
        app,
        "streams:\n  front: rtsp://ring-mqtt:8554/abc_live\n"
        "  back: rtsp://ring-mqtt:8554/def_live\n",
    )
    assert go2rtc.go2rtc_streams() == {"front": "abc", "back": "def"}
    assert len(parses) == 2


def test_our_own_writes_are_visible_immediately(app):
    """Even when two writes land within one filesystem timestamp tick."""
    discovery.check_auto_discovery("aaaaaa111111")
    assert go2rtc.go2rtc_streams() == {"camera_111111": "aaaaaa111111"}
    discovery.check_auto_discovery("bbbbbb222222")
    assert set(go2rtc.go2rtc_streams().values()) == {"aaaaaa111111", "bbbbbb222222"}


def test_callers_cannot_corrupt_the_cached_streams(app):
    streams(app)
    go2rtc.go2rtc_streams()["injected"] = "x"
    assert go2rtc.go2rtc_streams() == {"front": "abc"}


# ── Blocking work leaves the event loop ───────────────────────────────────────


def test_recordings_are_listed_off_the_event_loop(app, monkeypatch):
    on_loop = off_loop_probe(monkeypatch, recordings, "list_recordings", list)
    assert asyncio.run(recordings_routes.get_recordings()) == []
    assert on_loop == [False]


def test_a_clip_is_deleted_off_the_event_loop(app, monkeypatch):
    folder = config.VIDEO_PATH / "cam"
    folder.mkdir(parents=True)
    (folder / "a_motion.mp4").write_bytes(b"x")
    real = recordings.safe_clip_path
    on_loop = []

    def probe(device_id, filename):
        on_loop.append(threading.current_thread() is threading.main_thread())
        return real(device_id, filename)

    monkeypatch.setattr(recordings, "safe_clip_path", probe)
    asyncio.run(recordings_routes.delete_recording("cam", "a_motion.mp4"))

    assert on_loop == [False]
    assert not (folder / "a_motion.mp4").exists()


def test_a_clip_that_vanishes_while_listing_is_skipped(app, monkeypatch):
    """The recorder's retention sweep runs in another container."""
    folder = config.VIDEO_PATH / "cam"
    folder.mkdir(parents=True)
    (folder / "a_motion.mp4").write_bytes(b"x")
    (folder / "b_ding.mp4").write_bytes(b"x")
    real_scandir = os.scandir

    def scandir(path):
        entries = list(real_scandir(path))
        if str(path).endswith("cam"):
            (folder / "a_motion.mp4").unlink()
        return entries

    monkeypatch.setattr(os, "scandir", scandir)
    assert [c["filename"] for c in recordings.list_recordings()] == ["b_ding.mp4"]


def test_password_checks_run_off_the_event_loop(app, monkeypatch):
    lock(app)
    on_loop = off_loop_probe(monkeypatch, security, "password_matches", True)

    async def run():
        from starlette.requests import Request
        from starlette.responses import Response

        request = Request({"type": "http", "headers": [], "client": ("1.2.3.4", 1)})
        return await auth_routes.app_login(
            auth_routes.AppLoginRequest(password="hunter22"), request, Response()
        )

    assert asyncio.run(run()) == {"success": True}
    assert on_loop == [False]


def test_password_hashing_runs_off_the_event_loop(app, monkeypatch):
    real = bcrypt.hashpw
    on_loop = []

    def hashpw(password, salt):
        on_loop.append(threading.current_thread() is threading.main_thread())
        return real(password, salt)

    monkeypatch.setattr(bcrypt, "hashpw", hashpw)
    lock(app)
    assert on_loop == [False]
    assert security.password_matches(
        "hunter22", settings_store.load_settings()["app_password_hash"]
    )


def test_an_overlong_password_is_refused_cleanly(app):
    """bcrypt 5 raises for more than 72 bytes instead of truncating; that was
    an unhandled 500."""
    response = client(app).post("/api/app/set-password", json={"password": "x" * 100})
    assert response.status_code in (200, 400)  # 200 on bcrypt < 5
    if response.status_code == 200:
        return
    assert settings_store.load_settings()["app_password_hash"] == ""
    lock(app)
    assert client(app).post("/api/app/login", json={"password": "y" * 100}).status_code == 401


def test_saving_cameras_talks_to_go2rtc_off_the_event_loop(app, monkeypatch):
    on_loop = off_loop_probe(monkeypatch, go2rtc, "put_stream", True)
    request = setup_routes.CameraSelectionRequest(
        cameras=[setup_routes.CameraSelection(device_id="aabbcc112233", name="Front Door")]
    )

    assert asyncio.run(setup_routes.save_camera_config(request)) == {"enabled": 1, "disabled": 0}
    assert on_loop == [False]
    assert go2rtc.go2rtc_streams() == {"front_door": "aabbcc112233"}


def test_a_failed_ring_login_closes_its_http_session(app, monkeypatch):
    from fastapi import HTTPException

    closed = []

    class FakeAuth:
        async def async_fetch_token(self, *args):
            raise RuntimeError("bad credentials")

        async def async_close(self):
            closed.append(1)

    monkeypatch.setattr(ring_auth, "capture_token", lambda: (FakeAuth(), {}))
    with pytest.raises(HTTPException):
        asyncio.run(
            ring_routes.ring_login(ring_routes.RingLoginRequest(email="a@b.c", password="p"))
        )
    assert closed == [1]


def test_preflight_probes_the_disk_off_the_event_loop(app, monkeypatch):
    monkeypatch.setattr(wizard, "tcp_open", lambda host, port, timeout=2.0: True)
    fake_http(app, monkeypatch, lambda url: FakeResponse({}))
    on_loop = off_loop_probe(monkeypatch, wizard, "writable", True)
    asyncio.run(setup_routes.setup_preflight())
    assert on_loop == [False, False]


# ── Middleware ────────────────────────────────────────────────────────────────


def test_the_auth_middleware_is_plain_asgi(app):
    from starlette.middleware.base import BaseHTTPMiddleware

    assert not issubclass(security.AuthMiddleware, BaseHTTPMiddleware)
    assert not any(issubclass(m.cls, BaseHTTPMiddleware) for m in app.user_middleware)


@pytest.mark.parametrize(
    "path",
    [
        "/api/settings",
        "/api/snapshot/abc",
        "/stream/front",
        "/recordings/files/a/b.mp4",
        "/proxy/go2rtc/video-rtc.js",
    ],
)
def test_protected_paths_need_a_session(app, path):
    lock(app)
    response = client(app).get(path)
    assert response.status_code == 401
    assert response.json() == {"detail": "Not authenticated"}


@pytest.mark.parametrize("path", ["/api/app/status", "/api/status", "/api/setup/state"])
def test_the_login_screen_can_still_load_its_state(app, path):
    lock(app)
    assert client(app).get(path).status_code == 200


def test_unprotected_paths_are_not_refused_when_locked(app):
    """Anything outside the protected prefixes is the static frontend."""
    lock(app)
    assert client(app).get("/index.html").status_code == 404  # no build here


# ── Compression ───────────────────────────────────────────────────────────────


def fill_events(app, n=60):
    event_store.events.extend(
        {
            "id": str(i),
            "device_id": "cam",
            "kind": "motion",
            "timestamp": "2026-01-01T00:00:00+00:00",
        }
        for i in range(n)
    )


def test_json_is_gzipped(app):
    fill_events(app)
    response = client(app).get("/api/events", headers={"accept-encoding": "gzip"})
    assert response.headers["content-encoding"] == "gzip"
    assert response.json() == event_store.events
    assert int(response.headers["content-length"]) < len(json.dumps(event_store.events)) / 4


def test_clients_without_gzip_get_plain_json(app):
    fill_events(app)
    response = client(app).get("/api/events", headers={"accept-encoding": "identity"})
    assert "content-encoding" not in response.headers
    assert response.json() == event_store.events


def test_small_responses_are_left_alone(app):
    response = client(app).get("/api/status", headers={"accept-encoding": "gzip"})
    assert "content-encoding" not in response.headers


def test_snapshots_are_not_gzipped(app):
    event_store.snapshots["abc"] = b"\xff\xd8" + b"a" * 20000  # compressible on purpose
    response = client(app).get("/api/snapshot/abc", headers={"accept-encoding": "gzip"})
    assert "content-encoding" not in response.headers
    assert response.content == event_store.snapshots["abc"]


def test_recordings_are_not_gzipped(app):
    folder = config.VIDEO_PATH / "cam"
    folder.mkdir(parents=True)
    (folder / "a_motion.mp4").write_bytes(b"x" * 20000)
    response = client(app).get(
        "/recordings/files/cam/a_motion.mp4", headers={"accept-encoding": "gzip"}
    )
    assert "content-encoding" not in response.headers
    assert response.headers["content-length"] == "20000"


@pytest.mark.parametrize(
    ("path", "compressed"),
    [
        ("/stream/front", False),
        ("/recordings/files/cam/a.mp4", False),
        ("/api/snapshot/abc", False),
        ("/api/recordings", True),
        ("/assets/index-abc.js", True),
    ],
)
def test_compression_is_decided_by_path(app, path, compressed):
    """Checked against a stand-in app, so it holds whatever the real route
    would have answered (the MJPEG route needs ffmpeg and a camera)."""
    from starlette.responses import PlainTextResponse
    from starlette.testclient import TestClient

    async def inner(scope, receive, send):
        await PlainTextResponse("a" * 20000)(scope, receive, send)

    wrapped = app_module.CompressionMiddleware(inner, minimum_size=1024, compresslevel=5)
    response = TestClient(wrapped).get(path, headers={"accept-encoding": "gzip"})
    assert (response.headers.get("content-encoding") == "gzip") is compressed
    assert response.text == "a" * 20000


def test_static_assets_are_gzipped_and_keep_their_cache_headers(app, tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    (tmp_path / "assets").mkdir()
    script = "console.log('hello');\n" * 2000
    (tmp_path / "assets" / "index-abc123.js").write_text(script)
    site = FastAPI()
    site.add_middleware(app_module.CompressionMiddleware, minimum_size=1024, compresslevel=5)
    site.mount("/", app_module.FrontendFiles(directory=str(tmp_path), html=True))

    response = TestClient(site).get("/assets/index-abc123.js", headers={"accept-encoding": "gzip"})
    assert response.headers["content-encoding"] == "gzip"
    assert "immutable" in response.headers["cache-control"]
    assert response.text == script


# ── JSON routes skip FastAPI's encoder ────────────────────────────────────────


def test_plain_json_routes_bypass_the_slow_encoder(app, monkeypatch):
    import fastapi.routing

    fill_events(app, 5)
    event_store.device_states["abc"] = {"id": "abc", "type": "camera"}

    def refuse(*args, **kwargs):
        raise AssertionError("jsonable_encoder walked a response that is already JSON")

    monkeypatch.setattr(fastapi.routing, "jsonable_encoder", refuse)
    monkeypatch.setattr(fastapi.routing, "serialize_response", refuse)
    session = client(app)

    assert session.get("/api/events").json() == event_store.events
    assert session.get("/api/devices").json() == event_store.device_states
    assert session.get("/api/recordings").json() == []


def test_json_routes_still_return_plain_data_when_called_directly(app):
    assert asyncio.run(events_routes.get_events()) is event_store.events
    assert asyncio.run(events_routes.get_devices()) is event_store.device_states


# ── go2rtc player script ──────────────────────────────────────────────────────

SCRIPT = b"export class VideoRTC extends HTMLElement {}\n" * 50


def test_the_player_script_is_fetched_once_and_cacheable(app, monkeypatch):
    calls = fake_http(
        app,
        monkeypatch,
        lambda url: FakeResponse(
            content=SCRIPT, headers={"content-type": "application/javascript"}
        ),
    )
    session = client(app)

    first = session.get("/proxy/go2rtc/video-rtc.js")
    second = session.get("/proxy/go2rtc/video-rtc.js?v=2")

    assert first.content == second.content == SCRIPT
    assert first.headers["content-type"].startswith("application/javascript")
    assert "max-age=3600" in first.headers["cache-control"]
    assert calls == [f"{config.GO2RTC_URL}/video-rtc.js"]


def test_the_player_script_revalidates_with_a_304(app, monkeypatch):
    fake_http(app, monkeypatch, lambda url: FakeResponse(content=SCRIPT))
    session = client(app)
    etag = session.get("/proxy/go2rtc/video-rtc.js").headers["etag"]

    again = session.get("/proxy/go2rtc/video-rtc.js", headers={"if-none-match": etag})
    assert again.status_code == 304
    assert again.content == b""


def test_the_player_script_is_refetched_after_its_ttl(app, monkeypatch):
    calls = fake_http(app, monkeypatch, lambda url: FakeResponse(content=SCRIPT))
    session = client(app)
    session.get("/proxy/go2rtc/video-rtc.js")
    monkeypatch.setattr(stream_routes, "SCRIPT_CACHE_TTL", -1)
    session.get("/proxy/go2rtc/video-rtc.js")
    assert len(calls) == 2


def test_a_stale_player_script_beats_none_when_go2rtc_is_down(app, monkeypatch):
    answers = [FakeResponse(content=SCRIPT), OSError("go2rtc restarting")]
    fake_http(app, monkeypatch, lambda url: answers.pop(0))
    session = client(app)
    session.get("/proxy/go2rtc/video-rtc.js")
    monkeypatch.setattr(stream_routes, "SCRIPT_CACHE_TTL", -1)

    assert session.get("/proxy/go2rtc/video-rtc.js").content == SCRIPT


def test_go2rtc_errors_are_passed_on_and_not_cached(app, monkeypatch):
    fake_http(app, monkeypatch, lambda url: FakeResponse(status_code=404, content=b"nope"))
    assert client(app).get("/proxy/go2rtc/missing.js").status_code == 404
    assert stream_routes._script_cache == {}

    fake_http(app, monkeypatch, lambda url: OSError("down"))
    httpclient._state.client = None
    assert client(app).get("/proxy/go2rtc/video-rtc.js").status_code == 502


def test_one_http_client_is_shared(app, monkeypatch):
    created = []

    class Client:
        async def aclose(self):
            created.append("closed")

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: created.append(kw) or Client())

    async def run():
        first, second = httpclient.http_client(), httpclient.http_client()
        await httpclient.close_http_client()
        return first is second

    assert asyncio.run(run()) is True
    assert len(created) == 2
    assert created[-1] == "closed"
    assert httpclient._state.client is None


# ── Recordings ────────────────────────────────────────────────────────────────


@pytest.fixture
def clip(app):
    folder = config.VIDEO_PATH / "cam"
    folder.mkdir(parents=True)
    path = folder / "20260101_120000_motion.mp4"
    path.write_bytes(bytes(range(256)) * 40)  # 10240 distinct-ish bytes
    return path


def test_recordings_stream_in_large_chunks(app):
    assert recordings.CLIP_CHUNK_SIZE >= 256 * 1024


def test_a_whole_clip_arrives_intact_across_chunks(app, clip, monkeypatch):
    monkeypatch.setattr(recordings, "CLIP_CHUNK_SIZE", 1000)
    r = client(app).get(f"/recordings/files/cam/{clip.name}")
    assert r.status_code == 200
    assert r.content == clip.read_bytes()
    assert r.headers["content-length"] == "10240"
    assert r.headers["accept-ranges"] == "bytes"


def test_a_range_spanning_chunks_is_exact(app, clip, monkeypatch):
    monkeypatch.setattr(recordings, "CLIP_CHUNK_SIZE", 1000)
    r = client(app).get(f"/recordings/files/cam/{clip.name}", headers={"range": "bytes=500-3499"})
    assert r.status_code == 206
    assert r.content == clip.read_bytes()[500:3500]
    assert r.headers["content-range"] == "bytes 500-3499/10240"
    assert r.headers["content-length"] == "3000"


def test_an_open_ended_range_runs_to_the_end(app, clip):
    r = client(app).get(f"/recordings/files/cam/{clip.name}", headers={"range": "bytes=10000-"})
    assert r.status_code == 206
    assert r.content == clip.read_bytes()[10000:]


def test_a_range_past_the_end_is_still_a_416(app, clip):
    r = client(app).get(f"/recordings/files/cam/{clip.name}", headers={"range": "bytes=99999-"})
    assert r.status_code == 416
    assert r.headers["content-range"] == "bytes */10240"


# ── Snapshots ─────────────────────────────────────────────────────────────────


def test_an_unchanged_snapshot_is_a_304(app, mqtt_handler):
    mqtt_handler("ring/loc/camera/abc/snapshot/image", b"\xff\xd8first")
    session = client(app)

    first = session.get("/api/snapshot/abc")
    assert first.content == b"\xff\xd8first"
    assert first.headers["content-type"] == "image/jpeg"
    assert "no-cache" in first.headers["cache-control"]
    etag = first.headers["etag"]

    again = session.get("/api/snapshot/abc", headers={"if-none-match": etag})
    assert again.status_code == 304
    assert again.content == b""
    assert again.headers["etag"] == etag


def test_a_new_snapshot_invalidates_the_etag(app, mqtt_handler):
    mqtt_handler("ring/loc/camera/abc/snapshot/image", b"\xff\xd8first")
    session = client(app)
    etag = session.get("/api/snapshot/abc").headers["etag"]

    mqtt_handler("ring/loc/camera/abc/snapshot/image", b"\xff\xd8second")
    fresh = session.get("/api/snapshot/abc", headers={"if-none-match": etag})

    assert fresh.status_code == 200
    assert fresh.content == b"\xff\xd8second"
    assert fresh.headers["etag"] != etag


def test_the_version_query_is_accepted_and_ignored(app, mqtt_handler):
    mqtt_handler("ring/loc/camera/abc/snapshot/image", b"\xff\xd8jpeg")
    session = client(app)
    plain = session.get("/api/snapshot/abc")
    versioned = session.get("/api/snapshot/abc?v=1765900000000")
    assert versioned.status_code == 200
    assert versioned.content == plain.content
    assert versioned.headers["etag"] == plain.headers["etag"]


def test_weak_and_listed_etags_match(app):
    event_store.snapshots["abc"] = b"\xff\xd8jpeg"
    session = client(app)
    etag = session.get("/api/snapshot/abc").headers["etag"]
    r = session.get("/api/snapshot/abc", headers={"if-none-match": f'"other", W/{etag}'})
    assert r.status_code == 304


def test_a_missing_snapshot_is_still_a_404(app):
    assert client(app).get("/api/snapshot/nope").status_code == 404


def test_forgetting_a_device_drops_its_etag_entry(app, mqtt_handler):
    mqtt_handler("ring/loc/camera/abc/snapshot/image", b"\xff\xd8jpeg")
    client(app).get("/api/snapshot/abc")
    event_store.forget_device("abc")
    assert event_store._snapshot_etags == {}


@pytest.fixture
def broadcasts(app, monkeypatch):
    """Messages the MQTT handler hands to the WebSocket broadcaster."""
    sent = []
    monkeypatch.setattr(ws_hub, "broadcast", sent.append)
    monkeypatch.setattr(background, "schedule", lambda coro: None)
    monkeypatch.setattr(alerts_mod, "process_event", lambda event: None)
    monkeypatch.setattr(alerts_mod, "send_device_alert", lambda *a: None)
    return sent


def test_a_new_snapshot_is_announced_to_browsers(app, mqtt_handler, broadcasts):
    before = int(time.time() * 1000)
    mqtt_handler("ring/loc/camera/5c475e/snapshot/image", b"\xff\xd8jpeg")
    after = int(time.time() * 1000)

    assert len(broadcasts) == 1
    message = broadcasts[0]
    assert set(message) == {"type", "device_id", "version"}
    assert message["type"] == "snapshot"
    assert message["device_id"] == "5c475e"
    assert type(message["version"]) is int
    assert before <= message["version"] <= after
    assert json.loads(json.dumps(message)) == message


def test_a_republished_identical_snapshot_is_not_announced(app, mqtt_handler, broadcasts):
    mqtt_handler("ring/loc/camera/abc/snapshot/image", b"\xff\xd8same")
    mqtt_handler("ring/loc/camera/abc/snapshot/image", b"\xff\xd8same")
    mqtt_handler("ring/loc/camera/abc/snapshot/image", b"\xff\xd8other")
    assert [m["type"] for m in broadcasts] == ["snapshot", "snapshot"]


def test_the_snapshot_message_reaches_a_connected_browser(app, mqtt_handler):
    """End to end: MQTT thread → event loop → /ws/events."""
    from fastapi.testclient import TestClient

    with TestClient(app).websocket_connect("/ws/events") as ws:
        assert ws.receive_json()["type"] == "history"
        assert ws.receive_json()["type"] == "stream_statuses"
        assert ws.receive_json()["type"] == "device_states"
        # The loop serving the socket, as the lifespan would have recorded it.
        background.loop = ws.portal.call(asyncio.get_running_loop)
        try:
            mqtt_handler("ring/loc/camera/abc/snapshot/image", b"\xff\xd8jpeg")
            message = ws.receive_json()
        finally:
            background.loop = None
    assert message["type"] == "snapshot"
    assert message["device_id"] == "abc"
    assert isinstance(message["version"], int)


# ── MJPEG fallback ────────────────────────────────────────────────────────────


def test_the_mjpeg_defaults_are_light(app):
    assert config.MJPEG_FPS <= 5
    assert 0 < config.MJPEG_HEIGHT <= 480
    command = mjpeg.mjpeg_command("rtsp://ring-mqtt:8554/abc_live")
    filters = command[command.index("-vf") + 1]
    assert filters.startswith(f"fps={config.MJPEG_FPS},scale=")
    assert "-r" not in command, "the frame rate is set before scaling, in the filter"
    assert command[command.index("-q:v") + 1] == str(config.MJPEG_QUALITY)


def test_the_mjpeg_settings_are_tunable(app, monkeypatch):
    monkeypatch.setattr(config, "MJPEG_FPS", 2)
    monkeypatch.setattr(config, "MJPEG_HEIGHT", 0)
    monkeypatch.setattr(config, "MJPEG_QUALITY", 12)
    command = mjpeg.mjpeg_command("rtsp://x/abc_live")
    assert command[command.index("-vf") + 1] == "fps=2"
    assert command[command.index("-q:v") + 1] == "12"


def test_tuning_variables_are_clamped_and_typo_proof(app, monkeypatch):
    monkeypatch.setenv("MJPEG_FPS", "fast")
    assert config._env_int("MJPEG_FPS", 5, 1, 30) == 5
    monkeypatch.setenv("MJPEG_FPS", "500")
    assert config._env_int("MJPEG_FPS", 5, 1, 30) == 30
    monkeypatch.setenv("MJPEG_FPS", "")
    assert config._env_int("MJPEG_FPS", 5, 1, 30) == 5


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_ffmpeg_accepts_the_filter_and_produces_small_slow_frames(app, tmp_path):
    """The real filter string against a synthetic 720p/15 fps source."""
    command = mjpeg.mjpeg_command("unused")
    filters = command[command.index("-vf") + 1]
    out = tmp_path / "out.mjpeg"
    result = subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=1280x720:rate=15",
            "-t",
            "2",
            "-an",
            "-vf",
            filters,
            "-f",
            "mpjpeg",
            "-q:v",
            str(config.MJPEG_QUALITY),
            str(out),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr

    data = out.read_bytes()
    frames = data.count(b"--ffmpeg")
    assert abs(frames - 2 * config.MJPEG_FPS) <= 2, frames

    # Frame size from the first JPEG's SOF0 marker: FF C0, length, precision, h, w.
    sof = data.index(b"\xff\xc0")
    height = int.from_bytes(data[sof + 5 : sof + 7], "big")
    width = int.from_bytes(data[sof + 7 : sof + 9], "big")
    assert (width, height) == (854, 480)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_small_sources_are_not_scaled_up(app, tmp_path):
    command = mjpeg.mjpeg_command("unused")
    out = tmp_path / "out.mjpeg"
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=320x240:rate=15",
            "-t",
            "1",
            "-vf",
            command[command.index("-vf") + 1],
            "-f",
            "mpjpeg",
            str(out),
        ],
        check=True,
        timeout=60,
    )
    data = out.read_bytes()
    sof = data.index(b"\xff\xc0")
    assert int.from_bytes(data[sof + 5 : sof + 7], "big") == 240


class FakeFfmpeg:
    """Stands in for the ffmpeg process: a few chunks, then end of stream."""

    started: list = []
    read_sizes: list = []

    def __init__(self, chunks):
        self._chunks = list(chunks)
        self.stdout = self
        self.killed = False

    async def read(self, n):
        FakeFfmpeg.read_sizes.append(n)
        return self._chunks.pop(0) if self._chunks else b""

    def kill(self):
        self.killed = True

    async def wait(self):
        return 0


@pytest.fixture
def ffmpeg(app, monkeypatch):
    FakeFfmpeg.started, FakeFfmpeg.read_sizes = [], []

    async def spawn(*command, **kwargs):
        proc = FakeFfmpeg([b"--ffmpeg\r\nframe1", b"--ffmpeg\r\nframe2"])
        FakeFfmpeg.started.append((command, proc))
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    streams(app)
    return FakeFfmpeg


def test_the_mjpeg_stream_is_relayed_in_large_reads_and_frees_its_slot(app, ffmpeg):
    response = client(app).get("/stream/front")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("multipart/x-mixed-replace")
    assert response.content == b"--ffmpeg\r\nframe1--ffmpeg\r\nframe2"
    assert min(ffmpeg.read_sizes) >= 32768
    command, proc = ffmpeg.started[0]
    assert command[0] == "ffmpeg"
    assert "rtsp://ring-mqtt:8554/abc_live" in command
    assert proc.killed
    assert mjpeg.viewers == {}


def test_transcodes_per_stream_are_capped(app, ffmpeg, monkeypatch):
    monkeypatch.setattr(config, "MJPEG_MAX_PER_STREAM", 2)
    mjpeg.viewers["front"] = 2

    refused = client(app).get("/stream/front")

    assert refused.status_code == 503
    assert refused.headers["retry-after"] == "5"
    assert ffmpeg.started == []
    assert mjpeg.viewers == {"front": 2}, "a refusal must not consume or free a slot"


def test_transcodes_in_total_are_capped(app, ffmpeg, monkeypatch):
    monkeypatch.setattr(config, "MJPEG_MAX_TOTAL", 3)
    mjpeg.viewers.update({"a": 2, "b": 1})
    assert client(app).get("/stream/front").status_code == 503


def test_the_caps_can_be_lifted(app, ffmpeg, monkeypatch):
    monkeypatch.setattr(config, "MJPEG_MAX_PER_STREAM", 0)
    monkeypatch.setattr(config, "MJPEG_MAX_TOTAL", 0)
    mjpeg.viewers["front"] = 50
    assert client(app).get("/stream/front").status_code == 200
    assert mjpeg.viewers == {"front": 50}


def test_a_slot_is_freed_even_if_the_stream_never_starts(app):
    """A viewer gone before the first chunk never runs the generator."""

    async def never():
        yield b""  # pragma: no cover

    async def run():
        assert mjpeg.acquire("front")
        response = mjpeg.MjpegResponse(never(), stream_name="front")

        async def receive():
            return {"type": "http.disconnect"}

        async def send(message):
            raise OSError("client went away")

        with pytest.raises(OSError, match="client went away"):
            await response({"type": "http", "asgi": {"spec_version": "2.0"}}, receive, send)

    asyncio.run(run())
    assert mjpeg.viewers == {}


def test_an_unknown_stream_is_a_404_without_a_slot(app, monkeypatch):
    fake_http(app, monkeypatch, lambda url: OSError("down"))
    assert client(app).get("/stream/nope").status_code == 404
    assert mjpeg.viewers == {}


# ── Notification wording ──────────────────────────────────────────────────────
# (The full notification behaviour is covered in test_notifications.py.)


@pytest.fixture
def notifications(app, monkeypatch):
    sent = []

    async def post(url, title, body, **kwargs):
        sent.append((title, body))
        return True, "HTTP 200"

    monkeypatch.setattr(webhooks, "post_notification", post)
    settings_store.save_settings(
        {
            **settings_store.SETTINGS_DEFAULTS,
            "notify_url": "https://ntfy.sh/t",
            "camera_names": {"5c475e": "Front Door"},
        }
    )
    return sent


def test_notifications_use_the_cameras_name(app, notifications):
    for event in (
        {"id": "e1", "kind": "motion", "device_id": "5c475e"},
        {"id": "e2", "kind": "motion", "device_id": "5c475e", "person_detected": True},
        {"id": "e3", "kind": "ding", "device_id": "5c475e"},
    ):
        asyncio.run(webhooks.notify_url_event(event))

    assert notifications == [
        ("Front Door", "Motion detected"),
        ("Front Door", "Person at the door"),
        ("Front Door", "Someone rang the doorbell"),
    ]


def test_unnamed_cameras_fall_back_to_their_id(app, notifications):
    asyncio.run(webhooks.notify_url_event({"id": "e1", "kind": "ding", "device_id": "aaaaffff00"}))
    assert notifications == [("Camera FFFF00", "Someone rang the doorbell")]


def test_device_alerts_are_raised_from_mqtt(app, notifications, mqtt_handler, monkeypatch):
    alerts = []
    monkeypatch.setattr(alerts_mod, "send_device_alert", lambda *a: alerts.append(a))
    monkeypatch.setattr(background, "schedule", lambda coro: None)
    monkeypatch.setattr(ws_hub, "broadcast", lambda message: None)

    mqtt_handler("ring/loc/camera/5c475e/info/state", json.dumps({"batteryLevel": 5}))
    mqtt_handler("ring/loc/camera/5c475e/status", "offline")
    mqtt_handler("ring/loc/chime/c0ffee/status", "offline")

    assert alerts == [
        ("battery", "5c475e", "camera", 5),
        ("offline", "5c475e", "camera"),
        ("offline", "c0ffee", "chime"),
    ]


def test_device_alerts_use_the_cameras_name(app, notifications):
    asyncio.run(alerts_mod.send_device_alert("battery", "5c475e", "camera", 18))
    asyncio.run(alerts_mod.send_device_alert("offline", "5c475e", "camera"))
    asyncio.run(alerts_mod.send_device_alert("offline", "aaaac0ffee", "chime"))
    assert notifications == [
        ("Front Door", "Battery at 18%"),
        ("Front Door", "Camera offline"),
        ("Chime C0FFEE", "Chime offline"),
    ]


# ── Sessions survive a restart ────────────────────────────────────────────────


def restart(app):
    security.app_sessions.clear()
    security.load_sessions()


def test_a_login_survives_a_restart(app):
    lock(app)
    session = client(app)
    session.post("/api/app/login", json={"password": "hunter22"})

    restart(app)

    assert session.get("/api/settings").status_code == 200


def test_the_session_file_holds_no_usable_token(app):
    lock(app)
    session = client(app)
    session.post("/api/app/login", json={"password": "hunter22"})
    token = session.cookies["ring_session"]

    stored = config.SESSIONS_FILE.read_text()
    assert token not in stored
    assert token not in security.app_sessions
    assert list(json.loads(stored)["sessions"]) == [hashlib.sha256(token.encode()).hexdigest()]
    assert (
        hashlib.sha256(settings_store.load_settings()["app_password_hash"].encode()).hexdigest()[
            :16
        ]
        == json.loads(stored)["password"]
    )
    assert config.SESSIONS_FILE.stat().st_mode & 0o777 == 0o600

    # Presenting what is on disk as a cookie must not work.
    thief = client(app)
    thief.cookies.set("ring_session", next(iter(json.loads(stored)["sessions"])))
    assert thief.get("/api/settings").status_code == 401


def test_the_session_file_is_written_atomically(app):
    lock(app)
    client(app).post("/api/app/login", json={"password": "hunter22"})
    assert sorted(p.name for p in config.SESSIONS_FILE.parent.iterdir()) == [
        "sessions.json",
        "settings.json",
    ]


def test_expired_sessions_are_not_restored(app):
    config.SESSIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
    config.SESSIONS_FILE.write_text(
        json.dumps(
            {
                "password": security._password_fingerprint(),
                "sessions": {
                    "a" * 64: time.time() - 1,
                    "b" * 64: time.time() + 60,
                    "c" * 64: "soon",
                },
            }
        )
    )
    security.load_sessions()
    assert list(security.app_sessions) == ["b" * 64]


def test_sessions_do_not_survive_a_password_reset_by_hand(app):
    """Clearing app_password_hash in settings.json and restarting signed
    everyone out when sessions were memory-only; persisting must keep that."""
    lock(app)
    session = client(app)
    session.post("/api/app/login", json={"password": "hunter22"})

    settings = settings_store.load_settings()
    settings["app_password_hash"] = bcrypt.hashpw(b"new", bcrypt.gensalt()).decode()
    settings_store.save_settings(settings)
    restart(app)

    assert session.get("/api/settings").status_code == 401


def test_concurrent_session_saves_never_lose_a_login(app):
    import threading

    security.app_sessions.clear()
    barrier = threading.Barrier(8)

    def login(n):
        barrier.wait()
        security.app_sessions[f"{n:064d}"] = time.time() + 60
        security.save_sessions()

    threads = [threading.Thread(target=login, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(json.loads(config.SESSIONS_FILE.read_text())["sessions"]) == 8


@pytest.mark.parametrize("content", ["{not json", "[1, 2]", "", '{"a": 1}'])
def test_a_damaged_session_file_is_ignored(app, content):
    config.SESSIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
    config.SESSIONS_FILE.write_text(content)
    security.load_sessions()
    assert security.app_sessions == {}


def test_logging_out_survives_a_restart_too(app):
    lock(app)
    session = client(app)
    session.post("/api/app/login", json={"password": "hunter22"})
    token = session.cookies["ring_session"]
    session.post("/api/app/logout")

    restart(app)
    again = client(app)
    again.cookies.set("ring_session", token)
    assert again.get("/api/settings").status_code == 401


def test_a_password_change_clears_stored_sessions(app):
    lock(app)
    session = client(app)
    session.post("/api/app/login", json={"password": "hunter22"})
    asyncio.run(
        auth_routes.set_password(
            auth_routes.SetPasswordRequest(password="different", current_password="hunter22")
        )
    )

    restart(app)
    assert session.get("/api/settings").status_code == 401


def test_checking_a_session_does_not_sweep_the_table(app):
    """It used to copy every session for every HTTP request."""
    lock(app)
    session = client(app)
    session.post("/api/app/login", json={"password": "hunter22"})
    security.app_sessions["other"] = time.time() - 1  # expired, someone else's

    assert session.get("/api/settings").status_code == 200
    assert "other" in security.app_sessions, "sweeping belongs to login, not every request"

    client(app).post("/api/app/login", json={"password": "hunter22"})
    assert "other" not in security.app_sessions


def test_old_login_failures_do_not_accumulate(app):
    stale = time.time() - security.LOGIN_WINDOW - 1
    security.login_attempts.update({f"10.0.0.{i}": [stale] for i in range(50)})
    security.record_login_failure("10.0.1.1")
    assert list(security.login_attempts) == ["10.0.1.1"]


# ── Disk writes leave the MQTT thread ─────────────────────────────────────────


def test_an_event_is_not_written_on_the_mqtt_thread(app, mqtt_handler, monkeypatch):
    monkeypatch.setattr(storage.writer, "delay", 60)
    writes = []
    real = storage.atomic_write
    monkeypatch.setattr(
        storage, "atomic_write", lambda path, text: writes.append(path.name) or real(path, text)
    )

    # Twenty cameras: twenty motions on one camera are one merged event.
    for i in range(20):
        mqtt_handler(f"ring/loc/camera/cam{i}/motion/state", "ON")

    assert "events.json" not in writes, "the handler must return without touching the disk"
    storage.flush_pending_writes()
    assert writes.count("events.json") == 1, "a burst is one write, not twenty"
    assert len(json.loads(config.EVENTS_FILE.read_text())) == 20


def test_a_snapshot_is_not_written_on_the_mqtt_thread(app, mqtt_handler, monkeypatch):
    monkeypatch.setattr(storage.writer, "delay", 60)
    mqtt_handler("ring/loc/camera/cam1/snapshot/image", b"\xff\xd8one")
    mqtt_handler("ring/loc/camera/cam1/snapshot/image", b"\xff\xd8two")
    assert not (config.SNAPSHOT_DIR / "cam1.jpg").exists()

    storage.flush_pending_writes()
    assert (config.SNAPSHOT_DIR / "cam1.jpg").read_bytes() == b"\xff\xd8two"
    assert [p.name for p in config.SNAPSHOT_DIR.iterdir()] == ["cam1.jpg"]


def test_queued_writes_happen_on_their_own_shortly_after(app, mqtt_handler, monkeypatch):
    monkeypatch.setattr(storage.writer, "delay", 0.05)
    mqtt_handler("ring/loc/camera/cam1/motion/state", "ON")
    mqtt_handler("ring/loc/camera/cam1/snapshot/image", b"\xff\xd8jpeg")

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not (
        config.EVENTS_FILE.exists() and (config.SNAPSHOT_DIR / "cam1.jpg").exists()
    ):
        time.sleep(0.02)

    assert json.loads(config.EVENTS_FILE.read_text())[0]["device_id"] == "cam1"
    assert (config.SNAPSHOT_DIR / "cam1.jpg").read_bytes() == b"\xff\xd8jpeg"
    # The helper thread does not linger once there is nothing left to write.
    while time.monotonic() < deadline and storage.writer._worker is not None:
        time.sleep(0.02)
    assert storage.writer._worker is None


def test_a_forgotten_camera_is_not_written_back(app, mqtt_handler, monkeypatch):
    """The queued write must not resurrect the file forget_device() removed."""
    monkeypatch.setattr(storage.writer, "delay", 60)
    mqtt_handler("ring/loc/camera/cam1/snapshot/image", b"\xff\xd8jpeg")
    event_store.forget_device("cam1")
    storage.flush_pending_writes()
    assert not (config.SNAPSHOT_DIR / "cam1.jpg").exists()


def test_a_failing_write_does_not_stop_the_others(app, caplog):
    done = []
    storage.writer.submit("bad", lambda: 1 / 0)
    storage.writer.submit("good", lambda: done.append(1))
    storage.writer.flush()
    assert done == [1]
    assert "Deferred write 'bad' failed" in caplog.text


def test_shutdown_flushes_what_is_still_queued(app, mqtt_handler, monkeypatch):
    import paho.mqtt.client as mqtt
    from fastapi.testclient import TestClient

    monkeypatch.setattr(mqtt.Client, "connect_async", lambda self, *a, **kw: None)
    monkeypatch.setattr(mqtt.Client, "loop_start", lambda self: None)
    monkeypatch.setattr(mqtt.Client, "loop_stop", lambda self: None)
    monkeypatch.setattr(storage.writer, "delay", 60)

    with TestClient(app):
        mqtt_handler("ring/loc/camera/cam1/motion/state", "ON")
        assert not config.EVENTS_FILE.exists()

    assert len(json.loads(config.EVENTS_FILE.read_text())) == 1


# ── Less work per MQTT message ────────────────────────────────────────────────


def test_an_unchanged_device_state_is_not_rebroadcast(app, mqtt_handler, broadcasts):
    state = json.dumps({"batteryLevel": 80, "wirelessSignal": -50})
    mqtt_handler("ring/loc/camera/abc/info/state", state)
    mqtt_handler("ring/loc/camera/abc/info/state", state)
    mqtt_handler("ring/loc/camera/abc/info/state", json.dumps({"batteryLevel": 79}))

    assert [m["type"] for m in broadcasts] == ["device_state", "device_state"]
    assert broadcasts[-1]["data"]["battery_level"] == 79


def test_discovery_is_checked_once_per_info_message(app, mqtt_handler, monkeypatch):
    checks = []
    monkeypatch.setattr(discovery, "check_auto_discovery", checks.append)
    mqtt_handler("ring/loc/camera/abc/info/state", json.dumps({"batteryLevel": 80}))
    assert checks == ["abc"]


def test_a_slow_go2rtc_does_not_hold_up_the_mqtt_thread(app, monkeypatch):
    """Registering a newly discovered camera waited out go2rtc's timeout with
    every later message — the doorbell press included — queued behind it."""
    release = threading.Event()
    registered = threading.Event()

    def slow_put(name, src):
        release.wait(5)
        registered.set()
        return True

    monkeypatch.setattr(go2rtc, "put_stream", slow_put)
    started = time.monotonic()
    discovery.check_auto_discovery("aabbccddeeff")
    took = time.monotonic() - started
    release.set()

    assert took < 1.0
    assert go2rtc.go2rtc_streams() == {"camera_ddeeff": "aabbccddeeff"}
    assert registered.wait(5), "go2rtc must still be told"


def test_broadcast_survives_clients_coming_and_going(app):
    """Iterating the live set across awaits raised "Set changed size during
    iteration" and dropped the message for everyone not yet reached."""
    received = []

    class Late:
        async def send_json(self, message):
            received.append("late")

    class First:
        async def send_json(self, message):
            received.append("first")
            ws_hub.ws_clients.add(Late())

    class Second:
        async def send_json(self, message):
            received.append("second")

    ws_hub.ws_clients.update({First(), Second()})
    asyncio.run(ws_hub.broadcast({"type": "event"}))
    assert sorted(received) == ["first", "second"]


def test_a_stalled_browser_does_not_block_the_others(app, monkeypatch):
    monkeypatch.setattr(ws_hub, "WS_SEND_TIMEOUT", 0.1)
    received = []

    class Stalled:
        async def send_json(self, message):
            await asyncio.sleep(30)

    class Live:
        async def send_json(self, message):
            received.append(message)

    stalled, live = Stalled(), Live()
    ws_hub.ws_clients.update({stalled, live})
    started = time.monotonic()
    asyncio.run(ws_hub.broadcast({"type": "event"}))

    assert received == [{"type": "event"}]
    assert time.monotonic() - started < 2
    assert ws_hub.ws_clients == {live}


def test_a_refused_broker_connection_is_not_reported_as_connected(app, monkeypatch):
    import paho.mqtt.client as mqtt

    monkeypatch.setattr(mqtt.Client, "connect_async", lambda self, *a, **kw: None)
    monkeypatch.setattr(mqtt.Client, "loop_start", lambda self: None)
    subscribed = []
    monkeypatch.setattr(mqtt.Client, "subscribe", lambda self, topic: subscribed.append(topic))
    monkeypatch.setattr(mqtt_bridge.state, "connected", False)
    broker = mqtt_bridge.setup_mqtt()

    class Refused:
        is_failure = True

    class Accepted:
        is_failure = False

    assert broker.on_connect is mqtt_bridge._on_connect
    on_connect = mqtt_bridge._on_connect
    on_connect(broker, None, None, Refused(), None)
    assert mqtt_bridge.state.connected is False
    assert subscribed == []

    on_connect(broker, None, None, Accepted(), None)
    assert mqtt_bridge.state.connected is True
    assert subscribed == ["ring/#"]


def test_a_broken_ring_config_does_not_leak_mjpeg_slots(app, monkeypatch):
    """rtsp_url() raised on a half-written ring-mqtt config.json after a slot
    was taken; two such requests left the camera's MJPEG answering 503 for good."""
    config.GO2RTC_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    config.GO2RTC_CONFIG.write_text("streams:\n  cam: rtsp://ring-mqtt:8554/dev1_live\n")
    config.RING_MQTT_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    config.RING_MQTT_CONFIG.write_text('{"livestream_user": "u", "livestream_pa')
    assert ring_mqtt.load_ring_config() == {}

    calls = []
    monkeypatch.setattr(
        mjpeg,
        "mjpeg_command",
        lambda url: calls.append(url) or (_ for _ in ()).throw(RuntimeError("boom")),
    )
    c = client(app)
    for _ in range(4):
        with contextlib.suppress(RuntimeError):
            c.get("/stream/cam")
    assert mjpeg.viewers == {}
