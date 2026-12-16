"""RTSP URL construction, go2rtc config handling and camera auto-discovery."""


# ── RTSP URLs ─────────────────────────────────────────────────────────────────

def test_no_credentials_produces_no_userinfo(app):
    """ring-mqtt runs its RTSP server unauthenticated unless configured."""
    assert app.rtsp_url("abc123") == "rtsp://ring-mqtt:8554/abc123_live"


def test_ring_mqtt_credentials_are_used_and_encoded(app, ring_config):
    ring_config(livestream_user="ring/user", livestream_pass="p@ss:w0rd!")
    assert app.rtsp_url("abc123") == (
        "rtsp://ring%2Fuser:p%40ss%3Aw0rd%21@ring-mqtt:8554/abc123_live"
    )


def test_env_fallback_encodes_the_at_sign(app, monkeypatch):
    """An unescaped '@' put a second one in the URL, making it unparseable."""
    monkeypatch.setattr(app, "RTSP_USER", "me@example.com")
    monkeypatch.setattr(app, "RTSP_PASS", "hunter2")
    assert app.rtsp_url("abc123") == (
        "rtsp://me%40example.com:hunter2@ring-mqtt:8554/abc123_live"
    )


def test_go2rtc_host_can_differ_from_the_webapp_host(app, monkeypatch):
    """go2rtc resolves the URL inside its own container, not in this process."""
    monkeypatch.setattr(app, "RTSP_HOST", "localhost")
    assert app.rtsp_url("abc") == "rtsp://localhost:8554/abc_live"
    assert app.rtsp_url("abc", "ring-mqtt") == "rtsp://ring-mqtt:8554/abc_live"


# ── go2rtc config ─────────────────────────────────────────────────────────────

def test_config_is_created_when_missing(app):
    """A file bind-mount over a missing file makes Docker create a directory."""
    assert not app.GO2RTC_CONFIG.exists()
    app.ensure_go2rtc_config()
    assert app.GO2RTC_CONFIG.exists()
    assert app.go2rtc_streams() == {}


def test_created_config_leaves_8555_to_webrtc(app):
    """`rtsp: listen: ':8555'` collides with go2rtc's WebRTC port."""
    app.ensure_go2rtc_config()
    text = app.GO2RTC_CONFIG.read_text()
    assert "webrtc:" in text
    assert "rtsp:" not in text


def test_streams_are_parsed_from_the_config(app):
    app.GO2RTC_CONFIG.parent.mkdir(parents=True)
    app.GO2RTC_CONFIG.write_text(
        "streams:\n  front_door: rtsp://ring-mqtt:8554/aabbcc_live\n"
    )
    assert app.go2rtc_streams() == {"front_door": "aabbcc"}


def test_placeholder_urls_are_repaired(app, ring_config):
    """Pre-1.2.6 configs hold ${RTSP_USER} that go2rtc no longer receives."""
    ring_config(livestream_user="u", livestream_pass="p")
    app.GO2RTC_CONFIG.parent.mkdir(parents=True)
    app.GO2RTC_CONFIG.write_text(
        "streams:\n"
        "  front_door: rtsp://${RTSP_USER}:${RTSP_PASS}@ring-mqtt:8554/aabbcc_live\n"
        "  # back_door: commented out\n"
    )
    app.sync_go2rtc_credentials()
    text = app.GO2RTC_CONFIG.read_text()

    assert "rtsp://u:p@ring-mqtt:8554/aabbcc_live" in text
    assert "${RTSP_USER}" not in text
    assert "# back_door: commented out" in text, "comments must survive the rewrite"
    assert app.go2rtc_streams() == {"front_door": "aabbcc"}


def test_wrong_host_is_corrected(app, monkeypatch):
    """A backend running outside Docker writes a host go2rtc cannot resolve.

    The match pattern is rebuilt per call, so a host change takes effect
    without reimporting the module.
    """
    monkeypatch.setattr(app, "RTSP_HOST", "localhost")
    app.GO2RTC_CONFIG.parent.mkdir(parents=True)
    app.GO2RTC_CONFIG.write_text(
        "streams:\n  cam: rtsp://localhost:8554/aabbcc_live\n"
    )
    app.sync_go2rtc_credentials()
    assert "rtsp://ring-mqtt:8554/aabbcc_live" in app.GO2RTC_CONFIG.read_text()


