"""The FastAPI application: middleware, routers, lifespan and the frontend."""

import asyncio
import logging
import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from openring import (
    alerts,
    background,
    config,
    event_store,
    go2rtc,
    httpclient,
    mqtt_bridge,
    security,
    settings_store,
    storage,
    talk,
    wizard,
)
from openring.routes import auth as auth_routes
from openring.routes import cameras as cameras_routes
from openring.routes import events as events_routes
from openring.routes import faces as faces_routes
from openring.routes import push as push_routes
from openring.routes import recordings as recordings_routes
from openring.routes import replies as replies_routes
from openring.routes import ring as ring_routes
from openring.routes import settings as settings_routes
from openring.routes import setup as setup_routes

# Uvicorn configures only its own loggers; this gives openring's a handler and
# a level. LOG_LEVEL=DEBUG for more detail.
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
# Ring stream registration (including automatic replies) passes the Ring
# credential in the query string. HTTPX's INFO log prints the entire URL.
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger(__name__)

# Already compressed (JPEG, mp4) or a live multipart stream that must not be
# buffered: gzip there only burns CPU. Matched by path rather than content
# type so it holds on Starlette versions whose GZipMiddleware compresses
# every content type.
_UNCOMPRESSED_PREFIXES = ("/recordings/files/", "/api/snapshot/", "/ws/", "/public/")


_UNCOMPRESSED_SUFFIXES = ("/thumbnail",)


class CompressionMiddleware:
    """gzip for JSON and the frontend bundle, which shrink to a fraction —
    the difference between a snappy and a sluggish dashboard over a weak
    uplink — and nothing else."""

    def __init__(self, app: ASGIApp, minimum_size: int = 500, compresslevel: int = 9) -> None:
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=minimum_size, compresslevel=compresslevel)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if (
            scope["type"] == "http"
            and not path.startswith(_UNCOMPRESSED_PREFIXES)
            and not path.endswith(_UNCOMPRESSED_SUFFIXES)
            and not (path.startswith("/api/replies/") and path.endswith("/audio"))
        ):
            await self.gzip(scope, receive, send)
        else:
            await self.app(scope, receive, send)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    background.loop = asyncio.get_running_loop()
    go2rtc.ensure_go2rtc_config()
    go2rtc.sync_go2rtc_credentials()
    wizard.adopt_existing_install()
    settings_store.drop_obsolete_settings()
    event_store.load_events()
    event_store.load_snapshots()
    security.load_sessions()
    # Secret, VAPID keys, subscriptions, orphaned thumbnails.
    await asyncio.to_thread(alerts.init_notifications)
    app.state.mqtt = mqtt_bridge.setup_mqtt()
    yield
    app.state.mqtt.loop_stop()
    # Lingering streams would otherwise stay up until the process dies.
    # Lingering Ring live sessions would otherwise stay up until go2rtc restarts.
    await talk.shutdown()
    # Events and snapshots are written a moment after they arrive; make sure
    # the last ones reach the disk before the container stops.
    await asyncio.to_thread(storage.flush_pending_writes)
    await httpclient.close_http_client()


app = FastAPI(lifespan=lifespan)


# Level 5 is within a few percent of level 9's ratio at a fraction of the CPU.
# Added first so that authentication stays the outermost layer.
app.add_middleware(CompressionMiddleware, minimum_size=1024, compresslevel=5)


app.add_middleware(security.AuthMiddleware)


for router in (
    auth_routes.router,
    setup_routes.router,
    ring_routes.router,
    cameras_routes.router,
    events_routes.router,
    faces_routes.router,
    settings_routes.router,
    push_routes.router,
    recordings_routes.router,
    replies_routes.router,
    # Two-way talk through go2rtc's Ring source.
    talk.router,
):
    app.include_router(router)


class FrontendFiles(StaticFiles):
    """Static files with cache headers that survive an update.

    Without Cache-Control, browsers cached index.html heuristically, so after
    an update they kept loading the previous UI — or a blank page once the old
    hashed bundle it referenced was gone. index.html is now revalidated on
    every load (cheap, thanks to the ETag); the hashed bundles under assets/
    never change and may be cached for good.
    """

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        if path.startswith("assets/"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "no-cache"
        return response


if config.STATIC_DIR.is_dir():
    app.mount("/", FrontendFiles(directory=str(config.STATIC_DIR), html=True), name="static")
else:
    log.info("No static directory at '%s' — serving API only", config.STATIC_DIR)
