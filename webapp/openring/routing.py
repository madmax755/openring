"""Route helpers."""

import functools
from fastapi.responses import JSONResponse
from fastapi import APIRouter

def json_route(router: APIRouter, path: str):
    """Register a GET route whose result is already plain JSON data.

    FastAPI otherwise walks the whole structure through jsonable_encoder
    before serialising it — pure Python, and for a few hundred events or a
    few thousand recordings that is a long stall of the event loop on a Pi.
    The function itself is returned untouched, so it can still be called
    directly for its data.
    """

    def register(fn):
        @functools.wraps(fn)
        async def endpoint(*args, **kwargs):
            return JSONResponse(await fn(*args, **kwargs))

        router.get(path)(endpoint)
        return fn

    return register
