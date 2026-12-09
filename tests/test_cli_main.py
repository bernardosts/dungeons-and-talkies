"""Tests for U4 (frontend/cli/__main__.py): the CLI REPL (command loop, approval flow,
stream-end vs transport-error distinction).

Two parts per the U4 brief:
1. Unit tests of the command-dispatch helper _handle_command (mock session; drives
   the loop's command handling without stdin/stdout coupling beyond capsys).
2. One hermetic integration test: boot a GateAdapter app, start the server, and drive the
   REPL with scripted stdin (/room DM, /session U4, /go hello, approval "y", /quit),
   asserting the end-to-end wiring (room created, session started, turn parked, approval
   resolves, gated tool executes).

Helpers (GateEngine/GateAdapter/_hermetic_store/_build_hermetic_app/_start_server/wire_server)
are self-contained in this module (mirrors the hermetic pattern used by tests/test_cli_approval.py),
so the test module stays independent.

ASCII only. Modern type syntax. No emoji/arrows/box-drawing anywhere.
"""

from __future__ import annotations

import os
import socket
import sys
import tempfile
import threading
from collections.abc import Iterator
from unittest.mock import MagicMock

import pytest
import uvicorn

from backend.event_store import JsonlEventStore
from backend.host_server import create_app
from frontend.cli.__main__ import _STREAM_END_WARNING, _handle_command, main
from frontend.cli.client import StreamEndedError, TransportError
from frontend.cli.session import CliSession, TurnResult

# ---------------------------------------------------------------- helpers (hermetic app)


class GateResponse:
    """Model response with optional tool_calls (mirrors the adapter seam)."""

    def __init__(self, content: str = "", tool_calls: list[dict] | None = None) -> None:
        self.content = content
        self.tool_calls = tool_calls or []


class GateEngine:
    """Engine stand-in: logs call_tool calls and answers world.create / session.create."""

    def __init__(self) -> None:
        self.call_log: list[tuple[str, dict | None]] = []

    async def call_tool(self, name: str, arguments: dict | None = None) -> dict:
        self.call_log.append((name, arguments))
        if name == "world.create":
            return {"world_id": "world-u1"}
        if name == "session.create":
            return {"session_id": "session-001"}
        return {}

    async def list_tool_schemas(self) -> list[dict]:
        return []


class GateAdapter:
    """Two-phase adapter: first model round emits a GATED tool call (character.create),
    later rounds narrate (no further tool calls)."""

    def __init__(self) -> None:
        self._round = 0
        self.content = "The gate opens."
        self.tool_calls = [
            {
                "name": "character.create",
                "args": {"session_id": "session-001", "name": "Gnome"},
            }
        ]

    def bind_tools(self, tools):
        outer = self

        class _Bound:
            def invoke(self, messages):
                outer._round += 1
                calls = outer.tool_calls if outer._round == 1 else []
                return GateResponse(content=outer.content, tool_calls=calls)

            async def ainvoke(self, messages):
                return self.invoke(messages)

        return _Bound()

    def extract_content(self, response):
        return response.content


def _hermetic_store() -> JsonlEventStore:
    """Event store rooted in a fresh temp dir (hermetic, so no test writes to the repo data dir)."""
    return JsonlEventStore(root=os.path.join(tempfile.mkdtemp(prefix="dnt-cli-main-"), "rooms"))


