"""Connected dashboard WebSockets and broadcasting to them."""

import asyncio
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

ws_clients: set[WebSocket] = set()


# A browser that stopped reading (laptop asleep, phone out of range) must not
# hold up delivery to everyone behind it in the loop.
WS_SEND_TIMEOUT = 10


async def broadcast(message: dict[str, Any]) -> None:
    dead: set[WebSocket] = set()
    # A copy: clients connect and leave during the awaits below, and a set that
    # changes size mid-iteration raises RuntimeError — losing the message for
    # every client not yet reached.
    for ws in list(ws_clients):
        try:
            await asyncio.wait_for(ws.send_json(message), WS_SEND_TIMEOUT)
        # Stalled, gone (OSError from the server, WebSocketDisconnect once
        # Starlette has seen it), or already closed (RuntimeError).
        except (TimeoutError, OSError, RuntimeError, WebSocketDisconnect):
            dead.add(ws)
    # difference_update, not `-=`: an augmented assignment would rebind
    # ws_clients as a function local and raise UnboundLocalError on the loop above.
    ws_clients.difference_update(dead)
