"""go2rtc: its config file, its REST API and the streams it knows."""

import asyncio
import contextlib
import logging
import re
import time
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import httpx
import yaml

from openring import config, discovery, event_store, httpclient, ring_mqtt, settings_store

log = logging.getLogger(__name__)

# No `rtsp:` override here on purpose. Setting it to :8555 (as earlier versions
# did) collides with go2rtc's default WebRTC port, so the WebRTC TCP listener
# never binds and browsers are left with only an unreachable container-IP UDP
# candidate — a permanently black player. go2rtc's own defaults are correct.
GO2RTC_DEFAULT_CONFIG = """api:
  listen: ':1984'

webrtc:
  listen: ':8555'

# Cameras are added here automatically as they are discovered via MQTT.
streams:
"""


# Matches a stream entry so the source URL can be rewritten in place, keeping
# the rest of the file (comments, formatting) untouched. Scoped to the hosts we
# generate ourselves, so hand-added streams pointing elsewhere are left alone —
# and so an entry written with the wrong one of the two gets corrected.
def _stream_line_pattern() -> re.Pattern[str]:
    """Built on demand so it always reflects the current host settings."""
    hosts = "|".join(re.escape(h) for h in sorted({config.GO2RTC_RTSP_HOST, config.RTSP_HOST}))
    return re.compile(
        r"^(\s+[^\s#:]+:\s*)"  # 1: "  name: "
        r"(rtsp://(?:[^/@\s]*@)?(?:" + hosts + r")" + re.escape(f":{config.RTSP_PORT}") + r"/"
        r"([^/\s]+)_live)\s*$"  # 2: url, 3: device_id
    )


def ensure_go2rtc_config() -> None:
    """Create go2rtc.yaml if it is missing so go2rtc has something to read."""
    try:
        if not config.GO2RTC_CONFIG.exists():
            config.GO2RTC_CONFIG.parent.mkdir(parents=True, exist_ok=True)
            config.GO2RTC_CONFIG.write_text(GO2RTC_DEFAULT_CONFIG)
            log.info("Created %s", config.GO2RTC_CONFIG)
    except OSError as e:
        log.warning("Could not create %s: %s", config.GO2RTC_CONFIG, e)


# (path, mtime, size, inode) of go2rtc.yaml.
_FileKey = tuple[str, int, int, int]


@dataclass
class _State:
    # The file identity go2rtc.yaml's streams were parsed from, and the result.
    config_cache: tuple[_FileKey, dict[str, str | None]] | None = None
    # What the last credential sync saw. While it still matches there is
    # nothing to repair, and the check costs two stat() calls instead of
    # reading and regex-matching the whole file on every camera-list request.
    credentials_synced: tuple[object, ...] | None = None
    credentials_task: asyncio.Task[None] | None = None
    # (monotonic time of the last attempt, stream name → device_id or None)
    runtime_cache: tuple[float, dict[str, str | None]] | None = None
    runtime_task: asyncio.Task[None] | None = None


state = _State()


def write_config(text: str) -> None:
    config.GO2RTC_CONFIG.write_text(text)
    # Two writes within one timestamp tick could leave the file's identity
    # unchanged; our own writes therefore drop the cache explicitly.
    state.config_cache = None


def go2rtc_all_streams() -> dict[str, str | None]:
    """Every stream name in go2rtc.yaml → its Ring device_id, or None for a
    hand-written stream pointing at other hardware.

    Cached until the file changes: this is consulted for every camera list,
    MJPEG request and video WebSocket, and parsing YAML with the pure-Python
    loader is slow enough on a Pi to be felt on each of them.
    """
    try:
        st = config.GO2RTC_CONFIG.stat()
    except OSError:
        return {}
    key = (str(config.GO2RTC_CONFIG), st.st_mtime_ns, st.st_size, st.st_ino)
    cached = state.config_cache
    if cached is not None and cached[0] == key:
        return cached[1]

    # Half-written or invalid: not cached, so the next call tries again.
    try:
        cfg = yaml.safe_load(config.GO2RTC_CONFIG.read_text()) or {}
    except (OSError, ValueError, yaml.YAMLError):
        return {}
    streams = (cfg.get("streams") or {}) if isinstance(cfg, dict) else None
    if not isinstance(streams, dict):
        return {}
    found: dict[str, str | None] = {}
    for name, url in streams.items():
        m = re.search(r"/([^/]+)_live", url) if isinstance(url, str) else None
        found[str(name)] = m.group(1) if m else None
    state.config_cache = (key, found)
    return found


