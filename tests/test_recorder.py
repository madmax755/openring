"""The recorder builds its own RTSP URLs and must agree with the webapp."""

import io
import json
import logging
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import ClassVar

import pytest

FFMPEG = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not installed")


@pytest.fixture
def rec(tmp_path, monkeypatch, caplog):
    import recorder

    caplog.set_level(logging.INFO, logger="openring.recorder")

    monkeypatch.setattr(recorder, "RING_MQTT_CONFIG", tmp_path / "config.json")
    monkeypatch.setattr(recorder, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(recorder, "VIDEO_PATH", tmp_path / "videos")
    monkeypatch.setattr(recorder, "RTSP_USER_ENV", "")
    monkeypatch.setattr(recorder, "RTSP_PASS_ENV", "")
    # Fresh run-time state: no overflowed reservation, no cached streams, no
    # remux worker, no broker outage.
    monkeypatch.setattr(recorder, "_state", recorder._State())
    # No go2rtc and an instantly awake camera unless a test sets them up: the
    # real hold would try to reach a host called ring-mqtt.
    monkeypatch.setattr(recorder, "GO2RTC_CONFIG", tmp_path / "go2rtc.yaml")
    monkeypatch.setattr(recorder, "GO2RTC_URL", "http://127.0.0.1:9")
    FakeHold.real = recorder.RtspHold
    monkeypatch.setattr(recorder, "RtspHold", FakeHold)
    FakeHold.opened.clear()
    recorder._stopping.clear()
    yield recorder
    # Let no worker outlive its test, then reset what the module keeps globally.
    recorder._stopping.set()
    wait_idle(recorder)
    recorder._stopping.clear()
    recorder._busy.clear()
    recorder._pending.clear()
    recorder._visit_start.clear()
    recorder._active.clear()


class FakeHold:
    """Stands in for RtspHold: a camera that is awake at once."""

    opened: ClassVar[list[FakeHold]] = []
    real: ClassVar[type | None] = None  # the RtspHold this one replaces

    def __init__(self, device_id):
        self.device_id, self.problem = device_id, ""
        self.up_at = time.monotonic()
        self.closed = False
        self._ended = threading.Event()
        FakeHold.opened.append(self)

    def start(self):
        return self

    failed = False

    @property
    def is_open(self):
        return not self.closed

    @property
    def ended(self):
        return self._ended.is_set()

    def wait(self, timeout):
        return not self.closed

    def close(self):
        self.closed = True
        self._ended.set()


def wait_idle(rec, timeout=10):
    """Block until every recording worker has finished."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with rec._lock:
            if not rec._busy:
                return
        time.sleep(0.01)
    raise AssertionError("recording workers did not finish")


def test_no_credentials_produces_no_userinfo(rec):
    assert rec.rtsp_url("abc123") == "rtsp://ring-mqtt:8554/abc123_live"


def test_credentials_are_percent_encoded(rec):
    rec.RING_MQTT_CONFIG.write_text(
        json.dumps({"livestream_user": "ring/user", "livestream_pass": "p@ss:w0rd!"})
    )
    assert rec.rtsp_url("abc123") == (
        "rtsp://ring%2Fuser:p%40ss%3Aw0rd%21@ring-mqtt:8554/abc123_live"
    )


def test_env_fallback_encodes_the_at_sign(rec, monkeypatch):
    monkeypatch.setattr(rec, "RTSP_USER_ENV", "me@example.com")
    monkeypatch.setattr(rec, "RTSP_PASS_ENV", "hunter2")
    assert rec.rtsp_url("abc") == "rtsp://me%40example.com:hunter2@ring-mqtt:8554/abc_live"


def test_ring_mqtt_config_wins_over_the_environment(rec, monkeypatch):
    monkeypatch.setattr(rec, "RTSP_USER_ENV", "env-user")
    monkeypatch.setattr(rec, "RTSP_PASS_ENV", "env-pass")
    rec.RING_MQTT_CONFIG.write_text(
        json.dumps({"livestream_user": "cfg-user", "livestream_pass": "cfg-pass"})
    )
    assert "cfg-user:cfg-pass@" in rec.rtsp_url("abc")


def test_a_corrupt_config_falls_back_to_the_environment(rec, monkeypatch):
    monkeypatch.setattr(rec, "RTSP_USER_ENV", "env-user")
    monkeypatch.setattr(rec, "RTSP_PASS_ENV", "env-pass")
    rec.RING_MQTT_CONFIG.write_text("{not json")
    assert "env-user:env-pass@" in rec.rtsp_url("abc")


def test_settings_defaults_apply_without_a_file(rec):
    settings = rec.load_settings()
    assert settings["record_motion"] is True
    assert settings["record_duration"] == 60


def test_settings_are_read_from_the_shared_file(rec):
    """The webapp writes this file; the recorder re-reads it on every event."""
    rec.SETTINGS_FILE.write_text(json.dumps({"record_duration": 120}))
    assert rec.load_settings()["record_duration"] == 120
    assert rec.load_settings()["record_ding"] is True


def test_recording_respects_the_motion_toggle(rec, monkeypatch):
    rec.SETTINGS_FILE.write_text(json.dumps({"record_motion": False}))
    started = []
    monkeypatch.setattr(rec.subprocess, "Popen", lambda *a, **k: started.append(a))

    rec.record("abc123", "motion")

    assert started == []


def test_recording_respects_the_ding_toggle(rec, monkeypatch):
    rec.SETTINGS_FILE.write_text(json.dumps({"record_ding": False}))
    started = []
    monkeypatch.setattr(rec.subprocess, "Popen", lambda *a, **k: started.append(a))

    rec.record("abc123", "ding")

    assert started == []


# ── Failure handling ──────────────────────────────────────────────────────────


def mp4_bytes(media: int) -> bytes:
    """A file laid out like a finished clip: ftyp, moov, then the media."""
    ftyp = (16).to_bytes(4, "big") + b"ftypisom" + bytes(4)
    moov = (16).to_bytes(4, "big") + b"moov" + bytes(8)
    mdat = (8 + media).to_bytes(4, "big") + b"mdat" + b"x" * media
    return ftyp + moov + mdat


class FakeProc:
    """Stands in for an ffmpeg process."""

    def __init__(self, returncode=0, stderr=b"", writes=None, out=None):
        self.returncode = returncode
        self.stderr = io.BytesIO(stderr)
        self.signals = []
        if writes is not None and out is not None:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(writes)

    def wait(self, timeout=None):
        return self.returncode

    def poll(self):
        return self.returncode

    def terminate(self):
        self.signals.append("TERM")

    def kill(self):
        self.signals.append("KILL")


def fake_ffmpeg(monkeypatch, rec, **kw):
    """Replace Popen with a FakeProc that "records" to the path ffmpeg was given."""
    seen = {}

    def popen(cmd, **popen_kw):
        seen["cmd"], seen["kw"] = cmd, popen_kw
        seen["proc"] = FakeProc(out=Path(cmd[-1]), **kw)
        return seen["proc"]

    monkeypatch.setattr(rec.subprocess, "Popen", popen)
    return seen


def test_a_nonzero_exit_is_a_failure(rec, monkeypatch, tmp_path):
    out = tmp_path / "clip.mp4"
    fake_ffmpeg(
        monkeypatch,
        rec,
        returncode=1,
        stderr=b"Connection refused",
        writes=mp4_bytes(rec.MIN_CLIP_BYTES),
    )
    ok, reason = rec.run_ffmpeg("cam", out, 5)
    assert ok is False
    assert "Connection refused" in reason
    assert list(tmp_path.iterdir()) == [], "nothing may be left behind"


def test_an_empty_clip_is_a_failure(rec, monkeypatch, tmp_path):
    """ffmpeg can exit 0 having written nothing — that was logged as "saved"."""
    out = tmp_path / "clip.mp4"
    fake_ffmpeg(monkeypatch, rec, writes=b"tiny")
    ok, reason = rec.run_ffmpeg("cam", out, 5)
    assert ok is False
    assert "empty" in reason
    assert list(tmp_path.iterdir()) == [], "the stub file should be cleaned up"


def test_a_missing_file_is_a_failure(rec, monkeypatch, tmp_path):
    fake_ffmpeg(monkeypatch, rec)
    ok, reason = rec.run_ffmpeg("cam", tmp_path / "clip.mp4", 5)
    assert ok is False
    assert "no file" in reason


def test_a_real_clip_succeeds(rec, monkeypatch, tmp_path):
    out = tmp_path / "clip.mp4"
    fake_ffmpeg(monkeypatch, rec, writes=mp4_bytes(rec.MIN_CLIP_BYTES))
    assert rec.run_ffmpeg("cam", out, 5) == (True, "")
    assert [p.name for p in tmp_path.iterdir()] == ["clip.mp4"]


def test_a_clip_without_an_index_is_a_failure(rec, monkeypatch, tmp_path):
    """What a killed ffmpeg leaves: plenty of bytes, nothing a browser can play."""
    out = tmp_path / "clip.mp4"
    fake_ffmpeg(monkeypatch, rec, writes=mp4_bytes(0)[:16] + bytes(rec.MIN_CLIP_BYTES))
    ok, reason = rec.run_ffmpeg("cam", out, 5)
    assert ok is False
    assert "index" in reason
    assert list(tmp_path.iterdir()) == []


def test_a_clip_is_invisible_to_the_recordings_browser_until_finished(rec, monkeypatch, tmp_path):
    """The webapp lists *.mp4 and refuses names starting with a dot."""
    out = tmp_path / "20260101_120000_motion.mp4"
    seen = fake_ffmpeg(monkeypatch, rec, writes=mp4_bytes(rec.MIN_CLIP_BYTES))
    listed = []
    real_wait = FakeProc.wait

    def wait(self, timeout=None):  # "while ffmpeg runs"
        listed.extend(tmp_path.glob("*.mp4"))
        return real_wait(self, timeout)

    monkeypatch.setattr(FakeProc, "wait", wait)
    assert rec.run_ffmpeg("cam", out, 5) == (True, "")

    target = Path(seen["cmd"][-1])
    assert target.name.startswith(".")
    assert target.suffix != ".mp4"
    assert listed == []
    assert out.exists()
    assert not target.exists()
    # The temporary name carries no usable extension, so the format is explicit.
    cmd = seen["cmd"]
    assert cmd[cmd.index("-f") + 1] == "mp4"
    assert cmd.index("-f") > cmd.index("-i")


def test_a_hung_ffmpeg_is_killed(rec, monkeypatch, tmp_path):
    class Hung(FakeProc):
        def wait(self, timeout=None):
            if timeout is not None:
                raise rec.subprocess.TimeoutExpired("ffmpeg", timeout)
            return self.returncode

    out = tmp_path / "clip.mp4"
    procs = []

    def popen(cmd, **kw):
        procs.append(Hung(writes=mp4_bytes(rec.MIN_CLIP_BYTES), out=Path(cmd[-1])))
        return procs[-1]

    monkeypatch.setattr(rec.subprocess, "Popen", popen)
    monkeypatch.setattr(rec, "WAKE_TIMEOUT", -15)  # a 1 s limit in all
    ok, reason = rec.run_ffmpeg("cam", out, 1)
    assert ok is False
    assert "time limit" in reason
    assert procs[0].signals == ["KILL"]
    assert list(tmp_path.iterdir()) == [], "the partial clip must not survive"


def test_ffmpeg_output_is_kept_bounded(rec, monkeypatch, tmp_path):
    """A warning per packet adds up to megabytes; only the tail is needed."""
    noise = b"Non-monotonic DTS in output stream\n" * 50_000  # 1.7 MB
    tail = bytearray()
    rec._drain(io.BytesIO(noise + b"the actual error\n"), tail)
    assert len(tail) <= rec.STDERR_TAIL

    fake_ffmpeg(monkeypatch, rec, returncode=1, stderr=noise + b"the actual error\n")
    assert rec.run_ffmpeg("cam", tmp_path / "clip.mp4", 5) == (False, "the actual error")


def test_ffmpeg_does_not_read_our_stdin_and_can_be_signalled(rec, monkeypatch, tmp_path):
    """-nostdin makes ffmpeg 7.0 ignore SIGTERM until the clip is complete."""
    seen = fake_ffmpeg(monkeypatch, rec)
    rec.run_ffmpeg("cam", tmp_path / "clip.mp4", 5)
    assert "-nostdin" not in seen["cmd"]
    assert seen["kw"]["stdin"] == rec.subprocess.DEVNULL


def test_the_stream_password_is_not_logged(rec, monkeypatch, tmp_path):
    monkeypatch.setattr(rec, "RTSP_USER_ENV", "me@example.com")
    monkeypatch.setattr(rec, "RTSP_PASS_ENV", "hunter2")
    url = rec.rtsp_url("cam")
    fake_ffmpeg(
        monkeypatch, rec, returncode=1, stderr=f"Error opening input file {url}.\n".encode()
    )
    ok, reason = rec.run_ffmpeg("cam", tmp_path / "clip.mp4", 5)
    assert ok is False
    assert "hunter2" not in reason
    assert "example.com" not in reason
    assert "ring-mqtt:8554/cam_live" in reason


def test_recording_retries_before_giving_up(rec, monkeypatch, tmp_path):
    """Ring streams often are not up yet the instant an event fires."""
    monkeypatch.setattr(rec, "RETRY_DELAY", 0)
    monkeypatch.setattr(rec, "VIDEO_PATH", tmp_path)
    attempts = []

    def fail(device_id, out, duration):
        attempts.append(device_id)
        return False, "stream not ready"

    monkeypatch.setattr(rec, "run_ffmpeg", fail)
    rec.record("cam", "motion")
    wait_idle(rec)

    assert len(attempts) == rec.RECORD_ATTEMPTS


def test_unknown_free_space_does_not_block_recording(rec, monkeypatch, tmp_path):
    monkeypatch.setattr(rec, "VIDEO_PATH", tmp_path)
    monkeypatch.setattr(rec, "free_bytes", lambda path: -1)
    started = []
    monkeypatch.setattr(rec, "run_ffmpeg", lambda *a: started.append(a) or (True, ""))
    rec.record("cam", "motion")
    wait_idle(rec)
    assert len(started) == 1


def test_a_second_event_during_retries_does_not_start_a_second_recording(
    rec, monkeypatch, tmp_path
):
    """Motion and ding arrive together on a doorbell press; one ffmpeg per stream."""
    monkeypatch.setattr(rec, "VIDEO_PATH", tmp_path)
    monkeypatch.setattr(rec, "free_bytes", lambda path: -1)
    clock = [0.0]
    monkeypatch.setattr(rec, "_clock", lambda: clock[0])
    release = rec.threading.Event()
    started = []

    def slow(device_id, out, duration):
        started.append(device_id)
        release.wait(5)
        clock[0] += 2 + duration  # stream wake-up, then the whole clip
        return True, ""

    monkeypatch.setattr(rec, "run_ffmpeg", slow)
    rec.record("cam", "motion")
    clock[0] = 0.5
    rec.record("cam", "ding")
    release.set()
    wait_idle(rec)

    assert started == ["cam"]
    # Released afterwards, so the next event records again.
    assert "cam" not in rec._busy
    assert "cam" not in rec._pending


def test_a_non_utf8_payload_does_not_crash_the_recorder(rec):
    class Msg:
        topic = "ring/loc/camera/cam/motion/state"
        payload = b"\xff\xfe"
        retain = False

    rec.on_message(None, None, Msg())  # must not raise


# ── Which events are recorded ─────────────────────────────────────────────────


def recorded(rec, monkeypatch, tmp_path):
    """Route recordings into a list instead of ffmpeg."""
    monkeypatch.setattr(rec, "VIDEO_PATH", tmp_path / "videos")
    monkeypatch.setattr(rec, "free_bytes", lambda path: -1)
    calls = []
    monkeypatch.setattr(
        rec,
        "run_ffmpeg",
        lambda device_id, out, duration: (
            calls.append((device_id, out.name, duration)) or (True, "")
        ),
    )
    return calls


def test_a_disabled_camera_is_not_recorded(rec, monkeypatch, tmp_path):
    """Hidden in the dashboard means nobody would ever see these clips."""
    rec.SETTINGS_FILE.write_text(json.dumps({"disabled_cameras": ["hidden"]}))
    calls = recorded(rec, monkeypatch, tmp_path)

    rec.record("hidden", "motion")
    rec.record("hidden", "ding")
    rec.record("shown", "motion")
    wait_idle(rec)

    assert [c[0] for c in calls] == ["shown"]
    assert not (rec.VIDEO_PATH / "hidden").exists()


@pytest.mark.parametrize("value", [None, "abc", {"a": 1}, "cam"])
def test_a_malformed_disabled_list_does_not_stop_recording(rec, monkeypatch, tmp_path, value):
    rec.SETTINGS_FILE.write_text(json.dumps({"disabled_cameras": value}))
    calls = recorded(rec, monkeypatch, tmp_path)
    rec.record("cam", "motion")
    wait_idle(rec)
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("value", "expected"), [("90", 90), ("1 min", 60), (None, 60), (0, 1), (10**9, 3600)]
)
def test_a_bad_duration_setting_does_not_stop_recording(
    rec, monkeypatch, tmp_path, value, expected
):
    rec.SETTINGS_FILE.write_text(json.dumps({"record_duration": value}))
    calls = recorded(rec, monkeypatch, tmp_path)
    rec.record("cam", "motion")
    wait_idle(rec)
    assert [c[2] for c in calls] == [expected]


@pytest.mark.parametrize("device_id", ["..", ".", "", "a b", "a?x=1", "cam;rm"])
def test_a_hostile_device_id_is_ignored(rec, monkeypatch, tmp_path, device_id):
    """The id comes from an MQTT topic anyone on the broker can publish."""
    calls = recorded(rec, monkeypatch, tmp_path)

    class Msg:
        topic = f"ring/loc/camera/{device_id}/motion/state"
        payload = b"ON"
        retain = False

    rec.on_message(None, None, Msg())
    wait_idle(rec)
    assert calls == []
    assert not rec._busy


def test_a_retained_message_is_not_an_event(rec, monkeypatch, tmp_path):
    """The broker replays retained state on every (re)subscribe."""
    calls = recorded(rec, monkeypatch, tmp_path)

    class Msg:
        topic = "ring/loc/camera/cam/motion/state"
        payload = b"ON"
        retain = True

    rec.on_message(None, None, Msg())
    wait_idle(rec)
    assert calls == []

    Msg.retain = False
    rec.on_message(None, None, Msg())
    wait_idle(rec)
    assert len(calls) == 1


# ── Events during a recording ─────────────────────────────────────────────────


def scripted(rec, monkeypatch, tmp_path, script):
    """Run recordings against a fake clock. script(n, clock) is called while
    clip n "records" and may move the clock and fire further events; the clip
    then ends 2 s (stream wake-up) plus its length after it began."""
    monkeypatch.setattr(rec, "VIDEO_PATH", tmp_path / "videos")
    monkeypatch.setattr(rec, "free_bytes", lambda path: -1)
    clock = [0.0]
    monkeypatch.setattr(rec, "_clock", lambda: clock[0])
    clips = []

    def run(device_id, out, duration):
        began = clock[0]
        clips.append((out.name.split("_")[-1], duration))
        ok = script(len(clips), clock)
        clock[0] = began + 2 + duration
        return (True, "") if ok is not False else (False, "stream not ready")

    monkeypatch.setattr(rec, "run_ffmpeg", run)
    monkeypatch.setattr(rec, "RETRY_DELAY", 0)
    return clips


def test_an_event_late_in_a_recording_gets_a_follow_up_clip(rec, monkeypatch, tmp_path):
    """The visitor who rings 40 s into a motion clip was cut off after 20 s."""

    def script(n, clock):
        if n == 1:
            clock[0] = 40
            rec.record("cam", "ding")

    clips = scripted(rec, monkeypatch, tmp_path, script)
    rec.record("cam", "motion")
    wait_idle(rec)

    # First clip ran 0→62; the ding at 40 is owed footage until 100.
    assert clips == [("motion.mp4", 60), ("ding.mp4", 38)]


def test_follow_up_clips_are_bounded(rec, monkeypatch, tmp_path):
    """Continuous motion must not keep a battery camera streaming forever."""

    def script(n, clock):
        # Late in each clip, so none of them is covered by the one before.
        clock[0] += 45
        rec.record("cam", "motion")

    clips = scripted(rec, monkeypatch, tmp_path, script)
    rec.record("cam", "motion")
    wait_idle(rec)

    assert len(clips) == 1 + rec.MAX_FOLLOW_UPS
    assert all(length <= 60 for _, length in clips)
    assert not rec._pending


def test_a_ding_early_in_a_motion_clip_needs_no_clip_of_its_own(rec, monkeypatch, tmp_path):
    """One visit, one clip: the visitor walked up (motion) and rang 10 s
    later; the motion clip went on to show them for another 52 s."""

    def script(n, clock):
        if n == 1:
            clock[0] = 10
            rec.record("cam", "ding")

    clips = scripted(rec, monkeypatch, tmp_path, script)
    rec.record("cam", "motion")
    wait_idle(rec)

    assert clips == [("motion.mp4", 60)]
    assert not rec._busy
    assert not rec._pending
    assert not rec._visit_start


def test_a_ding_the_clip_covered_only_briefly_is_followed_up(rec, monkeypatch, tmp_path):
    """Seen for less than VISIT_COVERAGE: the rest of the visit is recorded."""

    def script(n, clock):
        if n == 1:
            clock[0] = 62 - rec.VISIT_COVERAGE + 1
            rec.record("cam", "ding")

    clips = scripted(rec, monkeypatch, tmp_path, script)
    rec.record("cam", "motion")
    wait_idle(rec)

    assert [kind for kind, _ in clips] == ["motion.mp4", "ding.mp4"]


def test_short_clips_need_only_cover_their_own_length(rec, monkeypatch, tmp_path):
    rec.SETTINGS_FILE.write_text(json.dumps({"record_duration": 20}))

    def script(n, clock):
        if n == 1:
            clock[0] = 1  # the 0→22 clip shows the ding for 21 s
            rec.record("cam", "ding")

    clips = scripted(rec, monkeypatch, tmp_path, script)
    rec.record("cam", "motion")
    wait_idle(rec)

    assert clips == [("motion.mp4", 20)]


def test_an_event_after_the_visit_window_is_a_visit_of_its_own(rec, monkeypatch, tmp_path):
    """Long clips: motion 80 s in is somebody new, owed its full length."""
    rec.SETTINGS_FILE.write_text(json.dumps({"record_duration": 120}))

    def script(n, clock):
        if n == 1:
            clock[0] = rec.VISIT_WINDOW + 20
            rec.record("cam", "motion")

    clips = scripted(rec, monkeypatch, tmp_path, script)
    rec.record("cam", "motion")
    wait_idle(rec)

    # First clip 0→122; the motion at 80 is owed footage until 200.
    assert clips == [("motion.mp4", 120), ("motion.mp4", 78)]


def test_a_failed_recording_is_not_followed_up(rec, monkeypatch, tmp_path):
    """Three failed attempts already said the stream is down."""

    def script(n, clock):
        clock[0] += 1
        rec.record("cam", "ding")
        return False

    clips = scripted(rec, monkeypatch, tmp_path, script)
    rec.record("cam", "motion")
    wait_idle(rec)

    assert len(clips) == rec.RECORD_ATTEMPTS
    assert not rec._pending


# ── Disk space ────────────────────────────────────────────────────────────────


def make_clip(folder: Path, name: str, size: int, age_days: float = 0.0) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    clip = folder / name
    clip.write_bytes(b"x" * size)
    when = time.time() - age_days * 86400
    os.utime(clip, (when, when))
    return clip


def fake_disk(rec, monkeypatch, tmp_path, other_data: int, capacity: int):
    """A volume whose free space follows the clips actually on it."""
    monkeypatch.setattr(rec, "VIDEO_PATH", tmp_path)

    def free(path):
        used = sum(f.stat().st_size for f in tmp_path.rglob("*") if f.is_file())
        return max(0, capacity - other_data - used)

    monkeypatch.setattr(rec, "free_bytes", free)


def test_a_full_disk_drops_the_oldest_clips_to_keep_recording(rec, monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(rec, "MIN_FREE_BYTES", 5000)
    oldest = make_clip(tmp_path / "a", "1_motion.mp4", 2000, age_days=9)
    older = make_clip(tmp_path / "b", "2_ding.mp4", 2000, age_days=8)
    newer = make_clip(tmp_path / "a", "3_motion.mp4", 2000, age_days=1)
    fake_disk(rec, monkeypatch, tmp_path, other_data=0, capacity=8000)  # 2000 free
    started = []
    monkeypatch.setattr(rec, "run_ffmpeg", lambda *a: started.append(a) or (True, ""))

    rec.record("cam", "motion")
    wait_idle(rec)

    assert len(started) == 1
    assert not oldest.exists()
    assert not older.exists()
    assert newer.exists(), "only as many clips as it takes"
    assert "deleted the 2 oldest clips" in caplog.text


def test_clips_are_not_sacrificed_when_that_cannot_make_room(rec, monkeypatch, tmp_path, caplog):
    """Something else filled the disk: deleting clips would lose them for nothing."""
    monkeypatch.setattr(rec, "MIN_FREE_BYTES", 5000)
    clip = make_clip(tmp_path / "a", "1_motion.mp4", 2000, age_days=9)
    fake_disk(rec, monkeypatch, tmp_path, other_data=6000, capacity=8000)  # 0 free
    started = []
    monkeypatch.setattr(rec, "run_ffmpeg", lambda *a: started.append(a) or (True, ""))

    rec.record("cam", "motion")
    wait_idle(rec)

    assert started == []
    assert clip.exists()
    assert "not recording" in caplog.text


def test_making_room_is_bounded(rec, monkeypatch, tmp_path):
    monkeypatch.setattr(rec, "MIN_FREE_BYTES", 5000)
    monkeypatch.setattr(rec, "MAX_EVICT_CLIPS", 3)
    clips = [make_clip(tmp_path / "a", f"{i}_motion.mp4", 1000, age_days=10 - i) for i in range(8)]
    fake_disk(rec, monkeypatch, tmp_path, other_data=0, capacity=9000)  # 1000 free

    assert rec.make_room("cam") is False  # needs 4 clips, may take 3
    assert all(c.exists() for c in clips)


def test_unfinished_clips_do_not_count_as_clips_to_drop(rec, monkeypatch, tmp_path):
    monkeypatch.setattr(rec, "MIN_FREE_BYTES", 5000)
    part = make_clip(tmp_path / "a", ".1_motion.mp4.part", 4000, age_days=9)
    fake_disk(rec, monkeypatch, tmp_path, other_data=0, capacity=8000)
    assert rec.make_room("cam") is False
    assert part.exists()


# ── Retention sweep ───────────────────────────────────────────────────────────


def test_the_sweep_deletes_only_expired_clips(rec):
    rec.SETTINGS_FILE.write_text(json.dumps({"retention_days": 7}))
    old = make_clip(rec.VIDEO_PATH / "cam", "old_motion.mp4", rec.MIN_CLIP_BYTES, age_days=8)
    new = make_clip(rec.VIDEO_PATH / "cam", "new_motion.mp4", rec.MIN_CLIP_BYTES, age_days=6)
    other = make_clip(rec.VIDEO_PATH / "cam", "notes.txt", 10, age_days=99)

    assert rec.sweep_once() == (1, 0)
    assert not old.exists()
    assert new.exists()
    assert other.exists()


def test_retention_zero_keeps_everything_but_still_removes_leftovers(rec):
    rec.SETTINGS_FILE.write_text(json.dumps({"retention_days": 0}))
    old = make_clip(rec.VIDEO_PATH / "cam", "old_motion.mp4", rec.MIN_CLIP_BYTES, age_days=999)
    stub = make_clip(rec.VIDEO_PATH / "cam", "stub_motion.mp4", 0, age_days=1)

    assert rec.sweep_once() == (0, 1)
    assert old.exists()
    assert not stub.exists()


def test_the_sweep_removes_what_a_killed_ffmpeg_left_behind(rec):
    cam = rec.VIDEO_PATH / "cam"
    dead_part = make_clip(cam, ".a_motion.mp4.part", 500_000, age_days=0.1)
    dead_stub = make_clip(cam, "b_motion.mp4", 100, age_days=0.1)
    empty = make_clip(cam, "c_ding.mp4", 0, age_days=0.1)
    # Seconds old: could be a recording that is just starting.
    fresh_part = make_clip(cam, ".d_motion.mp4.part", 0)
    fresh_stub = make_clip(cam, "e_motion.mp4", 0)
    good = make_clip(cam, "f_motion.mp4", rec.MIN_CLIP_BYTES, age_days=0.1)

    assert rec.sweep_once() == (0, 3)
    assert not dead_part.exists()
    assert not dead_stub.exists()
    assert not empty.exists()
    assert fresh_part.exists()
    assert fresh_stub.exists()
    assert good.exists()


def test_the_sweep_leaves_a_recording_camera_alone(rec):
    """A camera waiting a long time for its stream has an old, empty temp file."""
    part = make_clip(rec.VIDEO_PATH / "cam", ".a_motion.mp4.part", 0, age_days=0.1)
    rec._busy.add("cam")
    try:
        assert rec.sweep_once() == (0, 0)
    finally:
        rec._busy.discard("cam")
    assert part.exists()


def test_a_bad_retention_setting_falls_back_to_the_default(rec):
    rec.SETTINGS_FILE.write_text(json.dumps({"retention_days": "forever"}))
    old = make_clip(rec.VIDEO_PATH / "cam", "old_motion.mp4", rec.MIN_CLIP_BYTES, age_days=31)
    new = make_clip(rec.VIDEO_PATH / "cam", "new_motion.mp4", rec.MIN_CLIP_BYTES, age_days=29)
    assert rec.sweep_once() == (1, 0)
    assert not old.exists()
    assert new.exists()


def test_the_sweep_runs_at_start_not_an_hour_later(rec, monkeypatch):
    """A container that restarts within the hour never reached its first sweep."""
    swept = threading.Event()
    monkeypatch.setattr(rec, "sweep_once", swept.set)
    worker = threading.Thread(target=rec.cleanup_old_recordings, daemon=True)
    worker.start()
    assert swept.wait(2)
    rec._stopping.set()  # also ends the thread
    worker.join(2)
    assert not worker.is_alive()


# ── Shutdown ──────────────────────────────────────────────────────────────────


def test_shutdown_stops_ffmpeg_and_refuses_new_recordings(rec, monkeypatch, tmp_path):
    monkeypatch.setattr(rec, "VIDEO_PATH", tmp_path)
    monkeypatch.setattr(rec, "free_bytes", lambda path: -1)
    done = threading.Event()

    class Running(FakeProc):
        def wait(self, timeout=None):
            done.wait(5)
            return self.returncode

        def terminate(self):
            super().terminate()
            done.set()

    procs = []

    def popen(cmd, **kw):
        procs.append(
            Running(returncode=255, writes=mp4_bytes(rec.MIN_CLIP_BYTES), out=Path(cmd[-1]))
        )
        return procs[-1]

    monkeypatch.setattr(rec.subprocess, "Popen", popen)
    rec.record("cam", "motion")
    deadline = time.monotonic() + 5
    while not rec._active and time.monotonic() < deadline:
        time.sleep(0.01)

    rec.stop_recordings(grace=5)

    assert procs[0].signals == ["TERM"]
    assert len(procs) == 1, "a stopped recording must not be retried"
    assert not rec._busy
    # ffmpeg finalised the file on SIGTERM, so what was recorded is kept.
    clips = [p.name for p in (tmp_path / "cam").iterdir()]
    assert len(clips) == 1
    assert clips[0].endswith("_motion.mp4")

    rec.record("cam", "ding")
    assert len(procs) == 1
    assert not rec._busy


def test_shutdown_kills_an_ffmpeg_that_ignores_sigterm(rec, monkeypatch, tmp_path):
    monkeypatch.setattr(rec, "VIDEO_PATH", tmp_path)
    monkeypatch.setattr(rec, "free_bytes", lambda path: -1)
    done = threading.Event()

    class Stubborn(FakeProc):
        def wait(self, timeout=None):
            done.wait(5)
            return self.returncode

        def kill(self):
            super().kill()
            done.set()

    procs = []

    def popen(cmd, **kw):  # killed mid-clip: bytes on disk, no index
        procs.append(Stubborn(returncode=-9, writes=bytes(rec.MIN_CLIP_BYTES), out=Path(cmd[-1])))
        return procs[-1]

    monkeypatch.setattr(rec.subprocess, "Popen", popen)
    rec.record("cam", "motion")
    deadline = time.monotonic() + 5
    while not rec._active and time.monotonic() < deadline:
        time.sleep(0.01)

    rec.stop_recordings(grace=0.2)

    assert procs[0].signals == ["TERM", "KILL"]
    assert not rec._busy
    assert list((tmp_path / "cam").iterdir()) == []


# ── MQTT connection ───────────────────────────────────────────────────────────


class FakeBroker:
    """Just enough MQTT to accept a connection and acknowledge subscriptions."""

    def __init__(self, port):
        self.subscribed, self.received = threading.Event(), b""
        self.server = socket.create_server(("127.0.0.1", port))
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        try:
            conn, _ = self.server.accept()
            with conn:
                conn.settimeout(5)
                while True:
                    data = conn.recv(4096)
                    if not data:
                        return
                    if data[0] == 0x10:  # CONNECT → CONNACK
                        conn.sendall(b"\x20\x02\x00\x00")
                        continue
                    self.received += data
                    if (
                        b"ring/+/camera/+/motion/state" in self.received
                        and b"ring/+/camera/+/ding/state" in self.received
                    ):
                        self.subscribed.set()
        except OSError:
            pass

    def close(self):
        self.server.close()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_the_recorder_waits_for_a_broker_that_is_not_up_yet(rec, monkeypatch, caplog):
    """A blocking connect() raised here and the container crash-looped."""
    port = free_port()
    monkeypatch.setattr(rec, "MQTT_HOST", "127.0.0.1")
    monkeypatch.setattr(rec, "MQTT_PORT", port)

    client = rec.build_client()  # must not raise
    loop = threading.Thread(
        target=client.loop_forever, kwargs={"retry_first_connection": True}, daemon=True
    )
    loop.start()
    broker = None
    try:
        time.sleep(0.5)
        assert loop.is_alive(), "the loop must survive a refused connection"
        broker = FakeBroker(port)
        assert broker.subscribed.wait(10), "never connected once the broker came up"
    finally:
        client.disconnect()
        loop.join(5)
        if broker:
            broker.close()
    assert "not reachable" in caplog.text


def test_a_refused_connection_does_not_subscribe(rec):
    class Refused:
        is_failure = True

    class Client:
        topics: ClassVar[list[str]] = []

        def subscribe(self, topic):
            self.topics.append(topic)

    rec.on_connect(Client(), None, None, Refused())
    assert Client.topics == []


def run_recorder(tmp_path, port):
    env = {
        **os.environ,
        "MQTT_HOST": "127.0.0.1",
        "MQTT_PORT": str(port),
        "VIDEO_PATH": str(tmp_path / "videos"),
        "SETTINGS_FILE": str(tmp_path / "settings.json"),
        "RING_MQTT_CONFIG": str(tmp_path / "config.json"),
    }
    script = Path(__file__).resolve().parents[1] / "recorder" / "recorder.py"
    return subprocess.Popen(
        [sys.executable, "-u", str(script)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def test_the_process_survives_a_missing_broker_and_exits_cleanly_on_sigterm(tmp_path):
    """As PID 1 in a container an unhandled SIGTERM is ignored: docker stop then
    waits 10 s and SIGKILLs everything, ffmpeg included."""
    proc = run_recorder(tmp_path, free_port())
    try:
        time.sleep(1.5)
        assert proc.poll() is None, proc.stdout.read()
        proc.send_signal(signal.SIGTERM)
        out, _ = proc.communicate(timeout=10)
    finally:
        proc.kill()
    assert proc.returncode == 0, out
    assert "not reachable" in out
    assert "stopping" in out
    assert "Traceback" not in out


# ── Against the real ffmpeg ───────────────────────────────────────────────────


def top_level_atoms(path: Path) -> list[str]:
    atoms, pos, data = [], 0, path.read_bytes()
    while pos + 8 <= len(data):
        size = int.from_bytes(data[pos : pos + 4], "big")
        atoms.append(data[pos + 4 : pos + 8].decode("latin1"))
        if size < 8:
            break
        pos += size
    return atoms


@pytest.fixture(scope="module")
def source(tmp_path_factory):
    """Ten seconds of video and audio to copy from, standing in for the stream."""
    assert FFMPEG is not None
    src = tmp_path_factory.mktemp("src") / "src.mp4"
    subprocess.run(
        [
            FFMPEG,
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x240:rate=20",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000",
            "-t",
            "10",
            "-c:v",
            "mpeg4",
            "-q:v",
            "2",
            "-g",
            "20",
            "-c:a",
            "aac",
            "-y",
            str(src),
        ],
        check=True,
    )
    return src


@needs_ffmpeg
def test_real_clips_have_their_index_in_front_without_a_second_pass(
    rec, monkeypatch, tmp_path, source
):
    """Browsers stall on MP4s whose index sits at the end (PR #2)."""
    monkeypatch.setattr(rec, "_input_args", lambda device_id: ["-i", str(source)])
    out = tmp_path / "clip.mp4"

    assert rec.run_ffmpeg("cam", out, 5) == (True, "")

    atoms = top_level_atoms(out)
    assert atoms.index("moov") < atoms.index("mdat")
    assert [p.name for p in tmp_path.iterdir()] == ["clip.mp4"]
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(out)],
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode == 0:  # ffprobe may be absent
        assert 4.5 < float(probe.stdout) < 5.5


@needs_ffmpeg
def test_an_index_that_outgrows_its_reservation_falls_back_to_faststart(
    rec, monkeypatch, tmp_path, source
):
    """The clip of that attempt is lost; the retry and every later clip are not."""
    monkeypatch.setattr(rec, "_input_args", lambda device_id: ["-i", str(source)])
    monkeypatch.setattr(rec, "MOOV_RESERVE_BASE", 64)
    monkeypatch.setattr(rec, "MOOV_RESERVE_PER_SEC", 0)
    out = tmp_path / "clip.mp4"

    ok, _reason = rec.run_ffmpeg("cam", out, 5)
    assert ok is False
    assert list(tmp_path.iterdir()) == []
    assert rec._mux_args(5) == ["-movflags", "+faststart"]

    assert rec.run_ffmpeg("cam", out, 5) == (True, "")
    atoms = top_level_atoms(out)
    assert atoms.index("moov") < atoms.index("mdat")


@needs_ffmpeg
def test_shutdown_keeps_what_a_real_ffmpeg_recorded_so_far(rec, monkeypatch, tmp_path, source):
    monkeypatch.setattr(rec, "_input_args", lambda device_id: ["-re", "-i", str(source)])
    monkeypatch.setattr(rec, "MIN_CLIP_BYTES", 1024)
    out = tmp_path / "clip.mp4"
    result = []
    worker = threading.Thread(target=lambda: result.append(rec.run_ffmpeg("cam", out, 10)))
    rec._busy.add("cam")  # as record() would have
    worker.start()
    time.sleep(2)
    assert list(tmp_path.glob("*.mp4")) == [], "nothing listed while recording"

    began = time.monotonic()
    stopper = threading.Thread(target=rec.stop_recordings)
    stopper.start()
    worker.join(8)
    rec._busy.discard("cam")
    stopper.join(8)

    assert time.monotonic() - began < 5, "ffmpeg must stop at once, not record on"
    assert result == [(True, "")]
    atoms = top_level_atoms(out)
    assert atoms.index("moov") < atoms.index("mdat")
    assert [p.name for p in tmp_path.iterdir()] == ["clip.mp4"]


@needs_ffmpeg
def test_a_killed_real_ffmpeg_leaves_no_clip(rec, monkeypatch, tmp_path, source):
    monkeypatch.setattr(rec, "_input_args", lambda device_id: ["-re", "-i", str(source)])
    out = tmp_path / "clip.mp4"
    result = []
    worker = threading.Thread(target=lambda: result.append(rec.run_ffmpeg("cam", out, 10)))
    worker.start()
    time.sleep(2)
    rec._active["cam"].kill()
    worker.join(8)

    assert result
    assert result[0][0] is False
    assert list(tmp_path.iterdir()) == []


# ── go2rtc stream names ───────────────────────────────────────────────────────

GO2RTC_YAML = """api:
  listen: ':1984'

webrtc:
  listen: ':8555'

# front_door: rtsp://ring-mqtt:8554/commented_live
streams:
  front_door: rtsp://u%40x:p%3Aw@ring-mqtt:8554/abc123_live
  "back yard": 'rtsp://ring-mqtt:8554/def456_live'
  garage:   # a source list
    - rtsp://ring-mqtt:8554/ghi789_live
    - ffmpeg:garage#video=h264
  other_cam: rtsp://192.168.1.20/stream1
  duplicate: rtsp://ring-mqtt:8554/abc123_live

log:
  level: rtsp://ring-mqtt:8554/notastream_live
"""


def test_stream_names_come_from_go2rtc_yaml(rec):
    rec.GO2RTC_CONFIG.write_text(GO2RTC_YAML)
    assert rec.go2rtc_streams() == {
        "abc123": "front_door",
        "def456": "back yard",
        "ghi789": "garage",
    }


def test_stream_names_are_cached_until_the_file_changes(rec, monkeypatch):
    rec.GO2RTC_CONFIG.write_text("streams:\n  one: rtsp://ring-mqtt:8554/aaa_live\n")
    assert rec.go2rtc_streams() == {"aaa": "one"}

    reads = []
    real = Path.read_text
    monkeypatch.setattr(
        Path, "read_text", lambda self, *a, **k: reads.append(self) or real(self, *a, **k)
    )
    assert rec.go2rtc_streams() == {"aaa": "one"}
    assert reads == []

    rec.GO2RTC_CONFIG.write_text("streams:\n  renamed: rtsp://ring-mqtt:8554/aaa_live\n")
    os.utime(rec.GO2RTC_CONFIG, ns=(1, 10**18))  # an mtime that surely differs
    assert rec.go2rtc_streams() == {"aaa": "renamed"}


def test_no_go2rtc_config_means_no_streams(rec):
    assert rec.go2rtc_streams() == {}


# ── Fake ring-mqtt RTSP server and fake go2rtc ────────────────────────────────


class FakeRtsp:
    """Answers DESCRIBE after `wake` seconds, like ring-mqtt once video flows."""

    def __init__(self, wake=0.3, status=b"RTSP/1.0 200 OK"):
        self.wake, self.status = wake, status
        self.events = []  # (name, time.monotonic())
        self.requests = []
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self.handle, args=(conn,), daemon=True).start()

    def handle(self, conn):
        self.events.append(("open", time.monotonic()))
        with conn:
            try:
                data = conn.recv(4096)
                self.requests.append(data)
                time.sleep(self.wake)
                conn.sendall(self.status + b"\r\nCSeq: 1\r\nContent-Length: 0\r\n\r\n")
                if not self.status.startswith(b"RTSP/1.0 200"):
                    return
                self.events.append(("up", time.monotonic()))
                while True:
                    data = conn.recv(4096)
                    if not data:
                        break
                    self.requests.append(data)
                    conn.sendall(b"RTSP/1.0 200 OK\r\nCSeq: 2\r\n\r\n")
            except OSError:
                pass
        self.events.append(("closed", time.monotonic()))

    def close(self):
        self.server.close()


