"""Tests for the U3-6 SSE transport (pure framing + live sink-driven outbound stream).

Deterministic tests: no randomness, no disk, no live socket. They cover the pure
:func:`format_event` framing, the :class:`SSEStream` sink-driven formatting and its
parity with the WebSocket logical frames, and the live :class:`SSESession` outbound
stream (subscribe-on-enter, mid-frame delivery, unsubscribe-on-exit).
"""

from __future__ import annotations

import asyncio

import pytest

from backend.wire import (
    Event,
    Narration,
    SSESession,
    SSEStream,
    WirePushSink,
    format_event,
    from_json,
)


def _sink() -> WirePushSink:
    """A sink with ``conn-1`` subscribed (push is a no-op for an unsubscribed conn)."""
    sink = WirePushSink()
    sink.subscribe("conn-1")
    return sink


def _push(sink: WirePushSink, conn_id: str) -> None:
    sink.push(conn_id, Narration(text="hi"))
    sink.push(conn_id, Event(seq=3, kind="combat", payload={"damage": 4}))


def test_format_event_narration_exact_frame() -> None:
    assert format_event(Narration(text="x")) == (
        'data: {"room_id":null,"text":"x","type":"narration"}\n\n'
    )


def test_format_event_preserves_event_fields() -> None:
    frame = format_event(Event(seq=7, kind="dice", payload={"die": "d20", "roll": 15}))
    ev = from_json(frame[len("data: ") : -2])
    assert isinstance(ev, Event)
    assert ev.seq == 7
    assert ev.kind == "dice"
    assert ev.payload == {"die": "d20", "roll": 15}


def test_sequence_pushed_events_yields_consecutive_sse_frames() -> None:
    sink = _sink()
    sink.push("conn-1", Narration(text="a"))
    sink.push("conn-1", Event(seq=1, kind="dice", payload={}))
    frames = SSEStream(sink).frames("conn-1")
    assert frames == [
        'data: {"room_id":null,"text":"a","type":"narration"}\n\n',
        'data: {"kind":"dice","payload":{},"room_id":null,"seq":1,"type":"event"}\n\n',
    ]
    assert all(f.endswith("\n\n") for f in frames)


def test_sse_stream_reuses_sink_and_matches_ws_logical_frames() -> None:
    # The SSE path carries the same logical frames the WebSocket path would,
    # only framed as `data: <to_json>\n\n`.
    ws_sink = _sink()
    _push(ws_sink, "conn-1")
    ws_logical = ws_sink.drain("conn-1")

    sse_sink = _sink()
    _push(sse_sink, "conn-1")
    sse_frames = SSEStream(sse_sink).frames("conn-1")

    assert sse_frames == [f"data: {msg}\n\n" for msg in ws_logical]
    assert all(isinstance(from_json(w), (Narration, Event)) for w in ws_logical)


def test_sse_session_yields_formatted_frames() -> None:
    async def run() -> list[str]:
        sink = WirePushSink()
        async with SSESession(sink, "conn-1") as session:
            sink.push("conn-1", Narration(text="a"))
            sink.push("conn-1", Event(seq=1, kind="dice", payload={}))
            collected: list[str] = []
            async for frame in session:
                collected.append(frame)
                if len(collected) == 2:
                    break
            return collected

    assert asyncio.run(run()) == [
        'data: {"room_id":null,"text":"a","type":"narration"}\n\n',
        'data: {"kind":"dice","payload":{},"room_id":null,"seq":1,"type":"event"}\n\n',
    ]


def test_sse_session_delivers_frames_pushed_mid_stream() -> None:
    # Locks the live-stream contract: a frame pushed after the stream starts is
    # delivered in order, not dropped.
    async def run() -> list[str]:
        sink = WirePushSink()
        async with SSESession(sink, "conn-1") as session:
            sink.push("conn-1", Narration(text="first"))
            collected: list[str] = []
            async for frame in session:
                collected.append(frame)
                if len(collected) == 1:
                    sink.push("conn-1", Narration(text="second"))
                if len(collected) == 2:
                    break
            return collected

    assert asyncio.run(run()) == [
        'data: {"room_id":null,"text":"first","type":"narration"}\n\n',
        'data: {"room_id":null,"text":"second","type":"narration"}\n\n',
    ]


def test_sse_session_empty_sink_never_yields() -> None:
    async def run() -> None:
        sink = WirePushSink()
        async with SSESession(sink, "conn-1") as session:
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(session.__anext__(), timeout=0.2)

    asyncio.run(run())


def test_sse_session_subscribes_on_enter_and_unsubscribes_on_exit() -> None:
    sink = WirePushSink()

    async def run() -> bool:
        async with SSESession(sink, "conn-1"):
            sink.push("conn-1", Narration(text="x"))
            return len(sink.all_frames()) > 0

    assert asyncio.run(run()) is True
    # After exit the connection is unsubscribed, so a push is a no-op.
    sink.push("conn-1", Narration(text="y"))
    assert len(sink.all_frames()) == 0
