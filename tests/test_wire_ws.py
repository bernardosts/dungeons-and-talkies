"""Tests for the U3-5 WebSocket transport (pure sync core + adapter).

Deterministic tests: no randomness, no disk, no live socket. They cover the
:class:`WirePushSink` fan-out semantics, the end-to-end parse->route->handler->
push loop via :class:`WebSocketSession` driven against a fake adapter, the
gate-rule error path, and the starlette-touching :class:`WebSocketAdapter`
serialization.
"""

from __future__ import annotations

import asyncio

from starlette.websockets import WebSocketDisconnect

from backend.wire import (
    Chat,
    Connection,
    ConnectionRegistry,
    DispatchAction,
    Error,
    Narration,
    RoomLeave,
    RunTurn,
    WebSocketAdapter,
    WebSocketSession,
    WireMessage,
    WirePushSink,
    from_json,
    to_json,
)


def _dm() -> tuple[ConnectionRegistry, Connection]:
    registry = ConnectionRegistry()
    conn = registry.register("conn-dm")
    return registry, conn


def _auth(registry: ConnectionRegistry, conn: Connection) -> Connection:
    """Bind the conn to room-1 so routed NON-EXEMPT actions pass the leg-1
    auth gate ("authentication required" otherwise). Exempt types
    (room.create, room.join, auth) and pre-route failures need no binding."""
    registry.authenticate(conn.conn_id, "room-1", "p-dm")
    return registry.get(conn.conn_id)


class FakeAdapter:
    """Test double for :class:`WebSocketAdapter`: yields supplied frames."""

    def __init__(self, frames: list[str] | None = None) -> None:
        self._frames = frames or []
        self.sent: list[WireMessage] = []
        self.accepted = False
        self.closed = False

    async def accept(self) -> None:
        self.accepted = True

    async def send_json(self, msg: WireMessage) -> None:
        self.sent.append(msg)

    async def iter_frames(self):
        for frame in self._frames:
            yield frame

    async def close(self) -> None:
        self.closed = True


async def _serve(
    session: WebSocketSession, conn: Connection, sink: WirePushSink
) -> list[str]:
    """Run the session to completion and return the drained outbound frames
    (drained while the connection is still subscribed, before unsubscribe)."""
    async with session:
        await session.run()
        return sink.drain(conn.conn_id)


async def _run(session: WebSocketSession) -> None:
    async with session:
        await session.run()


# ---------------------------------------------------------------------------
# WirePushSink
# ---------------------------------------------------------------------------


def test_push_then_drain_returns_queued_frames_in_order() -> None:
    sink = WirePushSink()
    sink.subscribe("conn-1")
    sink.push("conn-1", Narration(text="a"))
    sink.push("conn-1", Narration(text="b"))

    assert sink.drain("conn-1") == [
        to_json(Narration(text="a")),
        to_json(Narration(text="b")),
    ]
    # drain clears the queue
    assert sink.drain("conn-1") == []


def test_push_to_unsubscribed_conn_is_noop() -> None:
    sink = WirePushSink()
    sink.push("conn-x", Narration(text="a"))
    assert sink.all_frames() == []


def test_unsubscribe_stops_delivery() -> None:
    sink = WirePushSink()
    sink.subscribe("conn-1")
    sink.unsubscribe("conn-1")
    sink.push("conn-1", Narration(text="a"))

    assert sink.all_frames() == []


def test_all_frames_is_connection_ordered() -> None:
    sink = WirePushSink()
    sink.subscribe("conn-a")
    sink.subscribe("conn-b")
    sink.push("conn-a", Narration(text="a1"))
    sink.push("conn-b", Narration(text="b1"))
    sink.push("conn-a", Narration(text="a2"))

    # all_frames() groups by connection (connection insertion order), each
    # connection's frames in push order.
    assert sink.all_frames() == [
        to_json(Narration(text="a1")),
        to_json(Narration(text="a2")),
        to_json(Narration(text="b1")),
    ]