def test_foreign_streams_are_left_alone(app):
    """Hand-added streams pointing elsewhere must not be rewritten."""
    app.GO2RTC_CONFIG.parent.mkdir(parents=True)
    app.GO2RTC_CONFIG.write_text(
        "streams:\n  garage: rtsp://192.168.1.50:554/some_live\n"
    )
    app.sync_go2rtc_credentials()
    assert "rtsp://192.168.1.50:554/some_live" in app.GO2RTC_CONFIG.read_text()


# ── Auto-discovery ────────────────────────────────────────────────────────────

def test_new_camera_is_added(app):
    app._check_auto_discovery("ddeeff112233")
    assert app.go2rtc_streams() == {"camera_112233": "ddeeff112233"}
    assert "${RTSP_USER}" not in app.GO2RTC_CONFIG.read_text()


def test_known_camera_is_not_added_twice(app):
    app._check_auto_discovery("ddeeff112233")
    before = app.GO2RTC_CONFIG.read_text()
    app._discovered_devices.clear()          # forget the in-memory shortcut
    app._check_auto_discovery("ddeeff112233")
    assert app.GO2RTC_CONFIG.read_text() == before


def test_api_success_avoids_a_container_restart(app, monkeypatch):
    """Restarting go2rtc drops everyone currently watching a stream."""
    restarts = []
    monkeypatch.setattr(app, "restart_go2rtc", lambda: restarts.append(1))
    monkeypatch.setattr(app, "_go2rtc_put_stream", lambda name, src: True)
    app._check_auto_discovery("aabbccddeeff")
    assert restarts == []


def test_restart_is_the_fallback_when_the_api_fails(app, monkeypatch):
    import threading
    restarts = []
    monkeypatch.setattr(app, "restart_go2rtc", lambda: restarts.append(1))
    monkeypatch.setattr(app, "_go2rtc_put_stream", lambda name, src: False)
    app._check_auto_discovery("aabbccddeeff")
    for t in threading.enumerate():          # discovery restarts on a thread
        if t is not threading.current_thread():
            t.join(timeout=2)
    assert restarts == [1]


# ── WebRTC candidates and video proxy lifecycle ──────────────────────────────

import asyncio as _asyncio
import json as _json


def test_candidates_use_the_host_the_browser_used(app):
    c = app.webrtc_candidates("192.168.1.20:8080")
    assert any(" udp " in x and "192.168.1.20 8555 typ host" in x for x in c)
    assert any(" tcp " in x and "tcptype passive" in x for x in c)


def test_candidates_handle_ipv6_hosts(app):
    assert all("fe80::1 8555" in x for x in app.webrtc_candidates("[fe80::1]:8080"))


def test_candidates_resolve_hostnames(app):
    assert any("127.0.0.1 8555" in x for x in app.webrtc_candidates("localhost:8080"))


def test_candidate_host_can_be_overridden(app, monkeypatch):
    monkeypatch.setattr(app, "WEBRTC_CANDIDATE_HOST", "10.0.0.5")
    assert all("10.0.0.5" in x for x in app.webrtc_candidates("proxy.example:443"))


def test_unresolvable_hosts_produce_no_candidates(app):
    assert app.webrtc_candidates("does-not-exist.invalid") == []


def addresses(candidates):
    return list(dict.fromkeys(c.split()[4] for c in candidates))


def test_several_candidate_hosts_can_be_configured(app, monkeypatch):
    """One box, several addresses: LAN and VPN. A browser ignores the ones it
    cannot reach."""
    monkeypatch.setattr(app, "WEBRTC_CANDIDATE_HOST", "192.168.1.20, 100.64.0.7 ,,fd7a::1")
    candidates = app.webrtc_candidates("pi.does-not-exist.invalid:8080")

    assert addresses(candidates) == ["192.168.1.20", "100.64.0.7", "fd7a::1"]
    assert len(candidates) == 6                         # udp + tcp each
    assert len({c.split()[0] for c in candidates}) == 6, "foundations must be distinct"


def test_the_browsers_host_is_added_to_the_configured_ones(app, monkeypatch):
    monkeypatch.setattr(app, "WEBRTC_CANDIDATE_HOST", "100.64.0.7")
    assert addresses(app.webrtc_candidates("192.168.1.20:8080")) == [
        "100.64.0.7", "192.168.1.20"]
    assert addresses(app.webrtc_candidates("localhost:8080"))[0] == "100.64.0.7"
    assert "127.0.0.1" in addresses(app.webrtc_candidates("localhost:8080"))


