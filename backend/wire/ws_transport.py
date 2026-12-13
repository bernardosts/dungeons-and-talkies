"""WebSocket transport for the D&T wire layer (U3-5).

Serves the wire contract over a bidirectional WebSocket. The outbound queue
(:class:`WirePushSink`) and the routing loop (:class:`WebSocketSession`) form a
pure, synchronous core that is unit-tested without a live socket; only
:class:`WebSocketAdapter` touches starlette.

The loop, for each inbound frame: parse (U3-1), route (U3-4), call the handler
registered for the routed :class:`DispatchAction`, and push the handler's
returned server events through the sink. Framing/routing failures are reported
as an ``error`` event via the registered error handler.

Only the transport plumbing lives here. The real handlers (append-to-buffer,
start-run, gate-resolve, ...) are OUT OF SCOPE: the session accepts stub
handlers and only asserts that a parsed message reaches its handler and that a
pushed server event reaches the sink.

ASCII-only. ``from __future__ import annotations``. No engine/game logic.
"""

from __future__ import annotations

import threading
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterator
from typing import Self

from starlette.websockets import WebSocket, WebSocketDisconnect

from backend.wire.dispatch import (
    DispatchAction,
    DispatchError,
    RouteInput,
    route,
)
from backend.wire.messages import (
    Error,
    WireMessage,
    WireValidationError,
    from_json,
)
from backend.wire.session_registry import Connection, ConnectionRegistry

# A handler maps (message, registry, sender connection) -> awaitable server events to push.
Handler = Callable[[WireMessage, ConnectionRegistry, Connection], Awaitable[list[WireMessage]]]
# An error handler maps an error message -> server events to push.
ErrorHandler = Callable[[str], list[WireMessage]]


# Fail-closed DM-gate resolver (T-6): the WS transport is unused in the v1
# SSE deployment, so the spec sanctions a deny-everything default. Never
# raises; DM-only actions are refused with the "only the DM may ..."
# vocabulary unless a real resolver is injected at construction.
def _DENY_ALL(conn: Connection | None) -> bool:
    return False


class WirePushSink:
    """In-memory fan-out hub: the transport's outbound queue.

    Queues serialized frames per connection. ``push`` to a connection that has
    not been :meth:`subscribe`d is a no-op (nothing lands in :meth:`all_frames`).
    """

    def __init__(self) -> None:
        self._queues: dict[str, list[str]] = defaultdict(list)
        self._subscribed: set[str] = set()
        self._lock = threading.Lock()

    def subscribe(self, conn_id: str) -> None:
        """Mark ``conn_id`` as receiving pushed frames."""
        with self._lock:
            self._subscribed.add(conn_id)

    def unsubscribe(self, conn_id: str) -> None:
        """Stop delivery to ``conn_id``; its queued frames are discarded."""
        with self._lock:
            self._subscribed.discard(conn_id)
            self._queues.pop(conn_id, None)

    def push(self, conn_id: str, msg: WireMessage) -> None:
        """Queue a serialized frame for ``conn_id`` (no-op if unsubscribed)."""
        with self._lock:
            if conn_id not in self._subscribed:
                return
            self._queues[conn_id].append(msg.to_json())

    def drain(self, conn_id: str) -> list[str]:
        """Return and clear the queued frames for ``conn_id`` (in order)."""
        with self._lock:
            return self._queues.pop(conn_id, [])

    def all_frames(self) -> list[str]:
        """All queued frames across every connection, connection-ordered."""
        with self._lock:
            return [frame for frames in self._queues.values() for frame in frames]