class FakeGo2rtc:
    """go2rtc's /api/stream.mp4: serves `clip` for known stream names."""

    def __init__(self, clip: bytes, streams=("front_door",), pace=0.0, chunk=65536):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from urllib.parse import parse_qs, urlsplit

        fake = self
        self.requests = []  # (query, time.monotonic())
        self.finished = None

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object, **kwargs: object) -> None:
                pass

            def do_GET(self):
                url = urlsplit(self.path)
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                fake.requests.append((query, time.monotonic()))
                if url.path != "/api/stream.mp4" or query.get("src") not in streams:
                    self.send_error(404, "stream not found")
                    return
                self.send_response(200)
                self.send_header("Content-Type", 'video/mp4; codecs="avc1.640029,mp4a.40.2"')
                self.end_headers()
                try:
                    for i in range(0, len(clip), chunk):
                        self.wfile.write(clip[i : i + chunk])
                        self.wfile.flush()
                        time.sleep(pace)
                except OSError:
                    pass
                fake.finished = time.monotonic()
                self.close_connection = True

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(scope="module")
def fragmented(source, tmp_path_factory):
    """What go2rtc serves: fragmented MP4, moov right after ftyp."""
    assert FFMPEG is not None
    out = tmp_path_factory.mktemp("frag") / "frag.mp4"
    subprocess.run(
        [
            FFMPEG,
            "-loglevel",
            "error",
            "-i",
            str(source),
            "-c",
            "copy",
            "-movflags",
            "frag_keyframe+empty_moov",
            "-f",
            "mp4",
            "-y",
            str(out),
        ],
        check=True,
    )
    return out


