"""Two-way talk: the second Ring sign-in for go2rtc, token handling, the talk
stream's lifecycle and the guarantees that no token leaks."""

import asyncio
import base64
import json
import stat
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from fastapi import HTTPException
from ring_doorbell import Requires2FAError

from openring import config
from openring import go2rtc as go2rtc_mod
from openring import ring_auth as ring_auth_mod
from openring.routes import auth as auth_routes
from openring.routes import cameras as cameras_routes
from openring.routes import ring as ring_routes

DEVICE = "aabbcc112233"
OTHER = "ffeedd998877"


@pytest.fixture
def talk(app):
    from openring import talk as module

    module._state.sessions = None
    return module


@pytest.fixture
def front_door(app):
    config.GO2RTC_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    config.GO2RTC_CONFIG.write_text(
        f"streams:\n  front_door: rtsp://ring-mqtt:8554/{DEVICE}_live\n"
    )
    return "front_door"


def go2rtc_token(rt, hid="hw"):
    return base64.b64encode(json.dumps({"rt": rt, "hid": hid}).encode()).decode()


class FakeGo2rtc:
    """go2rtc's REST API as far as talk uses it. Every /api/ring call rotates
    the token, like go2rtc refreshing it with Ring."""

    def __init__(self, cameras=((1001, DEVICE, "Front Door"),)):
        self.calls = []
        self.cameras = cameras
        self.ring_status = 200
        self.ring_body = None
        self.n = 0

    async def __call__(self, method, path, params):
        self.calls.append((method, path, dict(params)))
        if path == "/api/ring":
            if self.ring_status != 200:
                return self.ring_status, self.ring_body
            self.n += 1
            current = go2rtc_token(f"rotated-{self.n}")
            sources = []
            for camera_id, device_id, name in self.cameras:
                q = urlencode(
                    {"refresh_token": current, "camera_id": camera_id, "device_id": device_id}
                )
                sources.append({"name": name, "url": f"ring:?{q}"})
                sources.append({"name": f"{name} Snapshot", "url": f"ring:?{q}&snapshot"})
            return 200, json.dumps({"sources": sources})
        return 200, ""

    def methods(self):
        return [(m, p) for m, p, _ in self.calls]


@pytest.fixture
def go2rtc(talk, monkeypatch):
    fake = FakeGo2rtc()
    monkeypatch.setattr(talk, "_go2rtc", fake)
    return fake


class FakeAuth:
    """ring_doorbell.Auth: asks for a 2FA code first, then signs in."""

    instances = []

    def __init__(self, hardware_id=None, needs_2fa=True):
        self.hardware_id = hardware_id
        self.needs_2fa = needs_2fa
        self.calls = []
        FakeAuth.instances.append(self)

    async def async_fetch_token(self, email, password, code=None):
        self.calls.append((email, code))
        if self.needs_2fa and code is None:
            raise Requires2FAError

    async def async_close(self):
        pass


@pytest.fixture
def ring_auth(app, monkeypatch):
    FakeAuth.instances = []
    captured = {"refresh_token": "fresh-ring-token"}
    seen_hw = []

    def capture(hardware_id=None):
        seen_hw.append(hardware_id)
        return FakeAuth(hardware_id), captured

    monkeypatch.setattr(ring_auth_mod, "capture_token", capture)
    return seen_hw


def sign_in_for_talk(app):
    first = asyncio.run(
        ring_routes.ring_login(
            ring_routes.RingLoginRequest(email="a@b.c", password="pw", target="talk")
        )
    )
    assert first["needs_2fa"] is True
    return asyncio.run(
        ring_routes.ring_verify(
            ring_routes.RingVerifyRequest(session_id=first["session_id"], code="123456")
        )
    )


# ── Sign-in for go2rtc ────────────────────────────────────────────────────────


def test_talk_sign_in_with_2fa_stores_go2rtcs_token(app, talk, front_door, go2rtc, ring_auth):
    result = sign_in_for_talk(app)

    assert result == {"success": True, "cameras": 1, "unmatched": []}
    state = talk.load_state()
    # The fresh token went to go2rtc once (encoded with talk's own hardware
    # id), and what is kept is the token go2rtc rotated it to.
    sent = go2rtc.calls[0][2]["refresh_token"]
    assert talk.decode_token(sent) == ("fresh-ring-token", state["hardware_id"])
    assert talk.decode_token(state["token"])[0] == "rotated-1"
    assert state["cameras"] == {DEVICE: {"camera_id": 1001, "name": "Front Door"}}
    assert state["status"] == "ok"


