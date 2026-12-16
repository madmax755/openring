"""Waking slow battery cameras before go2rtc asks for their stream.

go2rtc gives ring-mqtt 5 s to answer DESCRIBE; a waking battery doorbell
needs over 20 s. The webapp therefore holds its own RTSP session open first.
"""

import asyncio
import json
import threading
import time

import pytest
import websockets as ws_lib

from openring import config, stream_holds


class FakeRingMqtt:
    """An RTSP server that answers DESCRIBE after `delay` and records traffic.

    `status` may be a list, answered one per DESCRIBE with the last repeating;
    "close" hangs up without answering.
    """

    server: asyncio.Server
    port: int

    def __init__(self, delay=0.0, status="200 OK"):
        self.delay = delay
        self.statuses = list(status) if isinstance(status, list) else [status]
        self.requests: list[str] = []
        self.connected = threading.Event()
        self.closed = threading.Event()
        self.loop = asyncio.new_event_loop()
        ready = threading.Event()

        async def handle(reader, writer):
            self.connected.set()
            try:
                while line := await reader.readline():
                    if line.strip() and b"RTSP/1.0" in line:
                        self.requests.append(line.decode())
                        while (await reader.readline()).strip():
                            pass  # headers
                        if line.startswith(b"DESCRIBE"):
                            # Like ring-mqtt: wait for the camera, but notice
                            # a client that hangs up in the meantime.
                            hangup = asyncio.ensure_future(reader.read(1))
                            done, _ = await asyncio.wait({hangup}, timeout=self.delay)
                            if hangup in done and not hangup.result():
                                return
                            hangup.cancel()
                            await asyncio.gather(hangup, return_exceptions=True)
                            status = (
                                self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
                            )
                            if status == "close":
                                writer.close()
                                return
                        else:
                            status = "200 OK"
                        writer.write(f"RTSP/1.0 {status}\r\nCSeq: 1\r\n\r\n".encode())
                        await writer.drain()
            except Exception:  # the fake only has to stop serving, not report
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
        # Stop the loop thread too: other tests join every running thread.
        self.loop.call_soon_threadsafe(self.server.close)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(2)


@pytest.fixture
def ring_mqtt(app, monkeypatch):
    servers = []

    def make(**kw):
        server = FakeRingMqtt(**kw)
        servers.append(server)
        monkeypatch.setattr(config, "RTSP_HOST", "127.0.0.1")
        monkeypatch.setattr(config, "RTSP_PORT", str(server.port))
        monkeypatch.setattr(stream_holds.RtspHold, "KEEPALIVE_INTERVAL", 0.05)
        return server

    yield make
    for server in servers:
        server.stop()


def test_hold_waits_for_a_slow_camera_and_keeps_it_awake(app, ring_mqtt):
    camera = ring_mqtt(delay=0.5)

    async def run():
        hold = stream_holds.RtspHold("abc")
        started = time.monotonic()
        assert await hold.open() is True
        waited = time.monotonic() - started
        await asyncio.sleep(0.3)  # several keepalive periods
        hold.close()
        return waited

    waited = asyncio.run(run())
    assert waited >= 0.5
    assert camera.requests[0].startswith("DESCRIBE rtsp://127.0.0.1:")
    assert "/abc_live RTSP/1.0" in camera.requests[0]
    assert sum(r.startswith("OPTIONS") for r in camera.requests) >= 3
    assert camera.closed.wait(2), "closing the hold must end the session"


def test_hold_reports_a_camera_that_does_not_come_up(app, ring_mqtt, monkeypatch):
    # A 404 is retried for as long as the wake-up budget lasts.
    monkeypatch.setattr(config, "STREAM_WAKE_TIMEOUT", 0.5)
    monkeypatch.setattr(stream_holds.RtspHold, "RETRY_BACKOFF", 0.05)
    camera = ring_mqtt(status="404 Not Found")
    assert asyncio.run(stream_holds.RtspHold("abc").open()) is False
    assert len(camera.requests) > 1


def describes(camera):
    return [r for r in camera.requests if r.startswith("DESCRIBE")]


def test_hold_retries_a_transient_404(app, ring_mqtt, monkeypatch, caplog):
    """ring-mqtt answers 404 within seconds while the previous live stream is
    still being torn down. Giving up there left a returning viewer with
    nothing, although the same request works a moment later."""
    monkeypatch.setattr(stream_holds.RtspHold, "RETRY_BACKOFF", 0.05)
    camera = ring_mqtt(status=["404 Not Found", "404 Not Found", "404 Not Found", "200 OK"])

    async def run():
        hold = stream_holds.RtspHold("abc")
        try:
            return await hold.open()
        finally:
            hold.close()

    assert asyncio.run(run()) is True
    assert len(describes(camera)) == 4
    log = caplog.text
    assert log.count("404 Not Found — retrying") == 1, "one line per reason, not per attempt"
    assert "awake after" in log
    assert "(4 attempts)" in log