def use_go2rtc(rec, monkeypatch, rtsp, go2rtc=None, url=None):
    """Point the recorder at the fakes, with the real RtspHold."""
    monkeypatch.setattr(rec, "RtspHold", FakeHold.real)
    monkeypatch.setattr(rec, "RTSP_HOST", "127.0.0.1")
    monkeypatch.setattr(rec, "RTSP_PORT", rtsp.port)
    monkeypatch.setattr(rec, "WAKE_TIMEOUT", 5)
    monkeypatch.setattr(rec, "free_bytes", lambda path: -1)
    monkeypatch.setattr(rec, "GO2RTC_URL", url or (go2rtc.url if go2rtc else "http://127.0.0.1:9"))
    rec.GO2RTC_CONFIG.write_text("streams:\n  front_door: rtsp://ring-mqtt:8554/cam_live\n")
    remuxed = []
    monkeypatch.setattr(rec, "schedule_remux", lambda out, d: remuxed.append(out))
    return remuxed


@needs_ffmpeg
def test_a_ding_is_recorded_through_go2rtc_once_the_camera_is_awake(
    rec, monkeypatch, fragmented, caplog
):
    rtsp = FakeRtsp(wake=0.5)
    go2rtc = FakeGo2rtc(fragmented.read_bytes())
    try:
        remuxed = use_go2rtc(rec, monkeypatch, rtsp, go2rtc)
        calls = []
        monkeypatch.setattr(rec, "run_ffmpeg", lambda *a: calls.append(a) or (False, "x"))

        rec.record("cam", "ding")
        wait_idle(rec)
        time.sleep(0.2)  # the fake notices the close on its thread
    finally:
        go2rtc.close()
        rtsp.close()

    assert calls == [], "ffmpeg must not be spawned when go2rtc works"
    clips = list((rec.VIDEO_PATH / "cam").iterdir())
    assert len(clips) == 1
    assert clips[0].name.endswith("_ding.mp4")
    assert clips[0].read_bytes() == fragmented.read_bytes()
    assert remuxed == clips

    query, asked_at = go2rtc.requests[0]
    assert query == {"src": "front_door", "duration": "60"}
    events = dict(rtsp.events)
    # Hold first, go2rtc only once the stream is up, hold closed after the clip.
    assert events["open"] < events["up"] <= asked_at
    assert events["closed"] >= go2rtc.finished
    assert rtsp.requests[0].startswith(b"DESCRIBE rtsp://127.0.0.1:")
    assert b"/cam_live RTSP/1.0" in rtsp.requests[0]
    out = caplog.text
    assert "latency from event: stream up +0.5s" in out
    assert "(go2rtc)" in out


