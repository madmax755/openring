"""Scheduling coroutines on the main event loop from other threads."""

import asyncio

_loop: asyncio.AbstractEventLoop | None = None


def _log_task_error(future) -> None:
    try:
        future.result()
    except Exception as e:
        print(f"Background task failed: {e!r}")


def schedule(coro) -> None:
    """Run a coroutine on the main event loop from the MQTT thread.

    Failures are logged instead of vanishing into an unawaited future — an
    exception in here used to silently disable live event delivery entirely.
    """
    if _loop is None:
        coro.close()
        return
    asyncio.run_coroutine_threadsafe(coro, _loop).add_done_callback(_log_task_error)
