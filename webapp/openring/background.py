"""Scheduling coroutines on the main event loop from other threads."""

import asyncio
import concurrent.futures
import logging
from collections.abc import Coroutine
from typing import Any

log = logging.getLogger(__name__)

loop: asyncio.AbstractEventLoop | None = None


def _log_task_error(future: concurrent.futures.Future[object]) -> None:
    try:
        future.result()
    # Re-raises whatever the coroutine raised, which can be anything; this is
    # the only place it is ever seen.
    except Exception:
        log.exception("Background task failed")


def schedule(coro: Coroutine[Any, Any, object]) -> None:
    """Run a coroutine on the main event loop from the MQTT thread.

    Failures are logged instead of vanishing into an unawaited future — an
    exception in here used to silently disable live event delivery entirely.
    """
    if loop is None:
        coro.close()
        return
    asyncio.run_coroutine_threadsafe(coro, loop).add_done_callback(_log_task_error)
