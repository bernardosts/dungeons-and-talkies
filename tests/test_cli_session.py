"""Tests for U2 (frontend/cli/session.py): the CLI session lifecycle driver (CliSession / TurnResult).

DELIBERATE DIVERGENCE from tests/test_cli_client.py: that module tests the WireClient transport
against a real-socket app; this module tests the CLI session lifecycle driver against the same
hermetic real-socket app plus a failing-engine app for the error path.

The helper blocks (FakeEngine, FakeAdapter, _hermetic_store, _build_hermetic_app,
_build_failing_app, _start_server, wire_server) are COPYED from tests/test_cli_client.py here so
test modules stay independent (no import from test_cli_client). Exactly four lifecycle tests plus
one error-path test, per the U2 brief.

ASCII only. Modern type syntax. No emoji/arrows/box-drawing anywhere.
"""

from __future__ import annotations

import os
import socket
import tempfile
import threading
from collections.abc import Iterator

import pytest
import uvicorn

from backend.event_store import JsonlEventStore
from frontend.cli.client import WireClient
from frontend.cli.session import CliSession, SessionError, TurnResult


class FakeEngine:
    """Stand-in engine: a plain object, injected into the app for the hermetic server build."""

    async def call_tool(self, name: str, arguments: dict | None = None) -> dict:
        if name == "world.create":
            return {"world_id": "world-u1"}
        if name == "session.create":
            # The app's session.start requires a usable session_id produced by session.create.
            return {"session_id": "session-001"}
        return {}


class FailingEngine:
    """Stand-in engine that fails world.create, so room.create emits an error frame to the client."""

    async def call_tool(self, name: str, arguments: dict | None = None) -> dict:
        raise RuntimeError("engine down")


class FakeAdapter:
    """Stand-in adapter: the default adapter needs a model env and fails without one, so tests inject it."""


def _hermetic_store() -> JsonlEventStore:
    """Event store rooted in a fresh temp dir (hermetic, so no test writes to the repo data dir)."""
    return JsonlEventStore(root=os.path.join(tempfile.mkdtemp(prefix="dnt-cli-session-"), "rooms"))


def _build_hermetic_app() -> object:
    """Build the app with injected components (no model env, no real checkpoint db needed)."""
    from langgraph.checkpoint.memory import InMemorySaver

    from backend.host_server import create_app

    return create_app(
        engine=FakeEngine(),
        saver=InMemorySaver(),
        adapter=FakeAdapter(),
        event_store=_hermetic_store(),
    )


def _build_failing_app() -> object:
    """Build a second hermetic app whose engine fails world.create (error frame path)."""
    from langgraph.checkpoint.memory import InMemorySaver

    from backend.host_server import create_app

    return create_app(
        engine=FailingEngine(),
        saver=InMemorySaver(),
        adapter=FakeAdapter(),
        event_store=_hermetic_store(),
    )


def _start_server(app: object) -> tuple[str, uvicorn.Server, threading.Thread]:
    """Bind our own ephemeral socket, hand it to uvicorn via run(sockets=[sock]), and return
    (base_url, server, thread). The port is known from getsockname() immediately -- no polling
    of uvicorn.Server.servers (which is only assigned inside serve(), after the bind)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = sock.getsockname()[1]
    config = uvicorn.Config(
        app=app, host="127.0.0.1", port=0, log_level="warning", timeout_graceful_shutdown=2
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    return f"http://127.0.0.1:{port}", server, thread


@pytest.fixture()
def wire_server() -> Iterator[tuple[str, uvicorn.Server, threading.Thread]]:
    """Function-scoped fixture: boot the hermetic app over a real socket, yield (base_url, server, thread),
    shut down (server.should_exit = True; thread.join(timeout=5)) in teardown."""
    app = _build_hermetic_app()
    base_url, server, thread = _start_server(app)
    try:
        yield base_url, server, thread
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def _make_session(base_url: str) -> tuple[CliSession, WireClient]:
    """Build a CliSession over a WireClient for a given base_url. The client's SSE stream is opened
    with start() (required before any send), as the WireClient contract pins. close() is owned by
    the caller's finally block."""
    client = WireClient(base_url, "conn-session")
    client.start()
    return CliSession(client), client


def test_create_room_learns_room_id_and_invite_code(
    wire_server: tuple[str, uvicorn.Server, threading.Thread]
) -> None:
    """(1) create_room returns a non-empty room_id; session.invite_code is a non-empty str;
    session.last_seq >= 1; session.session_id is still None (the session was not started)."""
    base_url, _, _ = wire_server
    session, _ = _make_session(base_url)
    try:
        room_id = session.create_room("DM")
        assert isinstance(room_id, str) and room_id
        assert isinstance(session.invite_code, str) and session.invite_code
        assert session.last_seq >= 1
        # The room_created event was the signal: the session was created but not started.
        assert session.session_id is None
    finally:
        session.close()


def test_start_session_returns_session_id(
    wire_server: tuple[str, uvicorn.Server, threading.Thread]
) -> None:
    """(2) start_session returns a non-empty session_id; session.session_id is set; room_id unchanged."""
    base_url, _, _ = wire_server
    session, _ = _make_session(base_url)
    try:
        room_id = session.create_room("DM")
        session_id = session.start_session("U2")
        assert isinstance(session_id, str) and session_id
        assert session.session_id == session_id
        assert session.room_id == room_id
    finally:
        session.close()


def test_chat_then_run_turn_completes(
    wire_server: tuple[str, uvicorn.Server, threading.Thread]
) -> None:
    """(3) chat("hello"), then run_turn() -> TurnResult: state is a str (complete or failed, the
    hermetic FakeEngine has no real LLM), turn_seq is an int; if state == "failed", error is a
    non-empty str (the companion error frame was paired); narrations is a list (may be empty).
    chat must not block: no frame is consumed after chat."""
    base_url, _, _ = wire_server
    session, _ = _make_session(base_url)
    try:
        session.create_room("DM")
        session.start_session("U2")
        session.chat("hello")
        result = session.run_turn()
        assert isinstance(result, TurnResult)
        assert isinstance(result.state, str)
        assert isinstance(result.turn_seq, int)
        if result.state == "failed":
            assert isinstance(result.error, str) and result.error
        assert isinstance(result.narrations, list)
    finally:
        session.close()


def test_error_frame_raises_session_error() -> None:
    """(4) A hermetic app whose engine fails (FailingEngine) makes room.create emit an error
    frame instead of room_created, so create_room raises SessionError with a non-empty message.
    Uses a separate failing app over a separate ephemeral socket."""
    app = _build_failing_app()
    base_url, server, thread = _start_server(app)
    client = WireClient(base_url, "conn-fail")
    client.start()
    session = CliSession(client)
    try:
        with pytest.raises(SessionError) as excinfo:
            session.create_room("DM")
        # The brief requires a non-empty message (the server's error frame message), not merely
        # "some exception was raised".
        assert isinstance(excinfo.value, SessionError)
        assert isinstance(str(excinfo.value), str) and str(excinfo.value)
    finally:
        session.close()
        server.should_exit = True
        thread.join(timeout=5)
