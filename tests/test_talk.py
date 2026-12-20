"""Two-way talk: the second Ring sign-in for go2rtc, token handling, the talk
stream's lifecycle and the guarantees that no token leaks."""

import asyncio
import base64
import json
import stat
import threading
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
    module._set_key(None)
    yield module
    module._state.sessions = None
    module._set_key(None)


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
    # Kept all the same: the dashboard may show it later (ring-mqtt announces
    # cameras after the setup wizard's sign-in has already happened).
    assert sorted(talk.load_state()["cameras"]) == sorted([DEVICE, OTHER])
    assert talk.public_status()["unmatched"] == ["Shed"]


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
        client.websocket_connect("/ws/ring?src=front_door") as ws,
    ):
        ws.receive_json()
    assert exc.value.code == 1008


def test_disabling_forgets_the_token(app, talk, go2rtc):
    from fastapi.testclient import TestClient

    enable_directly(talk)
    assert TestClient(app).delete("/api/talk").json() == {"success": True}
    assert not talk.auth_file().exists()
    assert talk.public_status()["enabled"] is False


# ── The key: one refresh, shared by every stream ──────────────────────────────


def test_rolling_over_refreshes_once_and_stores_the_rotated_token(app, talk, front_door, go2rtc):
    enable_directly(talk)
    stored = talk.load_state()["token"]

    async def run():
        return await talk.fresh_key(), await talk.fresh_key()

    first, second = asyncio.run(run())
    # go2rtc refreshed the stored token once and caches that client under it:
    # the stored token is the key, and what it rotated to is kept for next time.
    assert go2rtc.calls == [("GET", "/api/ring", {"refresh_token": stored})]
    assert first == second == stored
    assert talk.decode_token(talk.load_state()["token"])[0] == "rotated-1"


def test_concurrent_viewers_wait_for_one_refresh(app, talk, front_door, monkeypatch):
    enable_directly(talk)
    fake = FakeGo2rtc()

    async def slow(method, path, params):
        await asyncio.sleep(0.1)
        return await fake(method, path, params)

    monkeypatch.setattr(talk, "_go2rtc", slow)

    async def run():
        return await asyncio.gather(*(talk.fresh_key() for _ in range(5)))

    keys = asyncio.run(run())
    assert len(set(keys)) == 1
    assert [p for _, p, _ in fake.calls] == ["/api/ring"], "two refreshes would fork the chain"


def test_a_stale_or_invalidated_key_is_rolled_over(app, talk, front_door, go2rtc, monkeypatch):
    enable_directly(talk)

    async def run():
        first = await talk.fresh_key()
        talk.invalidate_key()
        second = await talk.fresh_key()
        monkeypatch.setattr(talk, "RING_KEY_FRESH_SECONDS", 0)
        talk._set_key(second)
        third = await talk.fresh_key()
        return first, second, third

    first, second, third = asyncio.run(run())
    assert len({first, second, third}) == 3
    # Each roll-over hands go2rtc the token the previous one stored.
    assert talk.decode_token(second)[0] == "rotated-1"
    assert talk.decode_token(third)[0] == "rotated-2"
    assert len(go2rtc.calls) == 3


def test_the_sign_in_leaves_a_fresh_key(app, talk, front_door, go2rtc, ring_auth):
    sign_in_for_talk(app)
    sent = go2rtc.calls[0][2]["refresh_token"]
    assert asyncio.run(talk.fresh_key()) == sent
    assert len(go2rtc.calls) == 1, "the first live view needs no second refresh"


def test_a_rejected_token_turns_talk_off(app, talk, front_door, go2rtc):
    enable_directly(talk)
    go2rtc.ring_status = 500
    go2rtc.ring_body = 'auth request failed with status 400: {"error":"invalid_grant"}'
    with pytest.raises(talk.TalkError):
        asyncio.run(talk.fresh_key())
    state = talk.load_state()
    assert state["status"] == "reauth"
    assert talk.decode_token(state["token"])[0] == "stored-rt", "kept, for diagnosis"
    assert talk.live_state(DEVICE) == "reauth"


def test_go2rtc_being_down_does_not_turn_talk_off(app, talk, front_door, monkeypatch):
    enable_directly(talk)

    async def down(*a):
        raise OSError("connection refused")

    monkeypatch.setattr(talk, "_go2rtc", down)
    with pytest.raises(talk.TalkError):
        asyncio.run(talk.fresh_key())
    assert talk.load_state()["status"] == "ok"


