"""Route helpers."""

import functools
from collections.abc import Awaitable, Callable
from typing import Any, ParamSpec, TypeVar

from fastapi import APIRouter, HTTPException, Request
from fastapi.datastructures import DefaultPlaceholder
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute


class PlainRoute(APIRoute):
    """A route whose return annotation is for the type checker only.

    FastAPI would otherwise turn every handler's return type into a response
    model and validate each response against it: extra work per request on a
    Pi, and a 500 whenever an annotation is narrower than what the handler
    really returns. Handlers return plain JSON-able data, sent as it is.
    """

    def __init__(self, path: str, endpoint: Callable[..., Any], **kwargs: Any) -> None:  # noqa: ANN401  APIRoute's own options
        # The router passes a placeholder when the route sets none itself.
        if isinstance(kwargs.get("response_model"), DefaultPlaceholder):
            kwargs["response_model"] = None
        super().__init__(path, endpoint, **kwargs)


def router() -> APIRouter:
    """An APIRouter for one area of the API, using PlainRoute."""
    return APIRouter(route_class=PlainRoute)


_P = ParamSpec("_P")
_R = TypeVar("_R")


def json_route(
    router: APIRouter, path: str
) -> Callable[[Callable[_P, Awaitable[_R]]], Callable[_P, Awaitable[_R]]]:
    """Register a GET route whose result is already plain JSON data.

    FastAPI otherwise walks the whole structure through jsonable_encoder
    before serialising it — pure Python, and for a few hundred events or a
    few thousand recordings that is a long stall of the event loop on a Pi.
    The function itself is returned untouched, so it can still be called
    directly for its data.
    """

    def register(fn: Callable[_P, Awaitable[_R]]) -> Callable[_P, Awaitable[_R]]:
        @functools.wraps(fn)
        async def endpoint(*args: _P.args, **kwargs: _P.kwargs) -> JSONResponse:
            return JSONResponse(await fn(*args, **kwargs))

        router.get(path)(endpoint)
        return fn

    return register


async def read_limited(request: Request, limit: int, message: str) -> bytes:
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise HTTPException(413, message)
        chunks.append(chunk)
    return b"".join(chunks)
