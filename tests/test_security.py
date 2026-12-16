"""Regressions for the auth gaps and file handling fixed after 1.3.0."""

import asyncio
import json

import pytest
from starlette.websockets import WebSocketDisconnect


def client(app):
    from fastapi.testclient import TestClient
    return TestClient(app.app)      # no context manager: skips lifespan/MQTT


def lock(app):
    asyncio.run(app.set_password(app.SetPasswordRequest(password="hunter2")))


# ── WebSockets bypass BaseHTTPMiddleware, so they check auth themselves ───────

@pytest.mark.parametrize("path", ["/ws/events", "/ws/ring?src=front"])
def test_websockets_are_refused_without_a_session(app, path):
    lock(app)
    with pytest.raises(WebSocketDisconnect) as exc:
        with client(app).websocket_connect(path) as ws:
            ws.receive_json()
    assert exc.value.code == 1008


def test_events_websocket_works_with_a_session(app):
    lock(app)
    session = client(app)
    session.post("/api/app/login", json={"password": "hunter2"})
    with session.websocket_connect("/ws/events") as ws:
        assert ws.receive_json()["type"] == "history"


def test_events_websocket_is_open_without_a_password(app):
    with client(app).websocket_connect("/ws/events") as ws:
        assert ws.receive_json()["type"] == "history"


# ── No go2rtc proxy ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("path", ["api/config", "api/streams", "video-rtc.js"])
def test_go2rtc_is_not_proxied(app, path):
    """go2rtc's API holds RTSP credentials and can register exec: sources; the
    player-script proxy that used to sit here is gone with the old player."""
    assert client(app).get(f"/proxy/go2rtc/{path}").status_code == 404
    assert client(app).post(f"/proxy/go2rtc/{path}").status_code in (404, 405)


# ── Recordings ───────────────────────────────────────────────────────────────

@pytest.fixture
def clip(app):
    folder = app.VIDEO_PATH / "cam"
    folder.mkdir(parents=True)
    path = folder / "20260101_120000_motion.mp4"
    path.write_bytes(b"x" * 100)
    return path


def test_a_range_past_the_end_is_unsatisfiable(app, clip):
    r = client(app).get(f"/recordings/files/cam/{clip.name}", headers={"range": "bytes=500-"})
    assert r.status_code == 416
    assert r.headers["content-range"] == "bytes */100"


def test_a_valid_range_still_works(app, clip):
    r = client(app).get(f"/recordings/files/cam/{clip.name}", headers={"range": "bytes=10-19"})
    assert r.status_code == 206
    assert r.content == b"x" * 10


def test_only_clips_can_be_deleted(app, clip):
    other = clip.parent / "notes.txt"
    other.write_text("keep me")
    assert client(app).delete("/api/recordings/cam/notes.txt").status_code == 404
    assert other.exists()


def test_a_clip_can_be_deleted(app, clip):
    assert client(app).delete(f"/api/recordings/cam/{clip.name}").status_code == 200
    assert not clip.exists()


def test_the_video_root_itself_is_off_limits(app):
    app.VIDEO_PATH.mkdir(parents=True)
    (app.VIDEO_PATH / "x.mp4").write_bytes(b"x")
    assert client(app).delete("/api/recordings/./x.mp4").status_code in (400, 404)
    assert (app.VIDEO_PATH / "x.mp4").exists()


# ── Settings file ────────────────────────────────────────────────────────────

def test_settings_are_written_atomically(app):
    app.save_settings({**app.SETTINGS_DEFAULTS, "record_motion": False})
    assert json.loads(app.SETTINGS_FILE.read_text())["record_motion"] is False
    assert [p.name for p in app.SETTINGS_FILE.parent.iterdir()] == ["settings.json"]


def test_a_corrupt_settings_file_does_not_break_startup(app):
    app.SETTINGS_FILE.parent.mkdir(parents=True)
    app.SETTINGS_FILE.write_text("{not json")
    app.adopt_existing_install()      # must not raise
