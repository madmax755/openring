"""Ring token storage, settings, recordings and the auth middleware."""

import asyncio
import json
import time
from pathlib import Path

import pytest
from fastapi import HTTPException

from openring import config, recordings, ring_auth, ring_mqtt, security, settings_store
from openring import config as config_mod
from openring import settings_store as settings_store_mod
from openring.routes import auth as auth_routes
from openring.routes import recordings as recordings_routes
from openring.routes import settings as settings_routes
from openring.routes import settings as settings_routes_mod

# ── Ring token ────────────────────────────────────────────────────────────────


def test_token_is_written_where_ring_mqtt_reads_it(app):
    """ring-mqtt loads the token from ring-state.json; config.json has no
    ring_token field, so writing it there left ring-mqtt unauthenticated
    while the dashboard reported success."""
    ring_mqtt.save_ring_token("TOKEN123")

    state = json.loads(config.RING_MQTT_STATE.read_text())
    assert state["ring_token"] == "TOKEN123"
    assert set(state) == {"ring_token", "systemId", "devices"}
    assert len(state["systemId"]) == 64, "ring-mqtt expects a sha256 hex systemId"


def test_saving_a_token_creates_the_directory(app):
    assert not config.RING_MQTT_STATE.parent.exists()
    ring_mqtt.save_ring_token("TOKEN123")
    assert config.RING_MQTT_STATE.exists()


def test_existing_state_is_preserved(app):
    config.RING_MQTT_STATE.parent.mkdir(parents=True)
    config.RING_MQTT_STATE.write_text(
        json.dumps({"ring_token": "old", "systemId": "abc", "devices": {"d": 1}})
    )

    ring_mqtt.save_ring_token("new")

    state = json.loads(config.RING_MQTT_STATE.read_text())
    assert state["ring_token"] == "new"
    assert state["systemId"] == "abc"
    assert state["devices"] == {"d": 1}


def test_token_presence(app, ring_config):
    assert ring_mqtt.ring_token_present() is False
    ring_mqtt.save_ring_token("TOKEN123")
    assert ring_mqtt.ring_token_present() is True


def test_older_ring_mqtt_config_token_still_counts(app, ring_config):
    ring_config(ring_token="legacy")
    assert ring_mqtt.ring_token_present() is True


# ── Settings ──────────────────────────────────────────────────────────────────


def save(app, **overrides):
    request = settings_routes.SettingsRequest(**overrides)
    asyncio.run(settings_routes.save_settings_route(request))
    return settings_store.load_settings()


def test_clip_duration_is_clamped(app):
    assert save(app, record_duration=5)["record_duration"] == 10
    assert save(app, record_duration=9000)["record_duration"] == 300


def test_retention_cannot_be_negative(app):
    assert save(app, retention_days=-5)["retention_days"] == 0


def test_battery_threshold_is_clamped(app):
    assert save(app, low_battery_threshold=0)["low_battery_threshold"] == 1
    assert save(app, low_battery_threshold=500)["low_battery_threshold"] == 100


def test_settings_from_the_removed_home_assistant_panel_are_dropped(app):
    """Older settings.json files hold a Home Assistant token; the next save must
    not write it back."""
    config.SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    config.SETTINGS_FILE.write_text(
        json.dumps({"ha_url": "http://ha:8123", "ha_token": "secret", "ha_entity_filter": "ring"})
    )
    assert "ha_token" not in settings_store.load_settings()
    save(app, record_duration=30)
    on_disk = json.loads(config.SETTINGS_FILE.read_text())
    assert not {"ha_url", "ha_token", "ha_entity_filter"} & on_disk.keys()


def test_live_view_starts_automatically_by_default(app):
    assert asyncio.run(settings_routes_mod.get_settings())["live_autostart"] is True


def test_automatic_live_view_can_be_turned_off_and_on(app):
    assert save(app, live_autostart=False)["live_autostart"] is False
    assert asyncio.run(settings_routes_mod.get_settings())["live_autostart"] is False
    assert save(app, live_autostart=True)["live_autostart"] is True


def test_a_client_that_leaves_out_autostart_keeps_it(app):
    """Older UIs (and the setup wizard) post settings without the key."""
    save(app, live_autostart=False)
    assert save(app, record_duration=30)["live_autostart"] is False


def test_autostart_goes_through_the_http_route(app):
    session = client(app)
    assert session.post("/api/settings", json={"live_autostart": False}).status_code == 200
    assert session.get("/api/settings").json()["live_autostart"] is False
    assert session.post("/api/settings", json={"live_autostart": "maybe"}).status_code == 422