def test_talk_sign_in_uses_its_own_hardware_id(app, talk, front_door, go2rtc, ring_auth):
    sign_in_for_talk(app)
    hw = talk.load_state()["hardware_id"]
    assert ring_auth == [hw]
    assert hw
    # Signing in again keeps the same id: one Ring "authorized device", not one per try.
    sign_in_for_talk(app)
    assert ring_auth == [hw, hw]


def test_talk_sign_in_leaves_ring_mqtt_alone(app, talk, front_door, go2rtc, ring_auth, monkeypatch):
    sign_in_for_talk(app)
    assert not config.RING_MQTT_STATE.exists()


def test_default_sign_in_is_still_for_ring_mqtt(app, talk, go2rtc, ring_auth):
    first = asyncio.run(
        ring_routes.ring_login(ring_routes.RingLoginRequest(email="a@b.c", password="pw"))
    )
    asyncio.run(
        ring_routes.ring_verify(
            ring_routes.RingVerifyRequest(session_id=first["session_id"], code="1")
        )
    )
    assert json.loads(config.RING_MQTT_STATE.read_text())["ring_token"] == "fresh-ring-token"
    assert ring_auth == [None], "ring-mqtt's sign-in keeps ring_doorbell's default id"
    assert not talk.auth_file().exists()
    assert go2rtc.calls == []


def test_talk_auth_file_is_private(app, talk, front_door, go2rtc, ring_auth):
    sign_in_for_talk(app)
    assert stat.S_IMODE(talk.auth_file().stat().st_mode) == 0o600


def test_ring_cameras_not_on_the_dashboard_are_reported(
    app, talk, front_door, monkeypatch, ring_auth
):
    fake = FakeGo2rtc(cameras=((1001, DEVICE, "Front Door"), (1002, OTHER, "Shed")))
    monkeypatch.setattr(talk, "_go2rtc", fake)
    assert sign_in_for_talk(app)["unmatched"] == ["Shed"]
    assert list(talk.load_state()["cameras"]) == [DEVICE]


def test_a_go2rtc_failure_is_reported_without_the_token(app, talk, front_door, go2rtc, ring_auth):
    encoded = talk.encode_token("fresh-ring-token", "x")
    go2rtc.ring_status = 500
    go2rtc.ring_body = (
        f'auth request failed with status 400: {{"error":"invalid_grant"}} '
        f"url=ring:?refresh_token={encoded}&camera_id=1"
    )
    with pytest.raises(HTTPException) as exc:
        sign_in_for_talk(app)
    assert exc.value.status_code == 502
    assert "fresh-ring-token" not in exc.value.detail
    assert encoded not in exc.value.detail
    assert "refresh_token=***" in exc.value.detail
    assert not talk.auth_file().exists()


def test_an_old_go2rtc_without_the_ring_api_is_explained(app, talk, front_door, go2rtc, ring_auth):
    go2rtc.ring_status = 404
    go2rtc.ring_body = "404 page not found"
    with pytest.raises(HTTPException) as exc:
        sign_in_for_talk(app)
    assert "go2rtc could not use the Ring sign-in" in exc.value.detail


# ── Token format ──────────────────────────────────────────────────────────────


def test_token_is_in_go2rtcs_format(talk):
    token = talk.encode_token("abc", "hw-1")
    # pkg/ring/api.go encodeAuthConfig: base64(json.Marshal(AuthConfig{RT, HID}))
    assert base64.b64decode(token) == b'{"rt":"abc","hid":"hw-1"}'
    assert talk.decode_token(token) == ("abc", "hw-1")


def test_talk_source_round_trips_through_a_url_parser(talk):
    token = talk.encode_token("r/t+=?&x", "h")
    src = talk.talk_source(DEVICE, 1001, token)
    assert src.startswith("ring:?")
    query = parse_qs(urlsplit(src).query)
    assert query == {"camera_id": ["1001"], "device_id": [DEVICE], "refresh_token": [token]}


# ── Redaction ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "text",
    [
        "ring:?camera_id=1&refresh_token=SECRET123&device_id=x",
        '{"refresh_token": "SECRET123"}',
        '{"access_token":"SECRET123","expires_in":3600}',
        "failed: SECRET123",
    ],
)
def test_redact_masks_tokens(talk, text):
    assert "SECRET123" not in talk.redact(text, "SECRET123")


def test_redact_masks_the_stored_token_without_being_told(app, talk):
    token = talk.encode_token("stored-rt", "hw")
    talk.save_state({"token": token, "status": "ok"})
    out = talk.redact(f"error near {token} and stored-rt")
    assert token not in out
    assert "stored-rt" not in out


def test_redact_leaves_ordinary_words_alone(talk):
    assert talk.redact("restart=1 start=2") == "restart=1 start=2"


