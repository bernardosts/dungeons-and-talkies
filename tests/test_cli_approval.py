"""Tests for U3 (frontend/cli/approval.py): the CLI approval gate flow.

Mirrors the U2 hermetic real-socket pattern (tests/test_cli_session.py): a
GateAdapter that emits a GATED tool call (character.create) on the first model
round and narrates on later rounds (dossier section E sketch), a hermetic
JsonlEventStore in a temp dir, uvicorn on an ephemeral socket, WireClient
started before any send. The U2 hermetic helpers (FakeEngine, _hermetic_store,
_build_hermetic_app, _start_server, wire_server, _make_session) are copied here so
test modules stay independent.

Four tests per the U3 brief: approve resolves the gate, reject resolves the
gate, a reaped gate is not mistaken for a terminal, and a deadline expiry raises
ApprovalError.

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
from backend.host_server import create_app
from frontend.cli.approval import ApprovalError, ApprovalGate, ApprovalOutcome
from frontend.cli.client import WireClient
from frontend.cli.session import CliSession, TurnResult


class GateResponse:
    """Model response with optional tool_calls (mirrors the adapter seam)."""

    def __init__(self, content: str = "", tool_calls: list[dict] | None = None) -> None:
        self.content = content
        self.tool_calls = tool_calls or []


class GateEngine:
    """Engine stand-in: logs call_tool calls and answers world.create / session.create.

    Exposes list_tool_schemas so the hermetic app registers the tool schemas into the
    dispatcher deps (realistic seam; with empty schemas the names pass through unchanged
    and the real tier registry still gates character.create).
    """

    def __init__(self) -> None:
        self.call_log: list[tuple[str, dict | None]] = []

    async def call_tool(self, name: str, arguments: dict | None = None) -> dict:
        self.call_log.append((name, arguments))
        if name == "world.create":
            return {"world_id": "world-u1"}
        if name == "session.create":
            # The app's session.start requires a usable session_id produced by session.create.
            return {"session_id": "session-001"}
        return {}

    async def list_tool_schemas(self) -> list[dict]:
        return []


class GateAdapter:
    """Two-phase adapter (dossier section E sketch): first model round emits a GATED
    tool call (character.create), later rounds narrate (no further tool calls)."""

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
    return JsonlEventStore(root=os.path.join(tempfile.mkdtemp(prefix="dnt-cli-approval-"), "rooms"))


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
    """Boot the hermetic app over a real socket, yield (base_url, server, thread, app),
    shut down (server.should_exit = True; thread.join(timeout=5)) in teardown."""
    app = _build_hermetic_app()
    base_url, server, thread = _start_server(app)
    try:
        yield base_url, server, thread, app
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def _make_session(base_url: str) -> tuple[CliSession, WireClient]:
    """Build a CliSession over a WireClient. The client's SSE stream is opened with
    start() (required before any send), as the WireClient contract pins. close() is owned
    by the caller's finally block."""
    client = WireClient(base_url, "conn-session")
    client.start()
    return CliSession(client), client


def _park_run(session: CliSession) -> TurnResult:
    """Create a room, start the session, run one turn. With the GateAdapter the first model
    round emits a GATED tool call, so the run parks at the pending_approval gate and
    run_turn returns a TurnResult with parked=True and approval_id set."""
    session.create_room("DM")
    session.start_session("U3")
    return session.run_turn()


def _engine_call_names(app: object) -> list[str]:
    """Return the names of tools the injected engine executed (call_log)."""
    return [name for name, _ in app.state.engine.call_log]


def test_approve_resolves_gate_and_completes(
    wire_server: tuple[str, uvicorn.Server, threading.Thread, object]
) -> None:
    """ApprovalGate.approve() on a parked run: state=complete, decision=approve,
    reaped=False, non-empty resumed-tail narrations, and the gated tool executed after
    approval (call_log contains character.create)."""
    base_url, _, _, app = wire_server
    session, _ = _make_session(base_url)
    try:
        result = _park_run(session)
        assert isinstance(result, TurnResult)
        assert result.parked is True
        assert result.approval_id is not None
        assert result.state == "parked"

        outcome = ApprovalGate(session).approve(result.approval_id)

        assert isinstance(outcome, ApprovalOutcome)
        assert outcome.state == "complete"
        assert outcome.decision == "approve"
        assert outcome.reaped is False
        assert outcome.narrations  # resumed-tail narration
        # The gated tool executed after approval.
        assert "character.create" in _engine_call_names(app)
    finally:
        session.close()


def test_reject_resolves_gate_and_completes(
    wire_server: tuple[str, uvicorn.Server, threading.Thread, object]
) -> None:
    """ApprovalGate.reject() on a parked run: state=complete, decision=reject,
    reaped=False, and the gated tool did NOT execute (call_log has no character.create)."""
    base_url, _, _, app = wire_server
    session, _ = _make_session(base_url)
    try:
        result = _park_run(session)
        assert result.parked is True
        assert result.approval_id is not None

        outcome = ApprovalGate(session).reject(result.approval_id)

        assert isinstance(outcome, ApprovalOutcome)
        assert outcome.state == "complete"
        assert outcome.decision == "reject"
        assert outcome.reaped is False
        # The gated tool was declined, not executed.
        assert "character.create" not in _engine_call_names(app)
    finally:
        session.close()


def test_reaped_frame_is_not_terminal_predicate_level() -> None:
    """A harness_state "reaped" frame is NOT mistaken for a terminal: the predicate
    returns "continue" (keep waiting) and sets reaped=True, because the run still
    reaches a terminal complete after the reaper declines (dispatcher.py:466-480).

    This is a predicate-level unit test of the invariant, avoiding the timing race
    where the reaper fires before the client sends the approval (in which case the
    gate is already closed and no tail frames arrive). The end-to-end reaped path
    is exercised by the server-side reaper in production; here we pin the client
    predicate's treatment of the reaped frame.
    """
    gate = ApprovalGate.__new__(ApprovalGate)
    gate._narrations = []
    gate._reaped = False
    gate._error = None
    gate._failed_seen = False
    gate._state = None
    gate._turn_seq = None
    gate._last_seq = None

    reaped_frame = {"type": "harness_state", "state": "reaped", "turn_seq": 5}
    status = gate._frame_predicate(reaped_frame)

    assert status == "continue"
    assert gate._reaped is True
    assert gate._state is None  # reaped is NOT a terminal state


def test_approval_error_on_deadline_expiry(
    wire_server: tuple[str, uvicorn.Server, threading.Thread, object]
) -> None:
    """ApprovalGate with a VERY short frame_timeout and an UNRESOLVABLE gate raises
    ApprovalError (U3's own failure class, not SessionError).

    The stream stays OPEN (the registry record exists via GET /sse, so send() returns
    200); the gate is made unresolvable by approving an approval_id for which NO gate is
    open (a room is created but no run is started), so route() answers with an error frame
    ("approval requires an open gate") that the predicate tolerates ("continue"). No
    terminal frame ever arrives, the frame_timeout expires, and approve() raises
    ApprovalError via the deadline path."""
    base_url, _, _, _ = wire_server
    session, _ = _make_session(base_url)
    try:
        # Create a room (NO run_turn): the conn is authenticated but NO gate is open, so
        # the approval frame routes to DispatchError -> error frame -> never terminal.
        session.create_room("DM")

        gate = ApprovalGate(session, frame_timeout=0.05)
        with pytest.raises(ApprovalError):
            gate.approve("ap-no-open-gate")
    finally:
        session.close()