def test_the_old_live_source_setting_is_dropped_at_startup(app):
    settings_store_mod.save_settings(
        {
            **settings_store_mod.SETTINGS_DEFAULTS,
            "live_view_source": "ring-mqtt",
            "record_duration": 90,
        }
    )
    settings_store_mod.drop_obsolete_settings()
    stored = json.loads(config_mod.SETTINGS_FILE.read_text())
    assert "live_view_source" not in stored
    assert stored["record_duration"] == 90


# ── Recordings ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("device_id", "filename"),
    [
        ("..", "clip.mp4"),
        ("cam", "../../etc/passwd"),
        ("cam/nested", "clip.mp4"),
        ("cam", "a/b.mp4"),
    ],
)
def test_path_traversal_is_rejected(app, device_id, filename):
    with pytest.raises(HTTPException) as err:
        asyncio.run(recordings_routes.delete_recording(device_id, filename))
    assert err.value.status_code == 400


def test_deleting_a_missing_clip_is_a_404(app):
    with pytest.raises(HTTPException) as err:
        asyncio.run(recordings_routes.delete_recording("cam", "nope.mp4"))
    assert err.value.status_code == 404


def test_recordings_are_listed_with_their_kind(app):
    clips = config.VIDEO_PATH / "cam1"
    clips.mkdir(parents=True)
    (clips / "20260101_120000_motion.mp4").write_bytes(b"x")
    (clips / "20260101_130000_ding.mp4").write_bytes(b"yy")

    listed = {c["filename"]: c for c in asyncio.run(recordings_routes.get_recordings())}

    assert listed["20260101_120000_motion.mp4"]["kind"] == "motion"
    assert listed["20260101_130000_ding.mp4"]["kind"] == "ding"
    assert listed["20260101_130000_ding.mp4"]["size"] == 2


def test_recordings_are_empty_without_a_video_directory(app):
    assert asyncio.run(recordings_routes.get_recordings()) == []


# ── Auth middleware ───────────────────────────────────────────────────────────


def client(app):
    from fastapi.testclient import TestClient

    return TestClient(app)  # no context manager: skips lifespan/MQTT


def test_everything_is_open_without_a_password(app):
    assert client(app).get("/api/status").status_code == 200


def test_api_is_blocked_once_a_password_is_set(app):
    asyncio.run(auth_routes.set_password(auth_routes.SetPasswordRequest(password="hunter22")))
    assert client(app).get("/api/settings").status_code == 401


def test_login_endpoints_stay_reachable_when_locked(app):
    asyncio.run(auth_routes.set_password(auth_routes.SetPasswordRequest(password="hunter22")))
    assert client(app).get("/api/app/status").status_code == 200


def test_a_correct_password_unlocks_the_api(app):
    asyncio.run(auth_routes.set_password(auth_routes.SetPasswordRequest(password="hunter22")))
    session = client(app)

    assert session.post("/api/app/login", json={"password": "hunter22"}).status_code == 200
    assert session.get("/api/settings").status_code == 200


def test_a_wrong_password_is_rejected(app):
    asyncio.run(auth_routes.set_password(auth_routes.SetPasswordRequest(password="hunter22")))
    response = client(app).post("/api/app/login", json={"password": "wrong"})
    assert response.status_code == 401


def test_clearing_the_password_reopens_the_api(app):
    asyncio.run(auth_routes.set_password(auth_routes.SetPasswordRequest(password="hunter22")))
    asyncio.run(
        auth_routes.set_password(
            auth_routes.SetPasswordRequest(password="", current_password="hunter22")
        )
    )
    assert client(app).get("/api/settings").status_code == 200


# ── Password changes ──────────────────────────────────────────────────────────


def test_changing_a_password_requires_the_current_one(app):
    """A session alone is not enough — a borrowed browser would qualify."""
    asyncio.run(auth_routes.set_password(auth_routes.SetPasswordRequest(password="hunter22")))
    with pytest.raises(HTTPException) as err:
        asyncio.run(auth_routes.set_password(auth_routes.SetPasswordRequest(password="new-one-pw")))
    assert err.value.status_code == 403


def test_a_wrong_current_password_is_rejected(app):
    asyncio.run(auth_routes.set_password(auth_routes.SetPasswordRequest(password="hunter22")))
    with pytest.raises(HTTPException) as err:
        asyncio.run(
            auth_routes.set_password(
                auth_routes.SetPasswordRequest(password="new-one-pw", current_password="guess")
            )
        )
    assert err.value.status_code == 403