def go2rtc_streams() -> dict[str, str]:
    """stream name → device_id, for the Ring cameras in go2rtc.yaml."""
    return {name: device_id for name, device_id in go2rtc_all_streams().items() if device_id}


def _stream_slug(name: str, device_id: str, taken: set[str]) -> str:
    """A go2rtc stream name derived from a friendly name.

    Only ASCII letters, digits and underscores survive, so 'Vordertür' becomes
    'vordertur'. The friendly name itself is kept separately in settings, which
    is what the dashboard displays.
    """
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "_", ascii_name.lower()).strip("_")
    if not slug:
        slug = f"camera_{device_id[-6:]}"
    base, suffix = slug, 2
    while slug in taken:
        slug = f"{base}_{suffix}"
        suffix += 1
    taken.add(slug)
    return slug


def delete_stream(name: str) -> bool:
    try:
        with httpx.Client(timeout=5) as client:
            resp = client.delete(f"{config.GO2RTC_URL}/api/streams", params={"src": name})
            return resp.status_code < 300
    except httpx.HTTPError as e:
        log.warning("go2rtc API unreachable while removing '%s': %s", name, e)
    return False


def put_stream(name: str, src: str) -> bool:
    """Register or update a stream in the running go2rtc via its REST API.

    Avoids a container restart, which would drop every active viewer.
    """
    try:
        with httpx.Client(timeout=5) as client:
            for method in ("PUT", "POST"):
                resp = client.request(
                    method,
                    f"{config.GO2RTC_URL}/api/streams",
                    params={"name": name, "src": src},
                )
                if resp.status_code < 300:
                    return True
    except httpx.HTTPError as e:
        log.warning("go2rtc API unreachable for stream '%s': %s", name, e)
    return False


def sync_go2rtc_credentials() -> None:
    """Rewrite stream URLs in go2rtc.yaml that are out of date.

    ring-mqtt only writes its livestream credentials once it has connected;
    older configs contain ${RTSP_USER}/${RTSP_PASS} placeholders that go2rtc no
    longer receives; and an entry may name the wrong host if it was written by a
    backend running outside Docker. All three are repaired here.
    """
    if not config.GO2RTC_CONFIG.exists():
        return
    changed: dict[str, str] = {}
    try:
        # Shares the lock with every other writer of go2rtc.yaml: this now runs
        # on a worker thread while the MQTT thread may be adding a camera.
        with discovery.discovery_lock:
            lines = config.GO2RTC_CONFIG.read_text().splitlines(keepends=True)
            pattern = _stream_line_pattern()
            for i, line in enumerate(lines):
                m = pattern.match(line.rstrip("\n"))
                if not m:
                    continue
                prefix, current, device_id = m.groups()
                wanted = ring_mqtt.rtsp_url(device_id, config.GO2RTC_RTSP_HOST)
                if current != wanted:
                    lines[i] = f"{prefix}{wanted}\n"
                    changed[prefix.strip().rstrip(":")] = wanted
            if changed:
                write_config("".join(lines))
                log.info("Updated RTSP credentials for %s stream(s)", len(changed))
            state.credentials_synced = _credentials_signature()
        # Outside the lock: each call may wait out a timeout if go2rtc is down.
        for name, url in changed.items():
            put_stream(name, url)
    except (OSError, ValueError) as e:
        log.warning("Credential sync error: %s", e)