@needs_ffmpeg
def test_the_hold_is_opened_before_anything_else(rec, monkeypatch, fragmented):
    """Ring's wake-up must not wait for the disk."""
    rtsp = FakeRtsp(wake=0.2)
    go2rtc = FakeGo2rtc(fragmented.read_bytes())
    try:
        use_go2rtc(rec, monkeypatch, rtsp, go2rtc)
        slow_disk = []

        def make_room(device_id):
            time.sleep(0.5)
            slow_disk.append(time.monotonic())
            return True

        monkeypatch.setattr(rec, "make_room", make_room)
        rec.record("cam", "motion")
        wait_idle(rec)
    finally:
        go2rtc.close()
        rtsp.close()
    assert dict(rtsp.events)["open"] < slow_disk[0] - 0.4


@needs_ffmpeg
def test_go2rtc_down_falls_back_to_ffmpeg(rec, monkeypatch, caplog):
    rtsp = FakeRtsp(wake=0.1)
    try:
        use_go2rtc(rec, monkeypatch, rtsp, url=f"http://127.0.0.1:{free_port()}")
        calls = []
        monkeypatch.setattr(
            rec, "run_ffmpeg", lambda device_id, out, duration: calls.append(out) or (True, "")
        )
        rec.record("cam", "motion")
        wait_idle(rec)
    finally:
        rtsp.close()
    assert len(calls) == 1
    out = caplog.text
    assert "go2rtc not available" in out
    assert "(ffmpeg)" in out


