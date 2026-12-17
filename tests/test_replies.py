"""Named doorbell replies stored on the server."""

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from openring import config, replies

# EBML header: enough for sniff_audio to call this WebM.
WEBM = b"\x1a\x45\xdf\xa3" + b"\x00" * 64
WAV = b"RIFF" + b"\x00\x00\x00\x00" + b"WAVE" + b"\x00" * 32


def client(app):
    return TestClient(app)


def test_sniff_recognises_webm_and_wav(app):
    assert replies.sniff_audio(WEBM) == "audio/webm"
    assert replies.sniff_audio(WAV) == "audio/wav"
    assert replies.sniff_audio(b"not audio") is None


def test_create_list_rename_and_delete(app):
    created = replies.create_reply("  Leave the parcel  ", WEBM, "audio/webm;codecs=opus", 2500)
    assert created["name"] == "Leave the parcel"
    assert created["mime"] == "audio/webm"
    assert created["duration_ms"] == 2500
    assert created["size"] == len(WEBM)
    ident = created["id"]
    assert len(ident) == 32

    listed = replies.list_replies()
    assert len(listed) == 1
    assert listed[0]["id"] == ident

    renamed = replies.rename_reply(ident, "Come to the side door")
    assert renamed["name"] == "Come to the side door"
    assert replies.list_replies()[0]["name"] == "Come to the side door"

    path, mime = replies.audio_path(ident)
    assert path.is_file()
    assert mime == "audio/webm"
    assert path.read_bytes() == WEBM

    replies.delete_reply(ident)
    assert replies.list_replies() == []
    assert not path.exists()


def test_http_create_list_and_audio(app):
    c = client(app)
    res = c.post(
        "/api/replies",
        params={"name": "I'll be there", "duration_ms": 1800},
        content=WEBM,
        headers={"Content-Type": "audio/webm"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["name"] == "I'll be there"
    ident = body["id"]

    listed = c.get("/api/replies")
    assert listed.status_code == 200
    assert listed.json()[0]["id"] == ident

    audio = c.get(f"/api/replies/{ident}/audio")
    assert audio.status_code == 200
    assert audio.content == WEBM
    assert audio.headers["content-type"].startswith("audio/webm")

    renamed = c.patch(f"/api/replies/{ident}", json={"name": "Just a minute"})
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Just a minute"

    deleted = c.delete(f"/api/replies/{ident}")
    assert deleted.status_code == 200
    assert c.get("/api/replies").json() == []
    assert c.get(f"/api/replies/{ident}/audio").status_code == 404


def test_empty_name_is_rejected(app):
    with pytest.raises(HTTPException) as err:
        replies.create_reply("   ", WEBM, "audio/webm", 1000)
    assert err.value.status_code == 400


def test_empty_audio_is_rejected(app):
    with pytest.raises(HTTPException) as err:
        replies.create_reply("Hi", b"", "audio/webm", 0)
    assert err.value.status_code == 400


def test_unknown_bytes_are_rejected(app):
    with pytest.raises(HTTPException) as err:
        replies.create_reply("Hi", b"<html>nope</html>", "audio/webm", 0)
    assert err.value.status_code == 400


def test_oversize_audio_is_rejected(app):
    huge = b"\x1a\x45\xdf\xa3" + b"\x00" * (replies.MAX_AUDIO_BYTES)
    with pytest.raises(HTTPException) as err:
        replies.create_reply("Hi", huge, "audio/webm", 0)
    assert err.value.status_code == 413


def test_too_many_replies_are_rejected(app):
    for i in range(replies.MAX_REPLIES):
        replies.create_reply(f"Reply {i}", WEBM, "audio/webm", 100)
    with pytest.raises(HTTPException) as err:
        replies.create_reply("One more", WEBM, "audio/webm", 100)
    assert err.value.status_code == 400
    assert len(replies.list_replies()) == replies.MAX_REPLIES


@pytest.mark.parametrize("ident", ["../secret", "not-hex", "abc", ""])
def test_invalid_ids_are_rejected(app, ident):
    with pytest.raises(HTTPException) as err:
        replies.delete_reply(ident)
    assert err.value.status_code == 400


def test_missing_reply_is_a_404(app):
    ident = "0" * 32
    with pytest.raises(HTTPException) as err:
        replies.delete_reply(ident)
    assert err.value.status_code == 404
    with pytest.raises(HTTPException) as err:
        replies.audio_path(ident)
    assert err.value.status_code == 404


def test_duration_is_clamped(app):
    created = replies.create_reply("Hi", WEBM, "audio/webm", 99_000)
    assert created["duration_ms"] == replies.MAX_DURATION_MS


def test_name_length_is_limited(app):
    with pytest.raises(HTTPException) as err:
        replies.create_reply("x" * (replies.MAX_NAME_LEN + 1), WEBM, "audio/webm", 0)
    assert err.value.status_code == 400


def test_replies_land_in_the_configured_directory(app):
    replies.create_reply("Hi", WAV, "audio/wav", 500)
    assert config.REPLIES_DIR.is_dir()
    assert (config.REPLIES_DIR / "index.json").is_file()
    audios = list(config.REPLIES_DIR.glob("*.wav"))
    assert len(audios) == 1