def test_the_first_password_needs_no_current_one(app):
    asyncio.run(auth_routes.set_password(auth_routes.SetPasswordRequest(password="hunter22")))
    assert settings_store.load_settings()["app_password_hash"]


def test_changing_the_password_invalidates_existing_sessions(app):
    asyncio.run(auth_routes.set_password(auth_routes.SetPasswordRequest(password="hunter22")))
    session = client(app)
    session.post("/api/app/login", json={"password": "hunter22"})
    assert session.get("/api/settings").status_code == 200

    asyncio.run(
        auth_routes.set_password(
            auth_routes.SetPasswordRequest(password="different", current_password="hunter22")
        )
    )

    assert session.get("/api/settings").status_code == 401


# ── Login throttling and session expiry ───────────────────────────────────────


def test_repeated_failures_lock_the_client_out(app):
    """Without this the bcrypt hash can be brute-forced at full speed."""
    asyncio.run(auth_routes.set_password(auth_routes.SetPasswordRequest(password="hunter22")))
    session = client(app)

    for _ in range(security.LOGIN_MAX_TRIES):
        assert session.post("/api/app/login", json={"password": "wrong"}).status_code == 401

    locked = session.post("/api/app/login", json={"password": "wrong"})
    assert locked.status_code == 429

    # Even the correct password is refused while locked out.
    assert session.post("/api/app/login", json={"password": "hunter22"}).status_code == 429


def test_a_successful_login_clears_the_failure_count(app):
    asyncio.run(auth_routes.set_password(auth_routes.SetPasswordRequest(password="hunter22")))
    session = client(app)

    session.post("/api/app/login", json={"password": "wrong"})
    session.post("/api/app/login", json={"password": "hunter22"})

    assert security.login_attempts == {}


def test_old_failures_fall_out_of_the_window(app, monkeypatch):
    asyncio.run(auth_routes.set_password(auth_routes.SetPasswordRequest(password="hunter22")))
    stale = time.time() - security.LOGIN_WINDOW - 1
    security.login_attempts["testclient"] = [stale] * security.LOGIN_MAX_TRIES
    assert security.login_blocked("testclient") is False


def test_an_expired_session_stops_working(app):
    asyncio.run(auth_routes.set_password(auth_routes.SetPasswordRequest(password="hunter22")))
    session = client(app)
    session.post("/api/app/login", json={"password": "hunter22"})
    assert session.get("/api/settings").status_code == 200

    for token in list(security.app_sessions):
        security.app_sessions[token] = time.time() - 1

    assert session.get("/api/settings").status_code == 401
    assert security.app_sessions == {}, "expired sessions should be pruned, not just refused"


# ── Pending 2FA sessions ──────────────────────────────────────────────────────


def test_abandoned_2fa_sessions_are_dropped(app):
    """They hold the Ring email and password in plaintext."""
    ring_auth.pending_auth["old"] = {
        "auth": None,
        "email": "a@b.c",
        "password": "secret",
        "created": time.time() - ring_auth.PENDING_AUTH_TTL - 1,
    }
    ring_auth.pending_auth["fresh"] = {
        "auth": None,
        "email": "a@b.c",
        "password": "secret",
        "created": time.time(),
    }

    ring_auth.prune_pending_auth()

    assert "old" not in ring_auth.pending_auth
    assert "fresh" in ring_auth.pending_auth


# ── Settings cache ────────────────────────────────────────────────────────────


def test_settings_are_cached_between_reads(app):
    settings_store.save_settings({**settings_store.SETTINGS_DEFAULTS, "record_duration": 90})
    assert settings_store.load_settings()["record_duration"] == 90
    assert settings_store.load_settings()["record_duration"] == 90


def test_an_external_edit_is_picked_up(app):
    """settings.json is documented as hand-editable."""
    settings_store.save_settings({**settings_store.SETTINGS_DEFAULTS, "record_duration": 90})
    assert settings_store.load_settings()["record_duration"] == 90

    import time as _time

    _time.sleep(0.01)
    config.SETTINGS_FILE.write_text(json.dumps({"record_duration": 120}))

    assert settings_store.load_settings()["record_duration"] == 120


def test_callers_cannot_mutate_the_cache(app):
    settings_store.save_settings({**settings_store.SETTINGS_DEFAULTS, "record_duration": 90})
    first = settings_store.load_settings()
    first["record_duration"] = 999
    assert settings_store.load_settings()["record_duration"] == 90


# ── Version ───────────────────────────────────────────────────────────────────


def test_the_ring_user_agent_carries_the_app_version(app):
    """It was pinned at "ring-off/1.1" and never moved again."""
    assert f"ring-off/{config.APP_VERSION}" == config.USER_AGENT
    assert "1.1" not in config.USER_AGENT or config.APP_VERSION == "1.1"