def test_redact_also_masks_the_key(app, talk, front_door, go2rtc):
    enable_directly(talk)
    key = asyncio.run(talk.fresh_key())
    assert key != talk.load_state()["token"]
    out = talk.redact(f"ring:?refresh_token=x {key} {talk.decode_token(key)[0]}")
    assert key not in out
    assert "stored-rt" not in out


# ── Ring streams: sharing, linger, removal ────────────────────────────────────


def calls_of(go2rtc, method):
    return [p for m, _, p in go2rtc.calls if m == method]


@pytest.fixture
def no_hold(talk, monkeypatch):
    """Stands in for the keep-alive on go2rtc's RTSP server."""
    opened = []

    class Hold:
        is_open = True

        def __init__(self, name):
            self.name = name
            self.closed = False
            opened.append(self)

        async def open(self):
            return True

        def close(self):
            self.closed = True

    monkeypatch.setattr(talk, "_make_hold", Hold)
    return opened


def test_viewers_of_one_camera_share_one_registration(app, talk, front_door, go2rtc, no_hold):
    enable_directly(talk)

    async def run():
        s = talk.sessions()
        a = s.join("front_door", DEVICE, 1001)
        b = s.join("front_door", DEVICE, 1001)
        await asyncio.gather(s.ensure_registered(a), s.ensure_registered(b))
        names = list(s.streams)
        await s.close_all()
        return a is b, names

    same, names = asyncio.run(run())
    assert same
    assert names == ["front_door_ring"]
    patches = calls_of(go2rtc, "PATCH")
    assert len(patches) == 1
    assert patches[0]["name"] == "front_door_ring"
    assert "PUT" not in [m for m, _, _ in go2rtc.calls]
    query = parse_qs(urlsplit(patches[0]["src"]).query)
    assert query["camera_id"] == ["1001"]
    assert query["device_id"] == [DEVICE]
    # Registered with the key, not with the stored (unused) token.
    assert query["refresh_token"] != [talk.load_state()["token"]]


def test_the_stream_lingers_after_the_last_viewer_then_goes(
    app, talk, front_door, go2rtc, no_hold, monkeypatch
):
    monkeypatch.setattr(config, "STREAM_LINGER_SECONDS", 0.2)
    enable_directly(talk)

    async def run():
        s = talk.sessions()
        entry = s.join("front_door", DEVICE, 1001)
        await s.ensure_registered(entry)
        s.keep_alive(entry)
        await asyncio.sleep(0)
        s.leave(entry)
        await asyncio.sleep(0.1)
        lingering = ("front_door_ring" in s.streams, calls_of(go2rtc, "DELETE"), no_hold[0].closed)
        await asyncio.sleep(0.25)
        return lingering, dict(s.streams)

    (still_there, deletes_then, closed_then), streams = asyncio.run(run())
    assert still_there
    assert deletes_then == []
    assert closed_then is False
    assert calls_of(go2rtc, "DELETE") == [{"src": "front_door_ring"}]
    assert no_hold[0].closed, "the keep-alive ends with the linger"
    assert streams == {}


def test_coming_back_during_the_linger_keeps_the_session(
    app, talk, front_door, go2rtc, no_hold, monkeypatch
):
    monkeypatch.setattr(config, "STREAM_LINGER_SECONDS", 0.2)
    enable_directly(talk)

    async def run():
        s = talk.sessions()
        entry = s.join("front_door", DEVICE, 1001)
        await s.ensure_registered(entry)
        s.keep_alive(entry)
        s.leave(entry)
        await asyncio.sleep(0.1)
        again = s.join("front_door", DEVICE, 1001)
        await s.ensure_registered(again)
        s.keep_alive(again)
        await asyncio.sleep(0.3)
        same = again is entry
        await s.close_all()
        return same

    assert asyncio.run(run())
    assert calls_of(go2rtc, "DELETE") == [{"src": "front_door_ring"}], "only at close_all"
    assert len(calls_of(go2rtc, "PATCH")) == 1
    assert len(no_hold) == 1


def test_a_new_viewer_waits_for_a_removal_in_flight(
    app, talk, front_door, go2rtc, no_hold, monkeypatch
):
    monkeypatch.setattr(config, "STREAM_LINGER_SECONDS", 0)
    enable_directly(talk)
    order = []

    async def slow(method, path, params):
        order.append(f"{method} start")
        if method == "DELETE":
            await asyncio.sleep(0.1)
        result = await go2rtc(method, path, params)
        order.append(f"{method} end")
        return result

    monkeypatch.setattr(talk, "_go2rtc", slow)

    async def run():
        s = talk.sessions()
        entry = s.join("front_door", DEVICE, 1001)
        await s.ensure_registered(entry)
        s.leave(entry)  # removal starts now
        again = s.join("front_door", DEVICE, 1001)
        await s.ensure_registered(again)
        await s.close_all()

    asyncio.run(run())
    first_delete = order.index("DELETE start")
    assert order[first_delete : first_delete + 4] == [
        "DELETE start",
        "DELETE end",
        "PATCH start",
        "PATCH end",
    ]