# ---------------------------------------------------------------------------
# End-to-end WebSocketSession loop
# ---------------------------------------------------------------------------


def test_chat_reaches_handler_and_narration_pushed() -> None:
    registry, conn = _dm()
    _auth(registry, conn)  # chat is non-exempt: leg 1 needs player_id
    sink = WirePushSink()
    adapter = FakeAdapter([Chat(text="hello", room_id="room-1").to_json()])

    received: list[WireMessage] = []

    async def handler(
        message: WireMessage, _reg: ConnectionRegistry, _conn: Connection
    ) -> list[WireMessage]:
        received.append(message)
        return [Narration(text="echo: " + message.text)]

    session = WebSocketSession(conn, adapter, registry, sink=sink)
    session.register_handler(DispatchAction.CHAT_APPEND, handler)

    frames = asyncio.run(_serve(session, conn, sink))

    assert isinstance(received[0], Chat)
    assert received[0].text == "hello"
    assert frames == [to_json(Narration(text="echo: hello"))]


def test_open_gate_then_run_turn_emits_error_event() -> None:
    registry, conn = _dm()
    _auth(registry, conn)  # run_turn is non-exempt: leg 1 must pass so the
    # leg-4 gate-rule error (not "authentication required") is what fires
    registry.open_gate("room-1")
    sink = WirePushSink()
    adapter = FakeAdapter([RunTurn(room_id="room-1").to_json()])

    errors: list[str] = []

    def err_handler(message: str) -> list[WireMessage]:
        errors.append(message)
        return [Error(message=message)]

    session = WebSocketSession(
        conn,
        adapter,
        registry,
        sink=sink,
        resolve_is_dm=lambda c: True,  # DM conn: the gate-state check fires
    )
    session.register_error_handler(err_handler)

    frames = asyncio.run(_serve(session, conn, sink))

    assert len(errors) == 1
    assert "run_turn" in errors[0]
    assert len(frames) == 1
    assert isinstance(from_json(frames[0]), Error)


def test_malformed_frame_emits_default_error_event() -> None:
    registry, conn = _dm()
    sink = WirePushSink()
    adapter = FakeAdapter(["{not valid json"])

    session = WebSocketSession(conn, adapter, registry, sink=sink)

    frames = asyncio.run(_serve(session, conn, sink))

    assert len(frames) == 1
    assert isinstance(from_json(frames[0]), Error)


def test_action_without_registered_handler_emits_not_implemented_error() -> None:
    # A4: an unregistered action must NOT vanish silently; the loop emits one
    # Error frame naming the action, and the normal flow for other actions is
    # unaffected (the next frame still reaches its registered handler).
    registry, conn = _dm()
    sink = WirePushSink()
    adapter = FakeAdapter(
        [
            RoomLeave(room_id="room-1").to_json(),
            Chat(text="still works", room_id="room-1").to_json(),
        ]
    )
    _auth(registry, conn)  # room.leave and chat are non-exempt: leg 1

    async def handler(
        message: WireMessage, _reg: ConnectionRegistry, _conn: Connection
    ) -> list[WireMessage]:
        return [Narration(text="echo")]

    session = WebSocketSession(conn, adapter, registry, sink=sink)
    # No handler registered for ROOM_LEAVE; CHAT_APPEND has one.
    session.register_handler(DispatchAction.CHAT_APPEND, handler)

    frames = asyncio.run(_serve(session, conn, sink))

    assert len(frames) == 2
    first = from_json(frames[0])
    assert isinstance(first, Error)
    assert "not implemented" in first.message
    assert "ROOM_LEAVE" in first.message
    # Normal flow unaffected: the second frame was handled normally.
    assert from_json(frames[1]) == Narration(text="echo")


