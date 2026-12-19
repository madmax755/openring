"""Listing, playing and deleting recordings."""

import asyncio
import fcntl
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from fastapi import Body, HTTPException, Request
from fastapi.responses import Response, StreamingResponse

from openring import recordings, routing

router = routing.router()


@routing.json_route(router, "/api/recordings")
async def get_recordings() -> list[dict[str, Any]]:
    # A directory walk with a stat per clip, possibly on a NAS mount: on a
    # worker thread, or every viewer and WebSocket waits for the disk.
    return await asyncio.to_thread(recordings.list_recordings)


@router.get("/recordings/files/{device_id}/{filename}")
async def serve_recording(device_id: str, filename: str, request: Request) -> Response:
    def locate() -> tuple[Path, int]:
        path = recordings.safe_clip_path(device_id, filename)
        return path, path.stat().st_size

    clip_path, file_size = await asyncio.to_thread(locate)
    range_header = request.headers.get("range")

    def make_iter(start: int = 0, end: int | None = None) -> Iterator[bytes]:
        # Each chunk is a round trip to a worker thread and back. At 64 KB a
        # 20 MB clip took over 300 of them; browsers ask for ranges anyway, so
        # the larger buffer is rarely held for long.
        chunk_size = recordings.CLIP_CHUNK_SIZE
        with clip_path.open("rb") as f:
            f.seek(start)
            remaining = (end - start + 1) if end is not None else None
            while True:
                to_read = min(chunk_size, remaining) if remaining is not None else chunk_size
                chunk = f.read(to_read)
                if not chunk:
                    break
                yield chunk
                if remaining is not None:
                    remaining -= len(chunk)
                    if remaining <= 0:
                        break

    if range_header:
        # Support Range requests for video scrubbing
        match = re.match(r"bytes=(\d+)-(\d*)", range_header)
        if match:
            start = int(match.group(1))
            end = int(match.group(2)) if match.group(2) else file_size - 1
            end = min(end, file_size - 1)
            if start >= file_size or start > end:
                # Unsatisfiable: a negative length used to reach f.read() and 500.
                return Response(status_code=416, headers={"Content-Range": f"bytes */{file_size}"})
            return StreamingResponse(
                make_iter(start, end),
                status_code=206,
                media_type="video/mp4",
                headers={
                    "Content-Range": f"bytes {start}-{end}/{file_size}",
                    "Content-Length": str(end - start + 1),
                    "Accept-Ranges": "bytes",
                },
            )

    return StreamingResponse(
        make_iter(),
        media_type="video/mp4",
        headers={
            "Content-Length": str(file_size),
            "Accept-Ranges": "bytes",
            "Content-Disposition": f'inline; filename="{filename}"',
        },
    )


def _update_clip(device_id: str, filename: str, bookmarked: bool | None) -> None:
    # Serialize bookmark changes and deletion with the recorder's cleanup.
    path = recordings.safe_clip_path(device_id, filename)
    marker = path.with_suffix(".mp4.bookmark")
    try:
        # NFS requires a writable descriptor for LOCK_EX. r+b preserves the video.
        with path.open("r+b") as clip:
            fcntl.flock(clip, fcntl.LOCK_EX)
            if not path.is_file():
                raise HTTPException(404, "Clip not found")
            if bookmarked is True:
                marker.touch()
            elif bookmarked is False:
                marker.unlink(missing_ok=True)
            else:
                try:
                    marker.lstat()
                except FileNotFoundError:
                    path.unlink()
                else:
                    raise HTTPException(409, "Remove the bookmark before deleting this recording")
    except FileNotFoundError as exc:
        raise HTTPException(404, "Clip not found") from exc


@router.post("/api/recordings/{device_id}/{filename}/bookmark")
async def bookmark_recording(
    device_id: str, filename: str, bookmarked: bool = Body(embed=True)
) -> dict[str, bool]:
    await asyncio.to_thread(_update_clip, device_id, filename, bookmarked)
    return {"bookmarked": bookmarked}


@router.delete("/api/recordings/{device_id}/{filename}")
async def delete_recording(device_id: str, filename: str) -> dict[str, bool]:
    await asyncio.to_thread(_update_clip, device_id, filename, None)
    return {"success": True}