def test_streams_are_repatched_when_the_key_rolls_over(
    app, talk, front_door, go2rtc, no_hold, monkeypatch
):
    monkeypatch.setattr(talk, "RING_KEY_CHECK_SECONDS", 0.05)
    enable_directly(talk)

    async def run():
        s = talk.sessions()
        entry = s.join("front_door", DEVICE, 1001)
        await s.ensure_registered(entry)
        first = entry.key
        talk._key["until"] = 0.0  # the key's time is up
        await asyncio.sleep(0.2)
        second = entry.key
        await s.close_all()
        return first, second

    first, second = asyncio.run(run())
    assert first != second
    patches = calls_of(go2rtc, "PATCH")
    assert len(patches) == 2
    assert parse_qs(urlsplit(patches[1]["src"]).query)["refresh_token"] == [second]


def test_disabling_drops_registered_streams(app, talk, front_door, go2rtc, no_hold):
    enable_directly(talk)

    async def run():
        s = talk.sessions()
        await s.ensure_registered(s.join("front_door", DEVICE, 1001))
        await talk.talk_disable()

    asyncio.run(run())
    assert calls_of(go2rtc, "DELETE") == [{"src": "front_door_ring"}]
    assert talk._key["token"] is None


def test_the_keep_alive_holds_go2rtcs_rtsp_stream(app, talk, monkeypatch):
    server = FakeRtsp()
    try:
        monkeypatch.setattr(talk, "GO2RTC_RTSP_URL", f"rtsp://127.0.0.1:{server.port}")
        monkeypatch.setattr(talk.RtspKeepAlive, "KEEPALIVE_INTERVAL", 0.05)

        async def run():
            hold = talk._make_hold("front_door_ring")
            assert await hold.open() is True
            await asyncio.sleep(0.2)
            assert hold.is_open
            hold.close()

        asyncio.run(run())
        assert server.requests[0].startswith(
            f"DESCRIBE rtsp://127.0.0.1:{server.port}/front_door_ring RTSP/1.0"
        )
        assert any(r.startswith("OPTIONS") for r in server.requests)
        assert server.closed.wait(2)
    finally:
        server.stop()


def test_a_keep_alive_go2rtc_refuses_is_not_retried(app, talk, monkeypatch):
    server = FakeRtsp(status="404 Not Found")
    try:
        monkeypatch.setattr(talk, "GO2RTC_RTSP_URL", f"rtsp://127.0.0.1:{server.port}")
        assert asyncio.run(talk._make_hold("front_door_ring").open()) is False
        assert len(server.requests) == 1, "each retry would be another Ring dial"
    finally:
        server.stop()


# ── The live view and talk WebSockets ─────────────────────────────────────────


class FakeUpstream:
    """go2rtc's /api/ws for the Ring stream: answers each offer, then idles."""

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
        answered = 0
        while True:
            while len(self.sent) <= answered:
                await asyncio.sleep(0.01)
            answered = len(self.sent)
            yield json.dumps(self.answer)


def wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


@pytest.fixture
def upstream(talk, monkeypatch, no_hold):
    FakeUpstream.instances = []
    monkeypatch.setattr(talk.ws_lib, "connect", FakeUpstream)
    return FakeUpstream


def offer(sdp="v=0"):
    return json.dumps({"type": "webrtc/offer", "value": sdp})


def test_a_live_view_registers_relays_renegotiates_and_cleans_up(
    app, talk, front_door, go2rtc, upstream, no_hold, monkeypatch
):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(config, "STREAM_LINGER_SECONDS", 0)
    enable_directly(talk)

    with TestClient(app).websocket_connect(
        "/ws/ring?src=front_door", headers={"x-forwarded-host": "192.168.1.20:8080"}
    ) as ws:
        ws.send_text(offer())
        assert ws.receive_json() == {"type": "ringoff/stage", "value": "dialing"}
        assert ws.receive_json()["type"] == "webrtc/answer"
        assert "192.168.1.20 8555" in ws.receive_json()["value"]
        # Talk pressed: a second offer on the same socket (renegotiation).
        ws.send_text(offer("v=0 sendrecv"))
        while ws.receive_json()["type"] != "webrtc/answer":
            pass

    patches = calls_of(go2rtc, "PATCH")
    assert len(patches) == 1
    assert patches[0]["name"] == "front_door_ring"
    assert upstream.instances[0].url.endswith("/api/ws?src=front_door_ring")
    assert upstream.instances[0].sent == [offer(), offer("v=0 sendrecv")]
    assert len(upstream.instances) == 1, "one connection for video, audio and the microphone"
    # Once Ring answered, the session was held for the linger; it ended with it.
    assert len(no_hold) == 1
    assert no_hold[0].name == "front_door_ring"
    assert wait_for(lambda: calls_of(go2rtc, "DELETE") == [{"src": "front_door_ring"}])
    assert no_hold[0].closed
    assert "PUT" not in [m for m, _, _ in go2rtc.calls]