def test_the_version_can_be_overridden_by_the_environment(app, monkeypatch):
    monkeypatch.setenv("APP_VERSION", "9.9.9")
    assert config._app_version() == "9.9.9"


def test_the_version_falls_back_to_dev(app, monkeypatch):
    monkeypatch.delenv("APP_VERSION", raising=False)
    assert config._app_version(Path("/nonexistent")) == "dev"


# ── Frontend cache headers ────────────────────────────────────────────────────


def test_index_is_revalidated_and_assets_are_immutable(tmp_path):
    """A cached index.html kept serving the old UI after an update."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from openring.app import FrontendFiles

    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html></html>")
    (tmp_path / "assets" / "index-abc123.js").write_text("console.log(1)")
    site = FastAPI()
    site.mount("/", FrontendFiles(directory=str(tmp_path), html=True))
    client = TestClient(site)

    assert client.get("/").headers["cache-control"] == "no-cache"
    assert "immutable" in client.get("/assets/index-abc123.js").headers["cache-control"]


def test_recording_start_time_is_read_from_the_file_name(app, monkeypatch):
    """`created` is when a clip ended; the timeline needs when it started."""
    monkeypatch.setenv("TZ", "Europe/Berlin")
    import time

    time.tzset()
    try:
        assert recordings.clip_started("20261216_160649_ding.mp4") == "2026-12-16T16:06:49+01:00"
        assert recordings.clip_started("20260716_160649_motion.mp4") == "2026-07-16T16:06:49+02:00"
        assert recordings.clip_started("front-door.mp4") is None
        assert recordings.clip_started("20261399_999999_ding.mp4") is None

        clip_dir = config.VIDEO_PATH / "cam1"
        clip_dir.mkdir(parents=True)
        (clip_dir / "20261216_160649_ding.mp4").write_bytes(b"x")
        [clip] = recordings.list_recordings()
        assert clip["started"] == "2026-12-16T16:06:49+01:00"
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


# ── Password strength and cookie flags ────────────────────────────────────────


def test_a_short_password_is_refused(app):
    """The wizard asks for eight characters; the API holds the same line."""
    response = client(app).post("/api/app/set-password", json={"password": "short"})
    assert response.status_code == 400
    assert settings_store.load_settings()["app_password_hash"] == ""


def test_the_session_cookie_is_secure_behind_an_https_proxy(app):
    asyncio.run(auth_routes.set_password(auth_routes.SetPasswordRequest(password="hunter22")))
    response = client(app).post(
        "/api/app/login", json={"password": "hunter22"}, headers={"X-Forwarded-Proto": "https"}
    )
    assert response.status_code == 200
    assert "secure" in response.headers["set-cookie"].lower()


def test_the_session_cookie_still_works_over_plain_http(app):
    """LAN access over http:// must keep working: a Secure cookie would never
    be sent back and the login would loop."""
    asyncio.run(auth_routes.set_password(auth_routes.SetPasswordRequest(password="hunter22")))
    response = client(app).post("/api/app/login", json={"password": "hunter22"})
    assert response.status_code == 200
    assert "secure" not in response.headers["set-cookie"].lower()


def test_routes_send_what_the_handler_returns(app):
    """Return annotations are for the type checker. As a FastAPI response model
    they would validate every response — a 500 whenever an annotation is
    narrower than the data, and extra work per request on a Pi."""
    from fastapi.routing import APIRoute

    from openring import routing, talk
    from openring.routes import (
        auth,
        cameras,
        events,
        push,
        recordings,
        replies,
        ring,
        settings,
        setup,
    )

    routers = [auth, cameras, events, push, recordings, replies, ring, settings, setup, talk]
    routes = [r for m in routers for r in m.router.routes if isinstance(r, APIRoute)]
    assert len(routes) > 30
    assert all(isinstance(r, routing.PlainRoute) for r in routes)
    assert [r.path for r in routes if r.response_model is not None] == []


def test_bookmarks_protect_clips_until_removed(app, nfs_locks):
    path = config.VIDEO_PATH / "cam" / "clip.mp4"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"clip")
    api = client(app)
    url = "/api/recordings/cam/clip.mp4"
    for saved in (True, False):
        assert api.post(url + "/bookmark", json={"bookmarked": saved}).status_code == 200
        assert api.get("/api/recordings").json()[0]["bookmarked"] is saved
        assert api.delete(url).status_code == (409 if saved else 200)
        assert path.exists() is saved
        if saved:
            assert path.read_bytes() == b"clip"
