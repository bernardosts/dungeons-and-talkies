"""SSE transport (U3-6): the one-way-push alternative to the WebSocket transport.

The client still sends inbound messages over a normal HTTP endpoint, but outbound
server events stream as ``text/event-stream``. The outbound fan-out reuses the same
:class:`WirePushSink` from U3-5, so the logical frames are identical to the WebSocket
path -- only the framing differs.

The pure framing (:func:`format_event`) is standard-library only. :class:`SSEStream`
formats pushed frames; :class:`SSESession` exposes the outbound async iterator that a
FastAPI ``StreamingResponse`` wraps. That wrapper is the only FastAPI-touching part.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Self

from .messages import WireMessage, from_json
from .ws_transport import WirePushSink

__all__ = ["SSESession", "SSEStream", "format_event"]


def format_event(msg: WireMessage) -> str:
    """Format one wire message as a single ``text/event-stream`` data frame.

    Returns ``data: <msg.to_json()>\\n\\n``. Pure, deterministic, standard-library only.
    """
    return f"data: {msg.to_json()}\n\n"


class SSEStream:
    """Pushed-frame formatter for SSE: wraps a :class:`WirePushSink` and formats frames.

    Reuses the exact same sink as the WebSocket transport, so pushing via
    :class:`WirePushSink` and formatting yields the same logical frames the WebSocket
    path would carry -- only the ``data: ...\\n\\n`` framing is added.
    """

    def __init__(self, sink: WirePushSink) -> None:
        self._sink = sink

    def frames(self, conn_id: str) -> list[str]:
        """Drain and format every queued frame for ``conn_id`` as SSE data frames.

        Each returned frame is ``data: <to_json>\\n\\n``.
        """
        return [format_event(from_json(frame)) for frame in self._sink.drain(conn_id)]


class SSESession:
    """Outbound SSE stream for one connection -- a live, one-way push.

    Models only the outbound ``text/event-stream``. Frames pushed to the sink after
    the stream starts are delivered in order, so the stream behaves like the
    WebSocket session (continuous until it ends) rather than a one-shot response.
    Inbound messages arrive via a separate HTTP endpoint that shares the sink +
    dispatch core with U3-5.

    Lifecycle mirrors the WebSocket session: enter to subscribe the connection and
    start the outbound pump; exit to stop the pump and unsubscribe.

        async with SSESession(sink, conn_id) as session:
            return StreamingResponse(session)
    """

    def __init__(
        self, sink: WirePushSink, conn_id: str, poll_interval: float = 0.05
    ) -> None:
        self._sink = sink
        self._conn_id = conn_id
        self._poll_interval = poll_interval
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._pump: asyncio.Task[None] | None = None

    async def __aenter__(self) -> Self:
        self._sink.subscribe(self._conn_id)
        self._pump = asyncio.create_task(self._pump_loop())
        return self

    async def __aexit__(self, *_exc: object) -> bool:
        if self._pump is not None:
            self._pump.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._pump
            self._pump = None
        self._sink.unsubscribe(self._conn_id)
        return False

    async def _pump_loop(self) -> None:
        # Bridge the sync WirePushSink FIFO into the async queue the consumer reads.
        # The sink drains atomically, so pump one batch at a time; poll so frames
        # pushed after the stream starts are still delivered.
        while True:
            for frame in self._sink.drain(self._conn_id):
                self._queue.put_nowait(format_event(from_json(frame)))
            await asyncio.sleep(self._poll_interval)

    def __aiter__(self) -> SSESession:
        return self

    async def __anext__(self) -> str:
        return await self._queue.get()
