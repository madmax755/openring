"""go2rtc: its config file, its REST API and the streams it knows."""

import asyncio
import httpx
import re
import time
import unicodedata
import yaml
from pathlib import Path
from openring import config, discovery, event_store, httpclient, ring_mqtt, settings_store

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
def _stream_line_pattern() -> re.Pattern:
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
            print(f"Created {config.GO2RTC_CONFIG}")
    except Exception as e:
        print(f"Could not create {config.GO2RTC_CONFIG}: {e}")


# (path, mtime, size, inode) the cache below was parsed from, and its result.
_go2rtc_cache: tuple[tuple, dict[str, str | None]] | None = None


def _write_go2rtc_config(text: str) -> None:
    global _go2rtc_cache
    config.GO2RTC_CONFIG.write_text(text)
    # Two writes within one timestamp tick could leave the file's identity
    # unchanged; our own writes therefore drop the cache explicitly.
    _go2rtc_cache = None


def go2rtc_all_streams() -> dict[str, str | None]:
    """Every stream name in go2rtc.yaml → its Ring device_id, or None for a
    hand-written stream pointing at other hardware.

    Cached until the file changes: this is consulted for every camera list,
    MJPEG request and video WebSocket, and parsing YAML with the pure-Python
    loader is slow enough on a Pi to be felt on each of them.
    """
    global _go2rtc_cache
    try:
        st = config.GO2RTC_CONFIG.stat()
    except OSError:
        return {}
    key = (str(config.GO2RTC_CONFIG), st.st_mtime_ns, st.st_size, st.st_ino)
    cached = _go2rtc_cache
    if cached is not None and cached[0] == key:
        return cached[1]

    found: dict[str, str | None] = {}
    try:
        cfg = yaml.safe_load(config.GO2RTC_CONFIG.read_text()) or {}
        for name, url in (cfg.get("streams") or {}).items():
            m = re.search(r"/([^/]+)_live", url) if isinstance(url, str) else None
            found[str(name)] = m.group(1) if m else None
    except Exception:
        # Half-written or invalid: not cached, so the next call tries again.
        return {}
    _go2rtc_cache = (key, found)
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


def _go2rtc_delete_stream(name: str) -> bool:
    try:
        with httpx.Client(timeout=5) as client:
            resp = client.delete(f"{config.GO2RTC_URL}/api/streams", params={"src": name})
            return resp.status_code < 300
    except Exception as e:
        print(f"go2rtc API unreachable while removing '{name}': {e}")
    return False


def _go2rtc_put_stream(name: str, src: str) -> bool:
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
    except Exception as e:
        print(f"go2rtc API unreachable for stream '{name}': {e}")
    return False


def sync_go2rtc_credentials() -> None:
    """Rewrite stream URLs in go2rtc.yaml that are out of date.

    ring-mqtt only writes its livestream credentials once it has connected;
    older configs contain ${RTSP_USER}/${RTSP_PASS} placeholders that go2rtc no
    longer receives; and an entry may name the wrong host if it was written by a
    backend running outside Docker. All three are repaired here.
    """
    global _credentials_synced
    if not config.GO2RTC_CONFIG.exists():
        return
    changed: dict[str, str] = {}
    try:
        # Shares the lock with every other writer of go2rtc.yaml: this now runs
        # on a worker thread while the MQTT thread may be adding a camera.
        with discovery._discovery_lock:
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
                _write_go2rtc_config("".join(lines))
                print(f"Updated RTSP credentials for {len(changed)} stream(s)")
            _credentials_synced = _credentials_signature()
        # Outside the lock: each call may wait out a timeout if go2rtc is down.
        for name, url in changed.items():
            _go2rtc_put_stream(name, url)
    except Exception as e:
        print(f"Credential sync error: {e}")


# What the last sync saw. While it still matches there is nothing to repair,
# and the check costs two stat() calls instead of reading and regex-matching
# the whole file on every camera-list request.
_credentials_synced: tuple | None = None


_credentials_task: asyncio.Task | None = None


def _credentials_signature() -> tuple:
    def stamp(path: Path):
        try:
            st = path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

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
    global _credentials_task
    if _credentials_signature() == _credentials_synced:
        return
    if _credentials_task is not None and not _credentials_task.done():
        return
    # The reference is kept so the task cannot be garbage-collected mid-run.
    _credentials_task = asyncio.create_task(asyncio.to_thread(sync_go2rtc_credentials))


def apply_camera_selection(selections: list) -> dict:
    """Write the user's camera choices to go2rtc.yaml and the running go2rtc.

    Only entries for the given devices are touched — comments and hand-written
    streams pointing at other hardware are preserved.
    """
    # The lock keeps auto-discovery on the MQTT thread from inserting a line
    # between this read and write. go2rtc is told afterwards, outside it.
    global _go2rtc_runtime
    with discovery._discovery_lock:
        registered, removed, disabled_count = _rewrite_camera_selection(selections)
    for name in removed:
        _go2rtc_delete_stream(name)
    for slug, src in registered:
        _go2rtc_put_stream(slug, src)
    # The remembered go2rtc listing still names the streams just removed.
    _go2rtc_runtime = None
    return {"enabled": len(registered), "disabled": disabled_count}