def test_hold_retries_when_the_connection_is_dropped(app, ring_mqtt, monkeypatch):
    monkeypatch.setattr(stream_holds.RtspHold, "RETRY_BACKOFF", 0.05)
    camera = ring_mqtt(status=["close", "200 OK"])

    async def run():
        hold = stream_holds.RtspHold("abc")
        try:
            return await hold.open()
        finally:
            hold.close()

    assert asyncio.run(run()) is True
    assert len(describes(camera)) == 2


def test_hold_backs_off_between_retries(app, ring_mqtt, monkeypatch):
    monkeypatch.setattr(stream_holds.RtspHold, "RETRY_BACKOFF", 0.1)
    ring_mqtt(status=["404 Not Found", "404 Not Found", "200 OK"])

    async def run():
        hold = stream_holds.RtspHold("abc")
        started = time.monotonic()
        await hold.open()
        hold.close()
        return time.monotonic() - started

    assert asyncio.run(run()) >= 0.3  # 0.1 s, then 0.2 s


def test_hold_stays_within_the_wake_budget(app, ring_mqtt, monkeypatch, caplog):
    monkeypatch.setattr(config, "STREAM_WAKE_TIMEOUT", 0.6)
    monkeypatch.setattr(stream_holds.RtspHold, "RETRY_BACKOFF", 0.1)
    ring_mqtt(status="404 Not Found")

    async def run():
        started = time.monotonic()
        result = await stream_holds.RtspHold("abc").open()
        return result, time.monotonic() - started

    result, took = asyncio.run(run())
    assert result is False
    assert took <= 0.7
    log = caplog.text
    assert log.count("retrying") == 1
    assert "failed after" in log
    assert "404 Not Found" in log


def test_hold_does_not_retry_refused_credentials(app, ring_mqtt, monkeypatch):
    monkeypatch.setattr(stream_holds.RtspHold, "RETRY_BACKOFF", 0.05)
    camera = ring_mqtt(status="401 Unauthorized")
    assert asyncio.run(stream_holds.RtspHold("abc").open()) is False
    assert len(describes(camera)) == 1


def test_hold_fails_fast_when_ring_mqtt_is_not_there(app, monkeypatch):
    """Nothing to wait for, and go2rtc can then report the error to the player."""
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]  # free, and closed again below
    monkeypatch.setattr(config, "RTSP_HOST", "127.0.0.1")
    monkeypatch.setattr(config, "RTSP_PORT", str(port))

    started = time.monotonic()
    assert asyncio.run(stream_holds.RtspHold("abc").open()) is False
    assert time.monotonic() - started < 2


def test_cancelling_stops_the_retries_at_once(app, ring_mqtt, monkeypatch):
    """The proxy cancels the wake-up when the viewer leaves."""
    monkeypatch.setattr(stream_holds.RtspHold, "RETRY_BACKOFF", 30)  # asleep between tries
    camera = ring_mqtt(status="404 Not Found")

    async def run():
        hold = stream_holds.RtspHold("abc")
        waking = asyncio.create_task(hold.open())
        while not describes(camera):
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.1)
        started = time.monotonic()
        waking.cancel()
        await asyncio.gather(waking, return_exceptions=True)
        hold.close()
        return waking.cancelled(), time.monotonic() - started

    cancelled, took = asyncio.run(run())
    assert cancelled
    assert took < 0.5
    assert len(describes(camera)) == 1


def test_hold_sends_ring_mqtt_credentials(app, ring_mqtt, ring_config):
    camera = ring_mqtt()
    ring_config(livestream_user="viewer", livestream_pass="p@ss")

    async def run():
        hold = stream_holds.RtspHold("abc")
        await hold.open()
        hold.close()

    asyncio.run(run())
    assert camera.requests, "no DESCRIBE received"


def _streams(app):
    config.GO2RTC_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    config.GO2RTC_CONFIG.write_text("streams:\n  front: rtsp://ring-mqtt:8554/abc_live\n")