# ── What the dashboard sees ───────────────────────────────────────────────────


def enable_directly(talk, cameras=None):
    talk.save_state(
        {
            "token": talk.encode_token("stored-rt", "hw"),
            "hardware_id": "hw",
            "status": "ok",
            "cameras": cameras or {DEVICE: {"camera_id": 1001, "name": "Front"}},
        }
    )


def test_cameras_report_talk_and_hide_talk_streams(app, talk, front_door, monkeypatch):
    enable_directly(talk)
    # go2rtc lists the talk stream while a session is running.
    go2rtc_mod.state.runtime_cache = (time.monotonic(), {"front_door_talk": None})
    cameras = asyncio.run(cameras_routes.get_cameras())
    assert [c["id"] for c in cameras] == ["front_door"]
    assert cameras[0]["talk"] is True
    assert "stored-rt" not in json.dumps(cameras)


def test_cameras_without_talk_say_so(app, talk, front_door):
    cameras = asyncio.run(cameras_routes.get_cameras())
    assert cameras[0]["talk"] is False


def test_a_talk_sign_in_ring_rejects_turns_talk_off(app, talk, front_door):
    enable_directly(talk)
    talk._mark("reauth", "Ring no longer accepts the talk sign-in.")
    assert asyncio.run(cameras_routes.get_cameras())[0]["talk"] is False
    assert talk.public_status()["status"] == "reauth"


def test_status_never_contains_the_token(app, talk, front_door):
    from fastapi.testclient import TestClient

    enable_directly(talk)
    body = TestClient(app).get("/api/talk/status").text
    assert "stored-rt" not in body
    assert talk.load_state()["token"] not in body
    status = json.loads(body)
    assert status["enabled"] is True
    assert status["cameras"] == [{"device_id": DEVICE, "name": "Front"}]


def test_talk_endpoints_need_a_session(app, talk):
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    asyncio.run(auth_routes.set_password(auth_routes.SetPasswordRequest(password="hunter22")))
    client = TestClient(app)
    assert client.get("/api/talk/status").status_code == 401
    assert client.delete("/api/talk").status_code == 401
    with (
        pytest.raises(WebSocketDisconnect) as exc,
        client.websocket_connect("/ws/talk?src=front_door") as ws,
    ):
        ws.receive_json()
    assert exc.value.code == 1008


@pytest.mark.parametrize(
    "path",
    ["api/ring", "api/ring?refresh_token=x", "api/config", "api/streams?src=front_door_talk"],
)
def test_go2rtc_api_with_tokens_is_not_proxied(app, path):
    from fastapi.testclient import TestClient

    assert TestClient(app).get(f"/proxy/go2rtc/{path}").status_code == 404


def test_disabling_forgets_the_token(app, talk, go2rtc):
    from fastapi.testclient import TestClient

    enable_directly(talk)
    assert TestClient(app).delete("/api/talk").json() == {"success": True}
    assert not talk.auth_file().exists()
    assert talk.public_status()["enabled"] is False


# ── Token read-back ───────────────────────────────────────────────────────────


def test_sync_stores_the_token_go2rtc_rotated_to(app, talk, front_door, go2rtc):
    enable_directly(talk)
    before = talk.load_state()["token"]
    asyncio.run(talk.sync_token())
    assert go2rtc.calls == [("GET", "/api/ring", {"refresh_token": before})]
    assert talk.decode_token(talk.load_state()["token"])[0] == "rotated-1"


def test_sync_marks_a_rejected_token(app, talk, front_door, go2rtc):
    enable_directly(talk)
    go2rtc.ring_status = 500
    go2rtc.ring_body = 'auth request failed with status 400: {"error":"invalid_grant"}'
    asyncio.run(talk.sync_token())
    state = talk.load_state()
    assert state["status"] == "reauth"
    assert talk.decode_token(state["token"])[0] == "stored-rt", "kept, for diagnosis"


def test_sync_keeps_the_token_when_go2rtc_is_down(app, talk, front_door, monkeypatch):
    enable_directly(talk)

    async def down(*a):
        raise OSError("connection refused")

    monkeypatch.setattr(talk, "_go2rtc", down)
    asyncio.run(talk.sync_token())
    assert talk.load_state()["status"] == "ok"


# ── The talk WebSocket ────────────────────────────────────────────────────────


class FakeUpstream:
    """go2rtc's /api/ws for the talk stream: answers the offer, then idles."""

    instances = []

    def __init__(self, url, answer=None):
        self.url = url
        self.sent = []
        self.closed = False
        self.answer = answer or {"type": "webrtc/answer", "value": "v=0"}
        FakeUpstream.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        self.closed = True
        return False

    async def send(self, message):
        self.sent.append(message)

    def __aiter__(self):
        return self._messages()

    async def _messages(self):
        while not self.sent:
            await asyncio.sleep(0.01)
        yield json.dumps(self.answer)
        await asyncio.Event().wait()


def wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def test_a_talk_session_registers_relays_and_cleans_up(app, talk, front_door, go2rtc, monkeypatch):
    from fastapi.testclient import TestClient

    FakeUpstream.instances = []
    monkeypatch.setattr(talk.ws_lib, "connect", FakeUpstream)
    enable_directly(talk)
    token = talk.load_state()["token"]

    with TestClient(app).websocket_connect(
        "/ws/talk?src=front_door", headers={"x-forwarded-host": "192.168.1.20:8080"}
    ) as ws:
        ws.send_text(json.dumps({"type": "webrtc/offer", "value": "v=0"}))
        assert ws.receive_json()["type"] == "webrtc/answer"
        assert "192.168.1.20 8555" in ws.receive_json()["value"]

    # Registered in memory only (PATCH, never PUT) with the stored token …
    method, path, params = go2rtc.calls[0]
    assert (method, path, params["name"]) == ("PATCH", "/api/streams", "front_door_talk")
    query = parse_qs(urlsplit(params["src"]).query)
    assert query["refresh_token"] == [token]
    assert query["camera_id"] == ["1001"]
    assert FakeUpstream.instances[0].url.endswith("/api/ws?src=front_door_talk")
    assert FakeUpstream.instances[0].sent == [json.dumps({"type": "webrtc/offer", "value": "v=0"})]
    # … and afterwards the rotated token is read back and the stream removed.
    assert wait_for(lambda: ("DELETE", "/api/streams") in go2rtc.methods())
    assert ("GET", "/api/ring") in go2rtc.methods()
    assert talk.decode_token(talk.load_state()["token"])[0] == "rotated-1"
    assert "PUT" not in [m for m, _ in go2rtc.methods()]
    assert talk._state.sessions.active == 0
    assert not talk._state.sessions.registered


def test_go2rtc_errors_reach_the_browser_redacted(app, talk, front_door, go2rtc, monkeypatch):
    from fastapi.testclient import TestClient

    enable_directly(talk)
    token = talk.load_state()["token"]
    error = {
        "type": "error",
        "value": f"webrtc/offer: streams: ring:?refresh_token={token} invalid_grant",
    }
    monkeypatch.setattr(talk.ws_lib, "connect", lambda url: FakeUpstream(url, error))

    with TestClient(app).websocket_connect("/ws/talk?src=front_door") as ws:
        ws.send_text(json.dumps({"type": "webrtc/offer", "value": "v=0"}))
        message = ws.receive_text()
    assert token not in message
    assert "stored-rt" not in message
    assert json.loads(message)["type"] == "error"
    # Marked for re-sign-in on the error, until the read-back afterwards
    # proved that go2rtc's token still works after all.
    assert wait_for(lambda: ("DELETE", "/api/streams") in go2rtc.methods())
    assert talk.load_state()["status"] == "ok"


def test_talk_is_refused_for_a_camera_without_it(app, talk, front_door, go2rtc):
    from fastapi.testclient import TestClient

    with TestClient(app).websocket_connect("/ws/talk?src=front_door") as ws:
        message = ws.receive_json()
    assert message["type"] == "error"
    assert "not enabled" in message["value"]
    assert go2rtc.calls == []


def test_talk_is_refused_for_an_unknown_stream(app, talk, front_door, go2rtc):
    from fastapi.testclient import TestClient

    enable_directly(talk)
    with TestClient(app).websocket_connect("/ws/talk?src=exec:id") as ws:
        assert ws.receive_json()["type"] == "error"
    assert go2rtc.calls == []


def test_a_session_is_ended_at_the_time_limit(app, talk, front_door, go2rtc, monkeypatch):
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    monkeypatch.setattr(talk.ws_lib, "connect", FakeUpstream)
    monkeypatch.setattr(talk, "TALK_MAX_SECONDS", 0.3)
    enable_directly(talk)
    with TestClient(app).websocket_connect("/ws/talk?src=front_door") as ws:
        ws.send_text(json.dumps({"type": "webrtc/offer", "value": "v=0"}))
        messages = []

        def read_until_closed():
            while True:
                messages.append(ws.receive_json())

        with pytest.raises(WebSocketDisconnect):
            read_until_closed()
    assert messages[-1] == {"type": "error", "value": "Talk session reached its time limit."}
    assert wait_for(lambda: ("DELETE", "/api/streams") in go2rtc.methods())