def _credentials_signature() -> tuple[object, ...]:
    def stamp(path: Path) -> tuple[int, int] | None:
        try:
            st = path.stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    return (
        str(config.GO2RTC_CONFIG),
        stamp(config.GO2RTC_CONFIG),
        str(config.RING_MQTT_CONFIG),
        stamp(config.RING_MQTT_CONFIG),
        config.GO2RTC_RTSP_HOST,
        config.RTSP_HOST,
        config.RTSP_PORT,
        config.RTSP_USER,
        config.RTSP_PASS,
    )


def refresh_go2rtc_credentials() -> None:
    """Start a credential sync in the background if anything changed.

    Called from request handlers, so it must not wait: the sync rewrites a
    file and talks to go2rtc with multi-second timeouts.
    """
    if _credentials_signature() == state.credentials_synced:
        return
    if state.credentials_task is not None and not state.credentials_task.done():
        return
    # The reference is kept so the task cannot be garbage-collected mid-run.
    state.credentials_task = asyncio.create_task(asyncio.to_thread(sync_go2rtc_credentials))


class CameraChoice(Protocol):
    """One camera from the setup wizard or the settings sheet."""

    device_id: str
    name: str
    enabled: bool


def apply_camera_selection(selections: Sequence[CameraChoice]) -> dict[str, int]:
    """Write the user's camera choices to go2rtc.yaml and the running go2rtc.

    Only entries for the given devices are touched — comments and hand-written
    streams pointing at other hardware are preserved.
    """
    # The lock keeps auto-discovery on the MQTT thread from inserting a line
    # between this read and write. go2rtc is told afterwards, outside it.
    with discovery.discovery_lock:
        registered, removed, disabled_count = _rewrite_camera_selection(selections)
    for name in removed:
        delete_stream(name)
    for slug, src in registered:
        put_stream(slug, src)
    # The remembered go2rtc listing still names the streams just removed.
    state.runtime_cache = None
    return {"enabled": len(registered), "disabled": disabled_count}


@dataclass
class _StreamEdit:
    """go2rtc.yaml's lines, and the changes a camera selection makes to them."""

    lines: list[str]
    pattern: re.Pattern[str]
    existing: dict[str, int]  # device_id → index of its line
    drop: set[int] = field(default_factory=set)
    appended: list[str] = field(default_factory=list)
    registered: list[tuple[str, str]] = field(default_factory=list)  # (name, src)
    removed: list[str] = field(default_factory=list)  # names go2rtc must forget

    @classmethod
    def read(cls) -> "_StreamEdit":
        lines = config.GO2RTC_CONFIG.read_text().splitlines(keepends=True)
        pattern = _stream_line_pattern()
        existing: dict[str, int] = {}
        for i, line in enumerate(lines):
            m = pattern.match(line.rstrip("\n"))
            if m:
                existing[m.group(3)] = i
        return cls(lines, pattern, existing)

    def _name_at(self, index: int) -> str | None:
        match = self.pattern.match(self.lines[index].rstrip("\n"))
        return match.group(1).strip().rstrip(":") if match else None

    def disable(self, device_id: str) -> None:
        index = self.existing.get(device_id)
        if index is None:
            return
        self.drop.add(index)
        name = self._name_at(index)
        if name is not None:
            self.removed.append(name)

    def enable(self, device_id: str, slug: str) -> None:
        src = ring_mqtt.rtsp_url(device_id, config.GO2RTC_RTSP_HOST)
        entry = f"  {slug}: {src}\n"
        self.registered.append((slug, src))
        index = self.existing.get(device_id)
        if index is None:
            self.appended.append(entry)
            return
        old_name = self._name_at(index)
        if old_name is not None and old_name != slug:
            self.removed.append(old_name)
        self.lines[index] = entry

    def text(self) -> str:
        # Rebuilt in one pass so removals cannot shift the indices of replacements.
        out = [line for i, line in enumerate(self.lines) if i not in self.drop]
        if self.appended:
            anchor = next((i for i, line in enumerate(out) if line.strip() == "streams:"), None)
            if anchor is None:
                out.append("streams:\n")
                anchor = len(out) - 1
            out[anchor + 1 : anchor + 1] = self.appended
        return "".join(out)