class FakeGo2rtc:
    connected_at: list = []

    def __init__(self, url):
        FakeGo2rtc.connected_at.append(time.monotonic())
        self.sent = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def send(self, message):
        self.sent.append(message)

    def __aiter__(self):
        return self._messages()

    async def _messages(self):
        while not self.sent:
            await asyncio.sleep(0.01)
        yield json.dumps({"type": "webrtc/answer", "value": "v=0"})
        await asyncio.Event().wait()


def test_proxy_asks_go2rtc_only_once_the_camera_is_awake(app, ring_mqtt, monkeypatch):
    from fastapi.testclient import TestClient

    # This client's event loop ends with the request; nothing may linger on it.
    monkeypatch.setattr(config, "STREAM_LINGER_SECONDS", 0)
    _streams(app)
    ring_mqtt(delay=0.5)
    FakeGo2rtc.connected_at = []
    monkeypatch.setattr(ws_lib, "connect", FakeGo2rtc)

    with TestClient(app).websocket_connect("/ws/video?src=front") as ws:
        sent = time.monotonic()
        ws.send_text(json.dumps({"type": "webrtc/offer", "value": "v=0"}))
        assert ws.receive_json()["type"] == "webrtc/answer"

    assert FakeGo2rtc.connected_at[0] - sent >= 0.45, "go2rtc was asked before the camera woke"


def test_leaving_while_the_camera_wakes_stops_waking_it(app, ring_mqtt, monkeypatch):
    """With lingering switched off. With it on, see the linger tests below."""
    from fastapi.testclient import TestClient

    monkeypatch.setattr(config, "STREAM_LINGER_SECONDS", 0)
    _streams(app)
    camera = ring_mqtt(delay=5)
    FakeGo2rtc.connected_at = []
    monkeypatch.setattr(ws_lib, "connect", FakeGo2rtc)

    with TestClient(app).websocket_connect("/ws/video?src=front"):
        assert camera.connected.wait(2)
    assert camera.closed.wait(2), "the RTSP session must close when the viewer leaves"
    assert FakeGo2rtc.connected_at == [], "go2rtc must not be asked after the viewer left"


# ── One shared hold per camera, kept up briefly after the last viewer ─────────


@pytest.fixture
def linger(app, monkeypatch):
    def set_linger(seconds):
        monkeypatch.setattr(config, "STREAM_LINGER_SECONDS", seconds)

    set_linger(0.3)
    return set_linger


def test_concurrent_viewers_share_one_describe(app, ring_mqtt, linger):
    """A second viewer joining a camera that is still waking used to start a
    second wake-up of its own."""
    camera = ring_mqtt(delay=0.3)

    async def run():
        first = stream_holds.join_hold("abc")
        await asyncio.sleep(0.1)  # first is mid-wake
        second = stream_holds.join_hold("abc")
        assert first is second
        assert first.viewers == 2
        results = await asyncio.gather(first.ready(), second.ready())
        first.leave(), second.leave()
        stream_holds.close_all_holds()
        return results

    assert asyncio.run(run()) == [True, True]
    assert len(describes(camera)) == 1


def test_lingering_keeps_the_stream_for_a_returning_viewer(app, ring_mqtt, linger):
    camera = ring_mqtt(delay=0.2)

    async def run():
        shared = stream_holds.join_hold("abc")
        assert await shared.ready()
        shared.leave()
        await asyncio.sleep(0.15)  # within the linger period
        assert not camera.closed.is_set(), "the stream must outlive its viewer briefly"

        started = time.monotonic()
        again = stream_holds.join_hold("abc")
        assert await again.ready()
        took = time.monotonic() - started
        again.leave()
        stream_holds.close_all_holds()
        return took

    assert asyncio.run(run()) < 0.05, "a returning viewer must not wait for a wake-up"
    assert len(describes(camera)) == 1


def test_the_stream_is_closed_when_the_linger_expires(app, ring_mqtt, linger):
    camera = ring_mqtt()

    async def run():
        shared = stream_holds.join_hold("abc")
        await shared.ready()
        shared.leave()
        await asyncio.sleep(0.6)
        return stream_holds.holds

    assert asyncio.run(run()) == {}
    assert camera.closed.wait(2), "the RTSP session must end after the linger period"


def test_rejoining_cancels_the_pending_close(app, ring_mqtt, linger):
    camera = ring_mqtt()

    async def run():
        shared = stream_holds.join_hold("abc")
        await shared.ready()
        shared.leave()
        await asyncio.sleep(0.2)
        again = stream_holds.join_hold("abc")  # 0.1 s before it would close
        await asyncio.sleep(0.5)  # well past the original expiry
        assert not camera.closed.is_set()
        assert again.viewers == 1
        again.leave()
        await asyncio.sleep(0.5)

    asyncio.run(run())
    assert camera.closed.wait(2)
    assert len(describes(camera)) == 1