@needs_ffmpeg
def test_an_unknown_go2rtc_stream_falls_back_to_ffmpeg(rec, monkeypatch, fragmented, caplog):
    rtsp = FakeRtsp(wake=0.1)
    go2rtc = FakeGo2rtc(fragmented.read_bytes(), streams=("someone_else",))
    try:
        use_go2rtc(rec, monkeypatch, rtsp, go2rtc)
        calls = []
        monkeypatch.setattr(rec, "run_ffmpeg", lambda *a: calls.append(a) or (True, ""))
        rec.record("cam", "motion")
        wait_idle(rec)
    finally:
        go2rtc.close()
        rtsp.close()
    assert len(calls) == 1
    assert len(go2rtc.requests) == 1
    assert "go2rtc answered 404" in caplog.text


def test_a_camera_without_a_go2rtc_stream_goes_straight_to_ffmpeg(rec, monkeypatch):
    """No go2rtc entry: ffmpeg starts at once, overlapping the wake-up."""
    rtsp = FakeRtsp(wake=1.5)
    try:
        use_go2rtc(rec, monkeypatch, rtsp)
        rec.GO2RTC_CONFIG.unlink()
        started = []
        monkeypatch.setattr(
            rec, "run_ffmpeg", lambda *a: started.append(time.monotonic()) or (True, "")
        )
        began = time.monotonic()
        rec.record("cam", "motion")
        wait_idle(rec)
    finally:
        rtsp.close()
    assert started
    assert started[0] - began < 1.0