class WebSocketAdapter:
    """Thin wrapper over a starlette ``WebSocket``.

    The only starlette-touching part of this module. Delegates serialization to
    U3-1 (``msg.to_json()``) and parsing to :func:`from_json` (performed by the
    caller of :meth:`iter_frames`, which yields raw frame strings).
    """

    def __init__(self, ws: WebSocket) -> None:
        self._ws = ws

    async def accept(self) -> None:
        """Accept the WebSocket handshake (starlette's accept is synchronous)."""
        self._ws.accept()

    async def send_json(self, msg: WireMessage) -> None:
        """Serialize ``msg`` and send it as text over the socket."""
        self._ws.send_json(msg.to_json())

    async def iter_frames(self) -> Iterator[str]:
        """Yield inbound frame strings until the peer disconnects."""
        while True:
            try:
                yield self._ws.receive_text()
            except WebSocketDisconnect:
                return

    async def close(self) -> None:
        """Close the WebSocket."""
        self._ws.close()


class WebSocketSession:
    """Per-connection transport loop.

    Composes :class:`WirePushSink`, a :class:`WebSocketAdapter`, a
    :class:`ConnectionRegistry`, and the U3-4 :func:`route` core. Accepts the
    socket, then for each inbound frame parses, routes, and dispatches to the
    handler registered for the resulting :class:`DispatchAction`; the handler's
    returned server events are pushed through the sink. Framing/routing
    failures are reported as an ``error`` event via the error handler.

    The session is an async context manager: ``__aenter__`` accepts the socket
    and subscribes the connection to the sink; ``__aexit__`` unsubscribes and
    closes the socket.
    """

    def __init__(
        self,
        conn: Connection,
        adapter: WebSocketAdapter,
        registry: ConnectionRegistry,
        sink: WirePushSink | None = None,
        resolve_is_dm: Callable[[Connection | None], bool] | None = None,
    ) -> None:
        self._conn = conn
        self._adapter = adapter
        self._registry = registry
        self._sink = sink if sink is not None else WirePushSink()
        self._resolve_is_dm = resolve_is_dm
        self._handlers: dict[DispatchAction, Handler] = {}
        self._error_handler: ErrorHandler | None = None

    def register_handler(self, action: DispatchAction, fn: Handler) -> None:
        """Register ``fn`` as the handler for ``action``."""
        self._handlers[action] = fn

    def register_error_handler(self, fn: ErrorHandler) -> None:
        """Register ``fn`` to produce server events from an error message."""
        self._error_handler = fn

    async def __aenter__(self) -> Self:
        await self._adapter.accept()
        self._sink.subscribe(self._conn.conn_id)
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self._sink.unsubscribe(self._conn.conn_id)
        await self._adapter.close()

    async def run(self) -> None:
        """Process inbound frames until the peer disconnects."""
        async for frame in self._adapter.iter_frames():
            try:
                msg = from_json(frame)
                result = route(
                    RouteInput(
                        msg,
                        self._conn,
                        self._registry,
                        resolve_is_dm=self._resolve_is_dm or _DENY_ALL,
                    )
                )
            except (DispatchError, WireValidationError) as exc:
                self._emit_error(str(exc))
                continue

            handler = self._handlers.get(result.action)
            if handler is None:
                # A4: never silently skip an unregistered action -- a future
                # DispatchAction without a handler must surface as an explicit
                # error on this connection, not vanish. Exactly one error is
                # emitted here (the handler is not called); the sink drops it
                # as a no-op if the connection is already unsubscribed.
                self._emit_error(f"not implemented: {result.action.name}")
                continue
            try:
                events = await handler(msg, self._registry, self._conn)
                for event in events:
                    self._sink.push(self._conn.conn_id, event)
            except Exception as exc:  # noqa: BLE001 - per-connection worker
                self._emit_error(str(exc))
                continue

    def _emit_error(self, message: str) -> None:
        if self._error_handler is not None:
            events = self._error_handler(message)
        else:
            events = [Error(message=message)]
        # A handler that returns no events must not silently drop the failure:
        # fall back to a default error event so it always reaches the client.
        if not events:
            events = [Error(message=message)]
        for event in events:
            self._sink.push(self._conn.conn_id, event)