def _build_hermetic_app() -> object:
    """Build the app with the injected GateEngine/GateAdapter (no model env needed)."""
    from langgraph.checkpoint.memory import InMemorySaver

    return create_app(
        engine=GateEngine(),
        adapter=GateAdapter(),
        saver=InMemorySaver(),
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
def wire_server() -> Iterator[tuple[str, uvicorn.Server, threading.Thread, object]]:
    """Function-scoped fixture: boot the hermetic app over a real socket, yield
    (base_url, server, thread, app), shut down (server.should_exit = True; thread.join(timeout=5))
    in teardown."""
    app = _build_hermetic_app()
    base_url, server, thread = _start_server(app)
    try:
        yield base_url, server, thread, app
    finally:
        server.should_exit = True
        thread.join(timeout=5)


class _ScriptedStdin:
    """Fake stdin: serves lines in order, then raises EOFError (like closed stdin)."""

    def __init__(self, lines: list[str]) -> None:
        self._lines = list(lines)

    def readline(self) -> str:
        if not self._lines:
            raise EOFError("stdin closed")
        return self._lines.pop(0)


def _mock_session() -> MagicMock:
    """Mock CliSession with the shapes the REPL touches (create_room, start_session, chat,
    run_turn returning a non-parked TurnResult with narrations)."""
    session = MagicMock(spec=CliSession)
    session.create_room.return_value = "room-1"
    session.invite_code = "inv-1"
    session.start_session.return_value = "session-1"
    session.session_id = "session-1"
    session.run_turn.return_value = TurnResult(
        state="complete",
        turn_seq=1,
        error=None,
        narrations=["narration-1"],
        parked=False,
        approval_id=None,
        tool=None,
        summary=None,
    )
    return session


# ---------------------------------------------------------------- unit tests


def test_room_command_creates_room(capsys: pytest.CaptureFixture[str]) -> None:
    """/room DM: create_room called with "DM", prints room_id + invite_code, loop continues."""
    session = _mock_session()
    assert _handle_command(session, "/room DM") is True
    session.create_room.assert_called_once_with("DM")
    out = capsys.readouterr().out
    assert "room-1" in out
    assert "inv-1" in out


def test_session_command_starts_session(capsys: pytest.CaptureFixture[str]) -> None:
    """/session U4: start_session called with "U4", prints session_id, loop continues."""
    session = _mock_session()
    assert _handle_command(session, "/session U4") is True
    session.start_session.assert_called_once_with("U4")
    out = capsys.readouterr().out
    assert "session-1" in out


def test_session_command_title_omitted_passes_none(capsys: pytest.CaptureFixture[str]) -> None:
    """/session (no title): start_session called with None (title optional)."""
    session = _mock_session()
    assert _handle_command(session, "/session") is True
    session.start_session.assert_called_once_with(None)


def test_go_command_runs_turn(capsys: pytest.CaptureFixture[str]) -> None:
    """/go hello: chat called with "hello", run_turn called, narrations printed, loop continues."""
    session = _mock_session()
    assert _handle_command(session, "/go hello") is True
    session.chat.assert_called_once_with("hello")
    session.run_turn.assert_called_once()
    out = capsys.readouterr().out
    assert "narration-1" in out


def test_plain_text_is_shorthand_for_go(capsys: pytest.CaptureFixture[str]) -> None:
    """A plain text line (no leading /) is shorthand for /go <text>."""
    session = _mock_session()
    assert _handle_command(session, "hello") is True
    session.chat.assert_called_once_with("hello")
    session.run_turn.assert_called_once()
    assert "narration-1" in capsys.readouterr().out


def test_quit_command_exits(capsys: pytest.CaptureFixture[str]) -> None:
    """/quit: loop stops (returns False)."""
    session = _mock_session()
    assert _handle_command(session, "/quit") is False
    out = capsys.readouterr().out
    assert "Goodbye" in out


def test_exit_command_also_stops(capsys: pytest.CaptureFixture[str]) -> None:
    """/exit is also a clean shutdown (returns False)."""
    session = _mock_session()
    assert _handle_command(session, "/exit") is False


def test_unknown_command_prints_error(capsys: pytest.CaptureFixture[str]) -> None:
    """Unknown /command: error printed, loop continues (returns True)."""
    session = _mock_session()
    assert _handle_command(session, "/bogus") is True
    out = capsys.readouterr().out
    assert "Unknown command" in out


def test_stream_ended_breaks_loop(capsys: pytest.CaptureFixture[str]) -> None:
    """StreamEndedError from run_turn: loud warning printed, loop breaks (returns False)."""
    session = _mock_session()
    session.run_turn.side_effect = StreamEndedError("stream ended")
    assert _handle_command(session, "/go hello") is False
    out = capsys.readouterr().out
    assert _STREAM_END_WARNING in out


def test_transport_error_does_not_break_loop(capsys: pytest.CaptureFixture[str]) -> None:
    """TransportError from run_turn: error printed, loop continues (returns True)."""
    session = _mock_session()
    session.run_turn.side_effect = TransportError("connection refused")
    assert _handle_command(session, "/go hello") is True
    out = capsys.readouterr().out
    assert "Turn error" in out


def test_help_command_prints_commands(capsys: pytest.CaptureFixture[str]) -> None:
    """/help: command list printed, loop continues."""
    session = _mock_session()
    assert _handle_command(session, "/help") is True
    out = capsys.readouterr().out
    assert "room" in out
    assert "go" in out


# ---------------------------------------------------------------- integration test


def test_repl_end_to_end_with_hermetic_app(
    wire_server: tuple[str, uvicorn.Server, threading.Thread, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end REPL wiring: boot the hermetic GateAdapter app, drive the REPL with scripted
    stdin (/room DM, /session U4, /go hello, approval "y", /quit).

    The REPL reads the wire target from the DNT_HOST_URL env var (default
    http://127.0.0.1:8000), so the hermetic base_url must be pointed at by the env var.
    Asserts the end-to-end wiring: the room is created, the session starts, the turn parks
    (pending_approval gate), the approval resolves, and the gated tool (character.create)
    executes after approval."""
    _base_url, _server, _thread, app = wire_server
    # Point the REPL's WireClient at the hermetic server for this test.
    monkeypatch.setenv("DNT_HOST_URL", _base_url)
    scripted_stdin = _ScriptedStdin(
        ["/room DM\n", "/session U4\n", "/go hello\n", "y\n", "/quit\n"]
    )
    old_stdin = sys.stdin
    sys.stdin = scripted_stdin
    try:
        main()
    finally:
        sys.stdin = old_stdin

    names = [name for name, _ in app.state.engine.call_log]
    # Room + session + the gated tool executed after approval.
    assert "world.create" in names
    assert "session.create" in names
    assert "character.create" in names