def test_a_registration_failure_reaches_the_browser(app, talk, front_door, monkeypatch, no_hold):
    from fastapi.testclient import TestClient

    enable_directly(talk)
    fake = FakeGo2rtc()

    async def refuse_patch(method, path, params):
        if method == "PATCH":
            return 400, "streams: source not supported"
        return await fake(method, path, params)

    monkeypatch.setattr(talk, "_go2rtc", refuse_patch)
    with TestClient(app).websocket_connect("/ws/ring?src=front_door") as ws:
        message = ws.receive_json()
    assert message["type"] == "error"
    assert "go2rtc refused" in message["value"]


def test_go2rtc_errors_reach_the_browser_redacted(
    app, talk, front_door, go2rtc, no_hold, monkeypatch
):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(config, "STREAM_LINGER_SECONDS", 0)
    enable_directly(talk)
    key = asyncio.run(talk.fresh_key())
    error = {
        "type": "error",
        "value": f"webrtc/offer: streams: ring:?refresh_token={key} "
        f"auth request failed with status 401 {talk.decode_token(key)[0]}",
    }
    monkeypatch.setattr(talk.ws_lib, "connect", lambda url: FakeUpstream(url, error))

    with TestClient(app).websocket_connect("/ws/ring?src=front_door") as ws:
        ws.receive_json()  # stage
        ws.send_text(offer())
        message = ws.receive_text()
    assert key not in message
    assert "stored-rt" not in message
    assert talk.load_state()["token"] not in message
    assert json.loads(message)["type"] == "error"
    # The browser may try once more at once: that attempt rolls the key over.
    assert json.loads(message)["code"] == "retry"
    # go2rtc lost or refused its client for the key: the next viewer rolls
    # over, but the stored token is not declared dead on that alone.
    assert not talk.key_is_fresh()
    assert talk.load_state()["status"] == "ok"
    assert no_hold == [], "no keep-alive for a session that never came up"


def test_the_ring_socket_needs_a_session(app, talk):
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    asyncio.run(auth_routes.set_password(auth_routes.SetPasswordRequest(password="hunter22")))
    client = TestClient(app)
    with (
        pytest.raises(WebSocketDisconnect) as exc,
        client.websocket_connect("/ws/ring?src=front_door") as ws,
    ):
        ws.receive_json()
    assert exc.value.code == 1008


# ── Where the live view comes from ────────────────────────────────────────────


def test_a_configured_camera_named_ring_is_still_a_camera(app, talk):
    config.GO2RTC_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    config.GO2RTC_CONFIG.write_text(f"streams:\n  back_ring: rtsp://ring-mqtt:8554/{DEVICE}_live\n")
    go2rtc_mod.state.runtime_cache = (time.monotonic(), {"back_ring_ring": None, "x_talk": None})
    assert [c["id"] for c in asyncio.run(cameras_routes.get_cameras())] == ["back_ring"]


def test_the_sign_in_keeps_cameras_the_dashboard_does_not_know_yet(app, talk, go2rtc, ring_auth):
    """During setup, go2rtc signs in before ring-mqtt has announced anything."""
    sign_in_for_talk(app)
    assert talk.live_state(DEVICE) == "ready"
    assert talk.public_status()["cameras"] == []


def sign_in_both(app, code="111111"):
    first = asyncio.run(
        ring_routes.ring_login(
            ring_routes.RingLoginRequest(email="a@b.c", password="pw", target="both")
        )
    )
    if first.get("needs_2fa"):
        first = asyncio.run(
            ring_routes.ring_verify(
                ring_routes.RingVerifyRequest(session_id=first["session_id"], code=code)
            )
        )
    return first