def test_a_camera_that_will_not_wake_is_tried_with_ffmpeg_and_the_hold_closed(
    rec, monkeypatch, caplog
):
    rtsp = FakeRtsp(wake=0, status=b"RTSP/1.0 401 Unauthorized")
    go2rtc = FakeGo2rtc(b"")
    try:
        use_go2rtc(rec, monkeypatch, rtsp, go2rtc)
        calls = []
        monkeypatch.setattr(rec, "run_ffmpeg", lambda *a: calls.append(a) or (True, ""))
        rec.record("cam", "motion")
        wait_idle(rec)
    finally:
        go2rtc.close()
        rtsp.close()
    assert len(calls) == 1
    assert go2rtc.requests == [], "go2rtc would fail too: it gives ring-mqtt only 5 s"
    assert "camera did not wake (RTSP/1.0 401 Unauthorized)" in caplog.text
    assert not rec._holds


def test_the_hold_is_closed_when_recording_fails(rec, monkeypatch):
    rtsp = FakeRtsp(wake=0.1)
    try:
        use_go2rtc(rec, monkeypatch, rtsp)
        rec.GO2RTC_CONFIG.unlink()
        monkeypatch.setattr(rec, "RETRY_DELAY", 0)
        monkeypatch.setattr(rec, "run_ffmpeg", lambda *a: (False, "stream not ready"))
        rec.record("cam", "motion")
        wait_idle(rec)
        deadline = time.monotonic() + 3
        while ("closed",) not in [(e[0],) for e in rtsp.events] and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        rtsp.close()
    assert "closed" in [e[0] for e in rtsp.events]
    assert not rec._holds