def test_leaving_mid_wake_keeps_waking_through_the_linger(app, ring_mqtt, linger):
    """Production log: the viewer left before the 16 s start-up finished, the
    stream was torn down 3 ms after it came up, and the next open paid the
    full wait again."""
    linger(1.0)
    camera = ring_mqtt(delay=0.3)

    async def run():
        shared = stream_holds.join_hold("abc")
        await asyncio.sleep(0.05)
        shared.leave()  # gone while it wakes
        await asyncio.sleep(0.4)  # the camera is up meanwhile
        again = stream_holds.join_hold("abc")
        started = time.monotonic()
        assert await again.ready()
        took = time.monotonic() - started
        again.leave()
        stream_holds.close_all_holds()
        return took

    assert asyncio.run(run()) < 0.05
    assert len(describes(camera)) == 1


def test_a_failed_wake_is_not_kept_and_is_retried_by_the_next_viewer(app, ring_mqtt, linger):
    camera = ring_mqtt(status=["401 Unauthorized", "200 OK"])

    async def run():
        shared = stream_holds.join_hold("abc")
        assert await shared.ready() is False
        shared.leave()
        assert stream_holds.holds == {}, "nothing to linger for"
        again = stream_holds.join_hold("abc")
        assert await again.ready() is True
        again.leave()
        stream_holds.close_all_holds()

    asyncio.run(run())
    assert len(describes(camera)) == 2


def test_a_viewer_after_a_failure_while_others_watch_starts_afresh(app, ring_mqtt, linger):
    camera = ring_mqtt(status=["401 Unauthorized", "200 OK"])

    async def run():
        first = stream_holds.join_hold("abc")
        assert await first.ready() is False  # first still connected
        second = stream_holds.join_hold("abc")
        assert await second.ready() is True
        first.leave(), second.leave()
        stream_holds.close_all_holds()

    asyncio.run(run())
    assert len(describes(camera)) == 2


def test_lingering_can_be_switched_off(app, ring_mqtt, linger):
    linger(0)
    camera = ring_mqtt()

    async def run():
        shared = stream_holds.join_hold("abc")
        await shared.ready()
        shared.leave()
        return dict(stream_holds.holds)

    assert asyncio.run(run()) == {}
    assert camera.closed.wait(2)


def test_cameras_are_held_independently(app, ring_mqtt, linger):
    camera = ring_mqtt()

    async def run():
        a, b = stream_holds.join_hold("aaa"), stream_holds.join_hold("bbb")
        assert a is not b
        await asyncio.gather(a.ready(), b.ready())
        a.leave(), b.leave()
        assert set(stream_holds.holds) == {"aaa", "bbb"}
        stream_holds.close_all_holds()
        assert stream_holds.holds == {}

    asyncio.run(run())
    assert {r.split()[1].rsplit("/", 1)[1] for r in describes(camera)} == {"aaa_live", "bbb_live"}


def _start_app(app, monkeypatch):
    """The app with its lifespan, so one event loop serves every request —
    as in production — but without a broker."""
    import paho.mqtt.client as mqtt
    from fastapi.testclient import TestClient

    monkeypatch.setattr(mqtt.Client, "connect_async", lambda self, *a, **kw: None)
    monkeypatch.setattr(mqtt.Client, "loop_start", lambda self: None)
    monkeypatch.setattr(mqtt.Client, "loop_stop", lambda self: None)
    return TestClient(app)


def test_a_reopened_player_reuses_the_lingering_stream(app, ring_mqtt, linger, monkeypatch):
    """End to end through /ws/video: close the player, open it again."""
    linger(5)
    _streams(app)
    camera = ring_mqtt(delay=0.3)
    FakeGo2rtc.connected_at = []
    monkeypatch.setattr(ws_lib, "connect", FakeGo2rtc)

    with _start_app(app, monkeypatch) as client:
        for _ in range(2):
            with client.websocket_connect("/ws/video?src=front") as ws:
                sent = time.monotonic()
                ws.send_text(json.dumps({"type": "webrtc/offer", "value": "v=0"}))
                assert ws.receive_json()["type"] == "webrtc/answer"
        second_wait = FakeGo2rtc.connected_at[1] - sent
        assert not camera.closed.is_set(), "still lingering"

    assert second_wait < 0.25, "the second open must not wait for a wake-up"
    assert len(describes(camera)) == 1
    assert camera.closed.wait(2), "shutdown must close lingering holds"
    assert stream_holds.holds == {}