def test_setup_signs_in_ring_mqtt_then_go2rtc_with_the_same_password(
    app, talk, front_door, go2rtc, ring_auth, monkeypatch
):
    result = sign_in_both(app)

    # ring-mqtt is signed in, and go2rtc's sign-in has started with the email
    # and password already given: only Ring's second 2FA code is missing.
    assert json.loads(config.RING_MQTT_STATE.read_text())["ring_token"] == "fresh-ring-token"
    assert result["success"] is True
    assert result["live"]["needs_2fa"] is True
    assert ring_auth[0] is None
    assert ring_auth[1], "go2rtc's sign-in has its own hardware id"
    assert FakeAuth.instances[1].calls == [("a@b.c", None)]
    assert not talk.auth_file().exists()

    done = asyncio.run(
        ring_routes.ring_verify(
            ring_routes.RingVerifyRequest(session_id=result["live"]["session_id"], code="222222")
        )
    )
    assert done == {"success": True, "cameras": 1, "unmatched": []}
    assert FakeAuth.instances[1].calls[-1] == ("a@b.c", "222222")
    assert talk.live_state(DEVICE) == "ready"
    assert talk.load_state()["hardware_id"] == ring_auth[1]
    assert talk.decode_token(talk.load_state()["token"])[0] == "rotated-1"


def test_setup_without_2fa_signs_in_both_at_once(app, talk, front_door, go2rtc, monkeypatch):
    monkeypatch.setattr(
        ring_auth_mod,
        "capture_token",
        lambda hardware_id=None: (
            FakeAuth(hardware_id, needs_2fa=False),
            {"refresh_token": "fresh-ring-token"},
        ),
    )
    result = asyncio.run(
        ring_routes.ring_login(
            ring_routes.RingLoginRequest(email="a@b.c", password="pw", target="both")
        )
    )
    assert result == {"success": True, "live": {"success": True, "cameras": 1, "unmatched": []}}
    assert config.RING_MQTT_STATE.exists()
    assert talk.live_state(DEVICE) == "ready"


def test_a_failed_live_sign_in_does_not_fail_setup(
    app, talk, front_door, go2rtc, ring_auth, monkeypatch
):
    go2rtc.ring_status = 500
    go2rtc.ring_body = "connection refused"
    monkeypatch.setattr(
        ring_auth_mod,
        "capture_token",
        lambda hardware_id=None: (
            FakeAuth(hardware_id, needs_2fa=False),
            {"refresh_token": "fresh-ring-token"},
        ),
    )
    result = asyncio.run(
        ring_routes.ring_login(
            ring_routes.RingLoginRequest(email="a@b.c", password="pw", target="both")
        )
    )
    assert result["success"] is True
    assert result["live"]["success"] is False
    assert "go2rtc could not use the Ring sign-in" in result["live"]["error"]
    assert config.RING_MQTT_STATE.exists()
    assert talk.live_state(DEVICE) == "setup"


def test_a_wrong_first_code_keeps_the_setup_session(app, talk, go2rtc, monkeypatch):
    class Picky(FakeAuth):
        async def async_fetch_token(self, email, password, code=None):
            await super().async_fetch_token(email, password, code)
            if code == "000000":
                raise ValueError("Invalid 2FA code")

    monkeypatch.setattr(
        ring_auth_mod,
        "capture_token",
        lambda hardware_id=None: (Picky(hardware_id), {"refresh_token": "t"}),
    )
    first = asyncio.run(
        ring_routes.ring_login(
            ring_routes.RingLoginRequest(email="a@b.c", password="pw", target="both")
        )
    )
    with pytest.raises(HTTPException):
        asyncio.run(
            ring_routes.ring_verify(
                ring_routes.RingVerifyRequest(session_id=first["session_id"], code="000000")
            )
        )
    result = asyncio.run(
        ring_routes.ring_verify(
            ring_routes.RingVerifyRequest(session_id=first["session_id"], code="111111")
        )
    )
    assert result["success"] is True
    assert result["live"]["needs_2fa"] is True


def test_the_setup_target_is_validated(app):
    from fastapi.testclient import TestClient

    response = TestClient(app).post(
        "/api/auth/ring", json={"email": "a@b.c", "password": "pw", "target": "go2rtc"}
    )
    assert response.status_code == 422


def test_cameras_report_their_live_view_and_hide_ring_streams(app, talk, front_door):
    enable_directly(talk)
    # go2rtc lists the Ring stream while a session is running.
    go2rtc_mod.state.runtime_cache = (
        time.monotonic(),
        {"front_door_ring": None, "front_door_talk": None},
    )
    cameras = asyncio.run(cameras_routes.get_cameras())
    assert [c["id"] for c in cameras] == ["front_door"]
    assert cameras[0]["live"] == "ready"
    assert "talk" not in cameras[0]
    assert "live_source" not in cameras[0]
    assert "stored-rt" not in json.dumps(cameras)


