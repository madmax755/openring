"""Opt-in live view traces. Never log raw signalling or arbitrary browser text."""

import json
import logging
import re
import time

from fastapi import WebSocket

log = logging.getLogger(__name__)

_STATES = {
    "ice": "new checking connected completed failed disconnected closed",
    "peer": "new connecting connected disconnected failed closed",
    "signal": "stable have-local-offer have-remote-offer closed",
    "play": "idle pending playing NotAllowedError AbortError NotSupportedError error",
    "track": "none muted live ended",
    "stats": "pending unavailable empty video",
    "codec": "H264 VP8 VP9 AV1 H265 other",
    "transport": "udp tcp",
}
_COUNTS = {
    "local",
    "remote",
    "rejected",
    "packets",
    "lost",
    "bytes",
    "frames",
    "decoded",
    "width",
    "height",
    "ready",
    "paused",
    "muted",
    "mediaError",
    "blocked",
    "seconds",
}


class LiveDebug:
    def __init__(self, trace: str | None) -> None:
        self.trace = trace if trace and re.fullmatch("[a-f0-9]{8}", trace) else None
        self.start = time.monotonic()
        self.last = -1.0
        self.remaining = 35

    def event(self, event: str) -> None:
        if self.trace:
            log.info("live-debug %s +%.2fs %s", self.trace, time.monotonic() - self.start, event)

    async def milestone(self, websocket: WebSocket, event: str) -> None:
        """Return only this viewer's server milestones, never the process log."""
        self.event(event)
        if self.trace and websocket.query_params.get("report") == "1":
            await websocket.send_json(
                {
                    "type": "ringoff/debug",
                    "value": event,
                    "elapsedMs": round((time.monotonic() - self.start) * 1000),
                }
            )

    def sample(self, payload: str) -> None:
        now = time.monotonic()
        if not self.trace or not self.remaining or now - self.last < 1 or len(payload) > 1024:
            return
        self.last = now
        self.remaining -= 1
        try:
            data = json.loads(payload)
        except ValueError, RecursionError:
            return
        if not isinstance(data, dict):
            return
        fields = [
            f"{key}={value}"
            for key, value in data.items()
            if (key in _COUNTS and type(value) is int and abs(value) < 10**12)
            or (key in _STATES and value in _STATES[key].split())
        ]
        if fields:
            self.event("browser " + " ".join(fields))