def test_the_hold_keeps_the_stream_alive_with_options(rec, monkeypatch):
    """ring-mqtt drops an RTSP client that is idle for 5 s."""
    rtsp = FakeRtsp(wake=0)
    try:
        use_go2rtc(rec, monkeypatch, rtsp)
        monkeypatch.setattr(rec.RtspHold, "KEEPALIVE_INTERVAL", 0.2)
        hold = rec.RtspHold("cam").start()
        assert hold.wait(3)
        time.sleep(1)
        assert hold.is_open
        hold.close()
    finally:
        rtsp.close()
    assert sum(r.startswith(b"OPTIONS") for r in rtsp.requests) >= 3


@needs_ffmpeg
def test_shutdown_during_a_go2rtc_download_keeps_complete_fragments(rec, monkeypatch, fragmented):
    rtsp = FakeRtsp(wake=0)
    data = fragmented.read_bytes()
    go2rtc = FakeGo2rtc(data, pace=0.05, chunk=16384)  # ~6 s to send it all
    try:
        use_go2rtc(rec, monkeypatch, rtsp, go2rtc)
        rec.record("cam", "motion")
        time.sleep(2)
        began = time.monotonic()
        rec.stop_recordings(grace=5)
        took = time.monotonic() - began
    finally:
        go2rtc.close()
        rtsp.close()

    assert took < 2
    clips = list((rec.VIDEO_PATH / "cam").iterdir())
    assert len(clips) == 1
    assert clips[0].suffix == ".mp4"
    saved = clips[0].read_bytes()
    assert 0 < len(saved) < len(data)
    assert data.startswith(saved)
    atoms = top_level_atoms(clips[0])
    assert atoms[:2] == ["ftyp", "moov"]
    assert atoms[-1] == "mdat"
    probed = probe(clips[0])
    if probed is not None:
        assert probed[1] > 0