def test_cameras_without_the_sign_in_ask_for_it(app, talk, front_door):
    assert asyncio.run(cameras_routes.get_cameras())[0]["live"] == "setup"


def test_a_sign_in_ring_rejects_asks_for_a_new_one(app, talk, front_door):
    enable_directly(talk)
    talk._mark("reauth", "Ring no longer accepts go2rtc's sign-in.")
    assert asyncio.run(cameras_routes.get_cameras())[0]["live"] == "reauth"
    assert talk.public_status()["status"] == "reauth"


def test_a_camera_the_sign_in_does_not_see_is_missing(app, talk, front_door):
    enable_directly(talk, cameras={OTHER: {"camera_id": 9, "name": "Shed"}})
    assert asyncio.run(cameras_routes.get_cameras())[0]["live"] == "missing"


def test_a_stream_that_is_not_a_ring_camera_has_no_live_view(app, talk):
    config.GO2RTC_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    config.GO2RTC_CONFIG.write_text("streams:\n  shed: rtsp://192.168.1.50/stream\n")
    enable_directly(talk)
    assert asyncio.run(cameras_routes.get_cameras())[0]["live"] == "unsupported"


class FakeRtsp:
    """go2rtc's RTSP server: answers DESCRIBE and OPTIONS, records requests."""

    server: asyncio.Server
    port: int

    def __init__(self, status="200 OK"):
        self.status = status
        self.requests: list[str] = []
        self.closed = threading.Event()
        self.loop = asyncio.new_event_loop()
        ready = threading.Event()

        async def handle(reader, writer):
            try:
                while line := await reader.readline():
                    if line.strip() and b"RTSP/1.0" in line:
                        self.requests.append(line.decode())
                        while (await reader.readline()).strip():
                            pass  # headers
                        status = self.status if line.startswith(b"DESCRIBE") else "200 OK"
                        writer.write(f"RTSP/1.0 {status}\r\nCSeq: 1\r\n\r\n".encode())
                        await writer.drain()
            except Exception:  # the fake only has to stop answering
                return
            finally:
                self.closed.set()

        async def start():
            self.server = await asyncio.start_server(handle, "127.0.0.1", 0)
            self.port = self.server.sockets[0].getsockname()[1]
            ready.set()

        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        asyncio.run_coroutine_threadsafe(start(), self.loop)
        ready.wait(5)

    def stop(self):
        self.loop.call_soon_threadsafe(self.server.close)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(2)


def test_the_keep_alive_gives_up_when_go2rtcs_rtsp_server_is_not_there(app, talk, monkeypatch):
    monkeypatch.setattr(talk, "GO2RTC_RTSP_URL", "rtsp://127.0.0.1:9")
    assert asyncio.run(talk._make_hold("front_door_ring").open()) is False


@pytest.mark.parametrize("state", ["setup", "reauth"])
def test_a_live_view_without_a_working_sign_in_asks_for_one(app, talk, front_door, go2rtc, state):
    from fastapi.testclient import TestClient

    if state == "reauth":
        enable_directly(talk)
        talk._mark("reauth", "x")
    with TestClient(app).websocket_connect("/ws/ring?src=front_door") as ws:
        message = ws.receive_json()
    assert message["type"] == "error"
    assert message["code"] == "setup"
    assert go2rtc.calls == []


def test_a_camera_added_after_the_sign_in_is_looked_up_again(
    app, talk, front_door, go2rtc, upstream, monkeypatch
):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(config, "STREAM_LINGER_SECONDS", 0)
    enable_directly(talk, cameras={OTHER: {"camera_id": 9, "name": "Shed"}})
    with TestClient(app).websocket_connect("/ws/ring?src=front_door") as ws:
        assert ws.receive_json() == {"type": "ringoff/stage", "value": "dialing"}
    assert calls_of(go2rtc, "PATCH")[0]["name"] == "front_door_ring"
    assert talk.live_state(DEVICE) == "ready"


def test_a_live_view_is_refused_for_an_unknown_stream(app, talk, front_door, go2rtc):
    from fastapi.testclient import TestClient

    enable_directly(talk)
    with TestClient(app).websocket_connect("/ws/ring?src=exec:id") as ws:
        message = ws.receive_json()
    assert message["type"] == "error"
    assert "code" not in message
    assert go2rtc.calls == []