def test_an_address_is_not_offered_twice(app, monkeypatch):
    monkeypatch.setattr(app, "WEBRTC_CANDIDATE_HOST", "192.168.1.20,192.168.1.20")
    assert len(app.webrtc_candidates("192.168.1.20:8080")) == 2


def test_configured_hostnames_are_resolved(app, monkeypatch):
    monkeypatch.setattr(app, "WEBRTC_CANDIDATE_HOST", "localhost")
    assert "127.0.0.1" in addresses(app.webrtc_candidates(""))


def test_an_unresolvable_host_is_reported_by_the_preflight(app, monkeypatch, capsys):
    """It was a log line only; the user just saw a player that never used
    WebRTC and fell back to something far heavier."""
    monkeypatch.setattr(app, "_tcp_open", lambda host, port, timeout=2.0: True)

    def check():
        result = _asyncio.run(app.setup_preflight())
        return result, next(c for c in result["checks"] if c["key"] == "webrtc")

    assert check()[1]["ok"] is True, "nothing to report before anyone has connected"

    assert app.webrtc_candidates("pi.does-not-exist.invalid:8080") == []
    assert app.webrtc_candidates("pi.does-not-exist.invalid:8080") == []
    result, webrtc = check()
    assert webrtc["ok"] is False and webrtc["required"] is False
    assert "pi.does-not-exist.invalid" in webrtc["hint"]
    assert "WEBRTC_CANDIDATE_HOST" in webrtc["hint"]
    assert result["ok"] is True, "it must not block setup"
    assert capsys.readouterr().out.count("cannot resolve") == 1, "logged once, not per viewer"

    app.webrtc_candidates("192.168.1.20:8080")
    assert check()[1] == {"key": "webrtc", "label": "WebRTC address", "ok": True,
                          "required": False, "hint": None}


def test_a_configured_host_silences_the_report(app, monkeypatch):
    monkeypatch.setattr(app, "WEBRTC_CANDIDATE_HOST", "192.168.1.20")
    assert app.webrtc_candidates("pi.does-not-exist.invalid:8080") != []
    assert app._webrtc_unresolved is None


def test_mdns_names_are_left_to_the_browser(app, monkeypatch):
    def no_mdns(*args, **kwargs):           # as inside a container
        raise OSError("Name or service not known")

    monkeypatch.setattr(app.socket, "getaddrinfo", no_mdns)
    assert addresses(app.webrtc_candidates("ringpi.local:8080")) == ["ringpi.local"]
    assert app._webrtc_unresolved is None


class FakeUpstream:
    """go2rtc after the WebRTC handshake: answers once, then stays silent."""

    def __init__(self, url):
        self.sent = []
        self.closed = False
        FakeUpstream.last = self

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
            await _asyncio.sleep(0.01)
        yield _json.dumps({"type": "webrtc/answer", "value": "v=0"})
        await _asyncio.Event().wait()          # silent forever, like go2rtc


def test_proxy_adds_candidates_after_the_answer(app, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(app.ws_lib, "connect", FakeUpstream)
    # websocket_connect always uses "testserver" as Host, so the browser's
    # address arrives the way a reverse proxy would pass it.
    with TestClient(app.app).websocket_connect(
            "/ws/video?src=front", headers={"x-forwarded-host": "192.168.1.20:8080"}) as ws:
        ws.send_text(_json.dumps({"type": "webrtc/offer", "value": "v=0"}))
        assert ws.receive_json()["type"] == "webrtc/answer"
        candidate = ws.receive_json()
        assert candidate["type"] == "webrtc/candidate"
        assert "192.168.1.20 8555 typ host" in candidate["value"]


def test_leaving_closes_the_go2rtc_session(app, monkeypatch):
    """Otherwise the Ring livestream keeps running with nobody watching."""
    from fastapi.testclient import TestClient
    import time
    monkeypatch.setattr(app.ws_lib, "connect", FakeUpstream)
    with TestClient(app.app).websocket_connect("/ws/video?src=front") as ws:
        ws.send_text(_json.dumps({"type": "webrtc/offer", "value": "v=0"}))
        ws.receive_json()
    for _ in range(100):
        if FakeUpstream.last.closed:
            break
        time.sleep(0.02)
    assert FakeUpstream.last.closed