def _rewrite_camera_selection(selections: list) -> tuple[list, list, int]:
    ensure_go2rtc_config()
    settings = settings_store.load_settings()
    names: dict[str, str] = dict(settings.get("camera_names") or {})
    disabled: set[str] = set(settings.get("disabled_cameras") or [])

    lines = config.GO2RTC_CONFIG.read_text().splitlines(keepends=True)
    pattern = _stream_line_pattern()
    existing: dict[str, int] = {}
    for i, line in enumerate(lines):
        m = pattern.match(line.rstrip("\n"))
        if m:
            existing[m.group(3)] = i

    chosen_ids = {s.device_id for s in selections}
    taken = {n for n, d in go2rtc_streams().items() if d not in chosen_ids}

    drop: set[int] = set()
    appended: list[str] = []
    registered: list[tuple[str, str]] = []
    removed: list[str] = []

    for sel in selections:
        index = existing.get(sel.device_id)

        if not sel.enabled:
            disabled.add(sel.device_id)
            names.pop(sel.device_id, None)
            event_store.forget_device(sel.device_id)
            if index is not None:
                drop.add(index)
                match = pattern.match(lines[index].rstrip("\n"))
                if match:
                    removed.append(match.group(1).strip().rstrip(":"))
            continue

        disabled.discard(sel.device_id)
        friendly = sel.name.strip() or f"Camera {sel.device_id[-6:].upper()}"
        names[sel.device_id] = friendly

        slug = _stream_slug(friendly, sel.device_id, taken)
        src = ring_mqtt.rtsp_url(sel.device_id, config.GO2RTC_RTSP_HOST)
        entry = f"  {slug}: {src}\n"
        registered.append((slug, src))

        if index is not None:
            previous = pattern.match(lines[index].rstrip("\n"))
            if previous:
                old_name = previous.group(1).strip().rstrip(":")
                if old_name != slug:
                    removed.append(old_name)
            lines[index] = entry
        else:
            appended.append(entry)

    # Rebuild in one pass so removals cannot shift the indices of replacements.
    out = [line for i, line in enumerate(lines) if i not in drop]
    if appended:
        anchor = next((i for i, l in enumerate(out) if l.strip() == "streams:"), None)
        if anchor is None:
            out.append("streams:\n")
            anchor = len(out) - 1
        out[anchor + 1 : anchor + 1] = appended

    _write_go2rtc_config("".join(out))

    settings["camera_names"] = names
    settings["disabled_cameras"] = sorted(disabled)
    settings_store.save_settings(settings)

    discovery._discovered_devices.update(s.device_id for s in selections if s.enabled)
    return registered, removed, len(disabled)


# How long the camera list may wait for go2rtc, and how long its answer is
# reused. go2rtc only contributes streams that are not in go2rtc.yaml.
GO2RTC_LIST_TIMEOUT = 1.5


GO2RTC_LIST_TTL = 15


# (monotonic time of the last attempt, stream name → device_id or None)
_go2rtc_runtime: tuple[float, dict[str, str | None]] | None = None


_go2rtc_runtime_task: asyncio.Task | None = None


async def _query_go2rtc_streams(timeout: float | None = None) -> None:
    """Ask the running go2rtc which streams it has; keep the last answer if
    it does not reply."""
    global _go2rtc_runtime
    try:
        resp = await asyncio.wait_for(
            httpclient.http_client().get(f"{config.GO2RTC_URL}/api/streams"), timeout or GO2RTC_LIST_TIMEOUT
        )
        found: dict[str, str | None] = {}
        for name, info in resp.json().items():
            device_id = None
            # go2rtc reports `"producers": null` for an idle stream.
            for p in (info.get("producers") or []) if isinstance(info, dict) else []:
                m = re.search(r"/([^/]+)_live", p.get("url", "")) if isinstance(p, dict) else None
                if m:
                    device_id = m.group(1)
                    break
            found[name] = device_id
        _go2rtc_runtime = (time.monotonic(), found)
    except Exception:
        pass


async def go2rtc_runtime_streams(wait: bool) -> dict[str, str | None]:
    """Streams known to the running go2rtc, as of its last answer.

    Never holds a request up when `wait` is False: the answer is refreshed in
    the background and shows up in the next listing. With `wait`, the very
    first call gives go2rtc a brief chance to reply.
    """
    global _go2rtc_runtime, _go2rtc_runtime_task
    cached = _go2rtc_runtime
    now = time.monotonic()
    if cached is None or now - cached[0] > GO2RTC_LIST_TTL:
        # Recorded before asking, so requests arriving meanwhile neither
        # queue up behind an unanswered call nor start one of their own.
        _go2rtc_runtime = (now, cached[1] if cached else {})
        if cached is None and wait:
            await _query_go2rtc_streams()
        elif _go2rtc_runtime_task is None or _go2rtc_runtime_task.done():
            _go2rtc_runtime_task = asyncio.create_task(_query_go2rtc_streams())
    current = _go2rtc_runtime
    return current[1] if current else {}