def test_other_go2rtc_errors_are_relayed_as_they_are(
    app, talk, front_door, go2rtc, no_hold, monkeypatch
):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(config, "STREAM_LINGER_SECONDS", 0)
    enable_directly(talk)
    error = {"type": "error", "value": "webrtc/offer: codecs not matched"}
    monkeypatch.setattr(talk.ws_lib, "connect", lambda url: FakeUpstream(url, error))
    with TestClient(app).websocket_connect("/ws/ring?src=front_door") as ws:
        ws.receive_json()  # stage
        ws.send_text(offer())
        assert ws.receive_json() == error
    assert talk.key_is_fresh()


def test_the_live_view_has_no_time_limit_of_its_own(
    app, talk, front_door, go2rtc, upstream, monkeypatch
):
    """The browser's "Still watching?" and hidden-tab stop end a forgotten live
    view; the separate talk connection's 300 s server-side cap is gone."""
    from fastapi.testclient import TestClient

    monkeypatch.setattr(config, "STREAM_LINGER_SECONDS", 0)
    enable_directly(talk)
    with TestClient(app).websocket_connect("/ws/ring?src=front_door") as ws:
        ws.receive_json()  # stage
        ws.send_text(offer())
        assert ws.receive_json()["type"] == "webrtc/answer"
        time.sleep(0.3)
        ws.send_text(offer("v=0 sendrecv"))
        while ws.receive_json()["type"] != "webrtc/answer":
            pass


@pytest.mark.parametrize("path", ["/ws/video?src=front_door", "/ws/talk?src=front_door"])
def test_the_old_live_sockets_are_gone(app, path):
    from fastapi.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect), TestClient(app).websocket_connect(path) as ws:
        ws.receive_json()


def test_the_live_source_setting_is_gone(app, talk):
    from fastapi.testclient import TestClient

    assert TestClient(app).post("/api/talk/live-source", json={"value": "auto"}).status_code in (
        404,
        405,
    )
    assert "live_source" not in talk.public_status()


def test_live_debug_is_local_and_filtered(app, talk, front_door, upstream, go2rtc, caplog):
    from fastapi.testclient import TestClient

    enable_directly(talk)
    caplog.set_level("INFO", logger="openring.live_debug")
    with TestClient(app).websocket_connect("/ws/ring?src=front_door&trace=abcd1234") as ws:
        ws.send_text('live-debug:{"ice":"checking","packets":7,"play":"secret","sdp":"secret"}')
        ws.send_text('live-debug:{"packets":9999}')
        ws.send_text(offer())
        while ws.receive_json()["type"] != "webrtc/answer":
            pass
    assert upstream.instances[0].sent == [offer()]
    assert "live-debug abcd1234" in caplog.text
    assert "answer sent" in caplog.text
    assert "browser ice=checking packets=7" in caplog.text
    assert "packets=9999" not in caplog.text
    assert "play=secret" not in caplog.text
    assert "sdp=secret" not in caplog.text


@pytest.mark.parametrize("trace", [None, "bad\ntrace", "123456789"])
def test_live_debug_requires_valid_trace(trace, caplog):
    from openring.live_debug import LiveDebug

    caplog.set_level("INFO", logger="openring.live_debug")
    LiveDebug(trace).sample('{"packets":7}')
    assert "live-debug" not in caplog.text


def test_live_report_returns_only_this_viewers_milestones(
    app, talk, front_door, upstream, go2rtc, monkeypatch
):
    from fastapi.testclient import TestClient

    enable_directly(talk)
    monkeypatch.setattr(talk.webrtc, "webrtc_candidates", lambda host: ["private-address"])
    events = []
    with TestClient(app).websocket_connect("/ws/ring?src=front_door&trace=1234abcd&report=1") as ws:
        ws.send_text(offer())
        for _ in range(12):
            message = ws.receive_json()
            if message["type"] == "ringoff/debug":
                assert set(message) == {"type", "value", "elapsedMs"}
                assert message["elapsedMs"] >= 0
                events.append(message["value"])
                if message["value"] == "extra candidates sent=1":
                    break
    assert events == [
        "request received",
        "viewer joined",
        "registered",
        "go2rtc connected",
        "answer sent",
        "extra candidates sent=1",
    ]