def test_handler_exception_is_reported_as_error_event() -> None:
    registry, conn = _dm()
    _auth(registry, conn)  # chat is non-exempt: leg 1 needs player_id
    sink = WirePushSink()
    adapter = FakeAdapter([Chat(text="boom", room_id="room-1").to_json()])

    async def handler(
        message: WireMessage, _reg: ConnectionRegistry, _conn: Connection
    ) -> list[WireMessage]:
        raise RuntimeError("handler failed")

    session = WebSocketSession(conn, adapter, registry, sink=sink)
    session.register_handler(DispatchAction.CHAT_APPEND, handler)

    frames = asyncio.run(_serve(session, conn, sink))

    assert len(frames) == 1
    assert isinstance(from_json(frames[0]), Error)


def test_handler_returning_non_iterable_emits_error_not_crash() -> None:
    # F-1 regression: a handler that returns a non-iterable (violating the
    # list[WireMessage] contract) must be caught by the guard and reported as
    # an error event, not crash the connection loop.
    registry, conn = _dm()
    _auth(registry, conn)  # chat is non-exempt: leg 1 needs player_id
    sink = WirePushSink()
    adapter = FakeAdapter([Chat(text="hi", room_id="room-1").to_json()])

    async def handler(
        message: WireMessage, _reg: ConnectionRegistry, _conn: Connection
    ) -> list[WireMessage]:
        return None  # type: ignore[return-value]

    session = WebSocketSession(conn, adapter, registry, sink=sink)
    session.register_handler(DispatchAction.CHAT_APPEND, handler)

    frames = asyncio.run(_serve(session, conn, sink))

    assert len(frames) == 1
    assert isinstance(from_json(frames[0]), Error)


def test_empty_error_handler_falls_back_to_default_error() -> None:
    # F-4 regression: an error handler that returns no events must not silently
    # drop the failure; _emit_error falls back to a default error event.
    registry, conn = _dm()
    sink = WirePushSink()
    adapter = FakeAdapter(["{not valid json"])

    def err_handler(message: str) -> list[WireMessage]:
        return []

    session = WebSocketSession(conn, adapter, registry, sink=sink)
    session.register_error_handler(err_handler)

    frames = asyncio.run(_serve(session, conn, sink))

    assert len(frames) == 1
    assert isinstance(from_json(frames[0]), Error)


def test_session_accepts_and_closes_socket() -> None:
    registry, conn = _dm()
    adapter = FakeAdapter()
    session = WebSocketSession(conn, adapter, registry, sink=WirePushSink())

    asyncio.run(_run(session))

    assert adapter.accepted is True
    assert adapter.closed is True


# ---------------------------------------------------------------------------
# WebSocketAdapter (starlette-touching)
# ---------------------------------------------------------------------------


class FakeWs:
    def __init__(self) -> None:
        self.sent: list[object] = []

    def accept(self, *args: object, **kwargs: object) -> None:
        pass

    def send_json(self, data: object) -> None:
        self.sent.append(data)

    def receive_text(self) -> str:
        raise WebSocketDisconnect()

    def close(self, *args: object, **kwargs: object) -> None:
        pass


def test_adapter_send_json_serializes_with_to_json() -> None:
    ws = FakeWs()
    adapter = WebSocketAdapter(ws)

    asyncio.run(adapter.send_json(Narration(text="hi")))

    assert ws.sent == [to_json(Narration(text="hi"))]


def test_adapter_iter_frames_stops_on_disconnect() -> None:
    ws = FakeWs()
    ws.sent = []
    adapter = WebSocketAdapter(ws)

    async def collect() -> list[str]:
        frames: list[str] = []
        async for frame in adapter.iter_frames():
            frames.append(frame)
        return frames

    assert asyncio.run(collect()) == []


def test_public_symbols_are_reexported_from_package() -> None:
    import backend.wire

    assert backend.wire.WirePushSink is WirePushSink
    assert backend.wire.WebSocketAdapter is WebSocketAdapter
    assert backend.wire.WebSocketSession is WebSocketSession
    assert hasattr(WebSocketSession, "register_handler")