def _rewrite_camera_selection(
    selections: Sequence[CameraChoice],
) -> tuple[list[tuple[str, str]], list[str], int]:
    ensure_go2rtc_config()
    settings = settings_store.load_settings()
    names: dict[str, str] = dict(settings.get("camera_names") or {})
    disabled: set[str] = set(settings.get("disabled_cameras") or [])

    edit = _StreamEdit.read()
    chosen_ids = {s.device_id for s in selections}
    taken = {n for n, d in go2rtc_streams().items() if d not in chosen_ids}

    for sel in selections:
        if not sel.enabled:
            disabled.add(sel.device_id)
            names.pop(sel.device_id, None)
            event_store.forget_device(sel.device_id)
            edit.disable(sel.device_id)
            continue

        disabled.discard(sel.device_id)
        friendly = sel.name.strip() or f"Camera {sel.device_id[-6:].upper()}"
        names[sel.device_id] = friendly
        edit.enable(sel.device_id, _stream_slug(friendly, sel.device_id, taken))

    write_config(edit.text())

    settings["camera_names"] = names
    settings["disabled_cameras"] = sorted(disabled)
    settings_store.save_settings(settings)

    discovery.discovered_devices.update(s.device_id for s in selections if s.enabled)
    return edit.registered, edit.removed, len(disabled)


# How long the camera list may wait for go2rtc, and how long its answer is
# reused. go2rtc only contributes streams that are not in go2rtc.yaml.
GO2RTC_LIST_TIMEOUT = 1.5


GO2RTC_LIST_TTL = 15


def _runtime_device_ids(listing: dict[str, Any]) -> dict[str, str | None]:
    """go2rtc's /api/streams answer → stream name → device_id or None."""
    found: dict[str, str | None] = {}
    for name, info in listing.items():
        device_id = None
        # go2rtc reports `"producers": null` for an idle stream.
        for p in (info.get("producers") or []) if isinstance(info, dict) else []:
            url = p.get("url", "") if isinstance(p, dict) else None
            m = re.search(r"/([^/]+)_live", url) if isinstance(url, str) else None
            if m:
                device_id = m.group(1)
                break
        found[name] = device_id
    return found


async def query_streams() -> None:
    """Ask the running go2rtc which streams it has; keep the last answer if
    it does not reply.

    Waits as long as the HTTP client lets it; callers bound that with
    asyncio.timeout().
    """
    try:
        resp = await httpclient.http_client().get(f"{config.GO2RTC_URL}/api/streams")
        listing = resp.json()
    except (httpx.HTTPError, OSError, ValueError):  # unreachable, or not JSON
        return
    if isinstance(listing, dict):
        state.runtime_cache = (time.monotonic(), _runtime_device_ids(listing))


async def _query_streams_briefly() -> None:
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(GO2RTC_LIST_TIMEOUT):
            await query_streams()


async def go2rtc_runtime_streams(wait: bool) -> dict[str, str | None]:
    """Streams known to the running go2rtc, as of its last answer.

    Never holds a request up when `wait` is False: the answer is refreshed in
    the background and shows up in the next listing. With `wait`, the very
    first call gives go2rtc a brief chance to reply.
    """
    cached = state.runtime_cache
    now = time.monotonic()
    if cached is None or now - cached[0] > GO2RTC_LIST_TTL:
        # Recorded before asking, so requests arriving meanwhile neither
        # queue up behind an unanswered call nor start one of their own.
        state.runtime_cache = (now, cached[1] if cached else {})
        if cached is None and wait:
            await _query_streams_briefly()
        elif state.runtime_task is None or state.runtime_task.done():
            state.runtime_task = asyncio.create_task(_query_streams_briefly())
    current = state.runtime_cache
    return current[1] if current else {}