def test_reset_drops_lingering_stream_and_redials(
    app, talk, front_door, go2rtc, upstream, no_hold, monkeypatch
):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(config, "STREAM_LINGER_SECONDS", 30)
    enable_directly(talk)

    with TestClient(app) as client:
        with client.websocket_connect("/ws/ring?src=front_door") as ws:
            ws.send_text(offer())
            assert ws.receive_json() == {"type": "ringoff/stage", "value": "dialing"}
            assert ws.receive_json()["type"] == "webrtc/answer"

        assert len(no_hold) == 1
        assert not no_hold[0].closed

        with client.websocket_connect(
            "/ws/ring?src=front_door&reset=1&trace=1234abcd&report=1"
        ) as ws:
            ws.send_text(offer())
            milestones = []
            while True:
                msg = ws.receive_json()
                if msg["type"] == "ringoff/debug":
                    milestones.append(msg["value"])
                if msg["type"] == "webrtc/answer":
                    break

        assert no_hold[0].closed, "the lingering hold for the stuck session was closed"
        assert "stream reset" in milestones
        assert calls_of(go2rtc, "DELETE") == [{"src": "front_door_ring"}]
        assert len(calls_of(go2rtc, "PATCH")) == 2


def test_reset_preserves_confirmed_active_stream_for_other_viewer(
    app, talk, front_door, go2rtc, upstream, no_hold, monkeypatch
):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(config, "STREAM_LINGER_SECONDS", 30)
    enable_directly(talk)

    with TestClient(app) as client, client.websocket_connect("/ws/ring?src=front_door") as ws1:
        ws1.send_text(offer())
        assert ws1.receive_json() == {"type": "ringoff/stage", "value": "dialing"}
        assert ws1.receive_json()["type"] == "webrtc/answer"
        ws1.send_text(json.dumps({"type": "ringoff/playing"}))
        # Wait until _read_client marks the stream confirmed.
        assert wait_for(
            lambda: (
                talk._state.sessions is not None
                and "front_door_ring" in talk._state.sessions.streams
                and talk._state.sessions.streams["front_door_ring"].confirmed
            )
        )

        with client.websocket_connect("/ws/ring?src=front_door&reset=1") as ws2:
            ws2.send_text(offer())
            assert ws2.receive_json() == {"type": "ringoff/stage", "value": "dialing"}
            assert ws2.receive_json()["type"] == "webrtc/answer"

        assert not no_hold[0].closed
        assert calls_of(go2rtc, "DELETE") == []
        assert len(calls_of(go2rtc, "PATCH")) == 1
        assert all("ringoff/playing" not in m for m in upstream.instances[0].sent)


def test_reset_drops_unconfirmed_stream_even_before_previous_viewer_leaves(
    app, talk, front_door, go2rtc, no_hold, monkeypatch
):
    monkeypatch.setattr(config, "STREAM_LINGER_SECONDS", 30)
    enable_directly(talk)

    async def scenario():
        s = talk.sessions()
        first = s.join("front_door", front_door, 42)
        await s.ensure_registered(first)
        s.keep_alive(first)
        assert not first.confirmed

        # Retry arrives before the stuck viewer finished tearing down.
        second = s.join("front_door", front_door, 42, reset=True)
        assert second is not first
        await s.ensure_registered(second)

        # A late answer from the old viewer must not reopen a hold on the
        # new stream under the discarded entry.
        s.keep_alive(first)
        assert first.hold is None
        s.keep_alive(second)

        # The old viewer leaving afterwards must not disturb the new stream.
        s.leave(first)
        assert s.streams["front_door_ring"] is second
        assert second.viewers == 1
        s.leave(second)
        await s.close_all()

    asyncio.run(scenario())
    assert len(no_hold) == 2
    assert all(hold.closed for hold in no_hold)
    assert len(calls_of(go2rtc, "PATCH")) == 2
    assert calls_of(go2rtc, "DELETE") == [{"src": "front_door_ring"}, {"src": "front_door_ring"}]


def test_saved_reply_uses_ring_backchannel_without_viewers(talk, front_door, go2rtc):
    enable_directly(talk)
    filename = "a" * 32 + ".webm"

    async def run():
        assert await talk.play_saved_reply(DEVICE, filename)
        assert talk.sessions().streams["front_door_ring"].viewers == 0
        await talk.shutdown()

    asyncio.run(run())
    assert go2rtc.methods() == [
        ("GET", "/api/ring"),
        ("PATCH", "/api/streams"),
        ("POST", "/api/streams"),
        ("DELETE", "/api/streams"),
    ]
    assert go2rtc.calls[2][2] == {
        "src": f"ffmpeg:/replies/{filename}#audio=opus",
        "dst": "front_door_ring",
    }


def test_saved_reply_needs_live_setup_and_a_server_filename(talk, front_door, go2rtc):
    assert not asyncio.run(talk.play_saved_reply(DEVICE, "a" * 32 + ".ogg"))
    with pytest.raises(talk.TalkError):
        asyncio.run(talk.play_saved_reply(DEVICE, "../other.webm#video=copy"))
    assert not go2rtc.calls