def test_a_cut_off_fragment_is_trimmed(rec, tmp_path):
    clip = tmp_path / "x"
    whole = mp4_bytes(100)
    clip.write_bytes(whole + (500).to_bytes(4, "big") + b"moof" + b"z" * 20)
    rec._trim_to_complete_boxes(clip)
    assert clip.read_bytes() == whole


# ── Remux of fragmented clips ─────────────────────────────────────────────────


def probe(path):
    """(duration, video packets, audio packets) by ffprobe, or None without it."""
    if shutil.which("ffprobe") is None:
        return None

    def packets(stream):
        r = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-count_packets",
                "-select_streams",
                stream,
                "-show_entries",
                "stream=nb_read_packets",
                "-of",
                "csv=p=0",
                str(path),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        return int(r.stdout)

    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    return round(float(r.stdout), 1), packets("v"), packets("a")


@needs_ffmpeg
def test_the_remux_gives_a_front_index_and_keeps_every_frame(rec, tmp_path, fragmented):
    out = tmp_path / "20260101_120000_ding.mp4"
    shutil.copy(fragmented, out)
    os.utime(out, (1_700_000_000, 1_700_000_000))
    before = probe(out)

    assert rec.remux(out, 10) is True

    atoms = top_level_atoms(out)
    assert "moof" not in atoms
    assert atoms.index("moov") < atoms.index("mdat")
    assert out.stat().st_mtime == 1_700_000_000, "the recording time must not change"
    assert [p.name for p in tmp_path.iterdir()] == [out.name]
    after = probe(out)
    if before is not None:
        assert after == before
        assert after[0] == 10.0
        assert after[1] == 200


@needs_ffmpeg
def test_a_failed_remux_keeps_the_fragmented_clip(rec, tmp_path, fragmented, caplog):
    out = tmp_path / "clip.mp4"
    shutil.copy(fragmented, out)
    original = out.read_bytes()
    rec.MOOV_RESERVE_BASE, saved = 64, rec.MOOV_RESERVE_BASE
    try:
        assert rec.remux(out, 0) is False  # index cannot fit
    finally:
        rec.MOOV_RESERVE_BASE = saved
    assert out.read_bytes() == original
    assert [p.name for p in tmp_path.iterdir()] == ["clip.mp4"]
    assert "keeping the fragmented clip" in caplog.text


@needs_ffmpeg
def test_a_clip_deleted_during_the_remux_is_not_brought_back(
    rec, monkeypatch, tmp_path, fragmented
):
    out = tmp_path / "clip.mp4"
    shutil.copy(fragmented, out)
    real_popen = subprocess.Popen

    def popen(cmd, **kw):
        proc = real_popen(cmd, **kw)
        proc.wait()
        out.unlink()  # the user deleted it in the browser
        return proc

    monkeypatch.setattr(rec.subprocess, "Popen", popen)
    assert rec.remux(out, 10) is False
    assert list(tmp_path.iterdir()) == []


def test_the_remux_waits_for_recordings_to_finish(rec, monkeypatch, tmp_path):
    done = []
    monkeypatch.setattr(rec, "remux", lambda out, d: done.append(out))
    monkeypatch.setattr(rec._state, "remux_started", False)
    rec._busy.add("cam")
    try:
        rec.schedule_remux(tmp_path / "a.mp4", 5)
        time.sleep(1.5)
        assert done == []
    finally:
        rec._busy.discard("cam")
    deadline = time.monotonic() + 5
    while not done and time.monotonic() < deadline:
        time.sleep(0.05)
    assert done == [tmp_path / "a.mp4"]
    rec._stopping.set()  # ends the worker
    time.sleep(1.2)


def test_the_remux_runs_at_low_priority(rec, monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(
        rec.subprocess,
        "Popen",
        lambda cmd, **kw: seen.setdefault("cmd", cmd) and FakeProc(returncode=1),
    )
    out = tmp_path / "clip.mp4"
    out.write_bytes(mp4_bytes(rec.MIN_CLIP_BYTES))
    rec.remux(out, 5)
    if shutil.which("nice"):
        assert seen["cmd"][:3] == ["nice", "-n", "19"]
    assert out.exists()


def test_bookmarks_protect_against_retention_and_eviction(rec, monkeypatch, tmp_path, nfs_locks):
    monkeypatch.setattr(rec, "VIDEO_PATH", tmp_path)
    monkeypatch.setattr(rec, "load_settings", lambda: {"retention_days": 1})
    path = tmp_path / "cam" / "clip.mp4"
    path.parent.mkdir()
    path.write_bytes(b"x" * rec.MIN_CLIP_BYTES)
    os.utime(path, (1, 1))
    marker = path.with_suffix(".mp4.bookmark")
    marker.touch()
    assert list(rec._all_clips()) == []
    assert rec.sweep_once() == (0, 0)
    assert path.exists()
    marker.unlink()
    assert rec.sweep_once() == (1, 0)
