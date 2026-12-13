"""Tests for GAP-2 unit 6 SU-5 (frontend/cli/__main__.py): the rebuilt CLI REPL.

Two parts:
1. Hermetic unit tests of the NEW REPL wiring, with the five collaborators patched in the
   frontend.cli.__main__ namespace (fakes mirroring tests/test_cli_commands.py's
   FakeClient/FakeController/FakeSession pattern): delegation to CommandDispatcher.handle,
   auto-reconnect + session._client resync on StreamEndedError, reconnect-False role-lost,
   the minimal _drain_replay rendering subset, drain-catches-StreamEndedError, and the
   initial mint_conn_id wiring. Every test asserts a CONTRACT consequence (printed text,
   client identity, call counts) -- never a bare "did not raise".
2. One hermetic integration test: boot a GateAdapter app, start the server, and drive the
   REPL with scripted stdin (/room DM, /session U4, /go hello, approval "y", /quit),
   asserting the end-to-end wiring (world.create + session.create + character.create).

The old Slice-1 unit tests for the DELETED helpers (_handle_command / _STREAM_END_WARNING)
are removed with the helpers themselves (commands.py now owns every verb).

ASCII only. Modern type syntax. No emoji/arrows/box-drawing anywhere.
"""

from __future__ import annotations

import os
import socket
import sys
import tempfile
import threading
from collections.abc import Iterator

import pytest
import uvicorn

import frontend.cli.__main__ as cli_main
from backend.event_store import JsonlEventStore
from backend.host_server import create_app
from frontend.cli.__main__ import _drain_replay, main
from frontend.cli.client import StreamEndedError
from frontend.cli.identity import TokenStore
from frontend.cli.reconnect import ReconnectController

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


# ---------------------------------------------------------------- fakes (REPL wiring unit tests)


class FakeWireClient:
    """Minimal WireClient stand-in (mirrors test_cli_commands.py's FakeClient): records
    start/close, serves SCRIPTED frames -- a dict is returned, an Exception instance is
    raised. With EMPTY frames next_frame() raises TimeoutError (the drain's stop condition)."""

    def __init__(self, base_url: str, conn_id: str, frames: list | None = None) -> None:
        self.base_url = base_url
        self.conn_id = conn_id
        self.frames: list = list(frames) if frames else []
        self.started = False
        self.closed = 0
        self.next_frame_calls = 0

    def start(self) -> None:
        self.started = True

    def close(self) -> None:
        self.closed += 1

    def send(self, frame: dict) -> None:
        # The REPL itself never sends; recorded for completeness.
        pass

    def next_frame(self, timeout: float | None = None) -> dict:
        self.next_frame_calls += 1
        if self.frames:
            item = self.frames.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        raise TimeoutError("no frames scripted")  # drain stop condition


class FakeControllerForMain:
    """Minimal ReconnectController stand-in: scripted mint_conn_id (cli-1, cli-2, ...),
    recorded reconnect() (True adopts post_reconnect_client; False clears the token per
    Decision 6), note_seq mirroring the real anchor rule."""

    def __init__(self, *, base_url: str, token_store: TokenStore) -> None:
        self.base_url = base_url
        self.token_store = token_store
        self.client: FakeWireClient | None = None
        self.last_seq = 0
        self.is_dm: bool | None = None
        self.mint_calls = 0
        self.reconnect_calls = 0
        self.next_reconnect_ok = True
        self.post_reconnect_client = FakeWireClient(base_url, "cli-2")

    def mint_conn_id(self) -> str:
        self.mint_calls += 1
        return f"cli-{self.mint_calls}"

    def note_seq(self, frame: dict) -> None:
        if frame.get("type") != "event":
            return
        seq = frame.get("seq")
        if isinstance(seq, int) and seq > self.last_seq:
            self.last_seq = seq

    def reconnect(self) -> bool:
        self.reconnect_calls += 1
        if self.next_reconnect_ok:
            self.client = self.post_reconnect_client
            return True
        self.token_store.clear()  # Decision 6: token dropped, role-less state.
        return False


class FakeSessionForMain:
    """Minimal CliSession stand-in: carries _client (the resync target) and counts close()."""

    def __init__(self, client: object, **kwargs: object) -> None:
        self._client = client
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


class FakeDispatcherForMain:
    """Minimal CommandDispatcher stand-in: records handle() lines, serves scripted outcomes
    (a bool is returned, an Exception instance is raised). populate_store_once makes the
    first handle() populate the TokenStore (so a reconnect-False token-drop is observable)."""

    def __init__(
        self,
        *,
        session: object,
        controller: object,
        token_store: TokenStore,
        frame_timeout: float = 10.0,
    ) -> None:
        self.session = session
        self.controller = controller
        self.token_store = token_store
        self.handled: list[str] = []
        self.results: list = []
        self.populate_store_once = False
        self._populate_done = False

    def handle(self, line: str) -> bool:
        self.handled.append(line)
        if self.populate_store_once and not self._populate_done:
            self._populate_done = True
            self.token_store.set(
                token="TOK", room_id="R", is_dm=True, player_id="p", invite_code="INV"
            )
        if self.results:
            item = self.results.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        return True


def _install_fakes(monkeypatch: pytest.MonkeyPatch) -> dict:
    """Patch the five collaborators in the frontend.cli.__main__ namespace; return a record
    dict of every instance main() built (wire_clients / controllers / sessions / dispatchers)."""
    record: dict = {"wire_clients": [], "controllers": [], "sessions": [], "dispatchers": []}

    def wire_factory(base_url: str, conn_id: str) -> FakeWireClient:
        client = FakeWireClient(base_url, conn_id)
        record["wire_clients"].append(client)
        return client

    def controller_factory(*, base_url: str, token_store: TokenStore) -> FakeControllerForMain:
        controller = FakeControllerForMain(base_url=base_url, token_store=token_store)
        record["controllers"].append(controller)
        return controller

    def session_factory(client: object, **kwargs: object) -> FakeSessionForMain:
        session = FakeSessionForMain(client, **kwargs)
        record["sessions"].append(session)
        return session

    def dispatcher_factory(
        *, session: object, controller: object, token_store: TokenStore, frame_timeout: float = 10.0
    ) -> FakeDispatcherForMain:
        dispatcher = FakeDispatcherForMain(
            session=session, controller=controller, token_store=token_store,
            frame_timeout=frame_timeout,
        )
        record["dispatchers"].append(dispatcher)
        return dispatcher

    monkeypatch.setattr(cli_main, "WireClient", wire_factory)
    monkeypatch.setattr(cli_main, "ReconnectController", controller_factory)
    monkeypatch.setattr(cli_main, "CliSession", session_factory)
    monkeypatch.setattr(cli_main, "CommandDispatcher", dispatcher_factory)
    return record


def _run_main(monkeypatch: pytest.MonkeyPatch, lines: list[str]) -> None:
    """Drive cli_main.main() with scripted stdin (restored afterwards)."""
    old_stdin = sys.stdin
    sys.stdin = _ScriptedStdin(lines)
    try:
        main()
    finally:
        sys.stdin = old_stdin


# ---------------------------------------------------------------- unit tests (REPL wiring)


def test_repl_delegates_to_dispatcher_and_stops_on_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The REPL delegates EVERY non-blank line to dispatcher.handle() in order; True =
    continue, False = clean break (blank lines are skipped without a handle() call)."""
    record = _install_fakes(monkeypatch)

    def dispatcher_factory(*, session, controller, token_store, frame_timeout=10.0):
        d = FakeDispatcherForMain(
            session=session, controller=controller, token_store=token_store,
            frame_timeout=frame_timeout,
        )
        d.results = [True, False]  # /help -> True; /quit -> False (clean break)
        record["dispatchers"].append(d)
        return d

    monkeypatch.setattr(cli_main, "CommandDispatcher", dispatcher_factory)

    _run_main(monkeypatch, ["/help\n", "\n", "   \n", "/quit\n"])

    dispatcher = record["dispatchers"][-1]
    assert dispatcher.handled == ["/help\n", "/quit\n"]  # blanks skipped, in order
    session = record["sessions"][0]
    assert session.closed == 1  # finally: session.close() ran
    assert record["wire_clients"][0].started is True


def test_repl_auto_reconnect_resyncs_and_continues(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """StreamEndedError from handle(): print the reconnect message, run controller.reconnect(),
    RESYNC session._client to the new controller.client, drain, and CONTINUE (no break)."""
    record = _install_fakes(monkeypatch)

    def dispatcher_factory(*, session, controller, token_store, frame_timeout=10.0):
        d = FakeDispatcherForMain(
            session=session, controller=controller, token_store=token_store,
            frame_timeout=frame_timeout,
        )
        d.results = [StreamEndedError("stream ended"), True]  # /go raises; /quit -> False
        record["dispatchers"].append(d)
        return d

    monkeypatch.setattr(cli_main, "CommandDispatcher", dispatcher_factory)

    _run_main(monkeypatch, ["/go hello\n", "/quit\n"])

    out = capsys.readouterr().out
    assert "stream ended -- reconnecting" in out
    controller = record["controllers"][0]
    assert controller.reconnect_calls == 1
    session = record["sessions"][0]
    # RESYNC is the contract: session._client must BE the controller's new client.
    assert session._client is controller.client
    assert session._client is controller.post_reconnect_client
    assert session._client is not record["wire_clients"][0]
    # The drain ran against the NEW client and stopped on its TimeoutError (empty frames).
    assert controller.post_reconnect_client.next_frame_calls >= 1
    # The loop CONTINUED to the next line (/quit) instead of breaking.
    dispatcher = record["dispatchers"][-1]
    assert dispatcher.handled == ["/go hello\n", "/quit\n"]
    assert session.closed == 1


def test_repl_reconnect_false_prints_role_lost_and_drops_token(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """reconnect() False: print the role-lost message, the token is dropped (Decision 6),
    and the loop CONTINUES (the next line is still processed)."""
    record = _install_fakes(monkeypatch)

    def dispatcher_factory(*, session, controller, token_store, frame_timeout=10.0):
        d = FakeDispatcherForMain(
            session=session, controller=controller, token_store=token_store,
            frame_timeout=frame_timeout,
        )
        d.results = [StreamEndedError("stream ended"), False]  # /go raises; /quit -> False
        d.populate_store_once = True  # make the token-drop observable (set then cleared)
        record["dispatchers"].append(d)
        return d

    monkeypatch.setattr(cli_main, "CommandDispatcher", dispatcher_factory)
    # Make reconnect() fail (fake controller, Decision-6 token drop on False).
    def failing_controller_factory(*, base_url, token_store):
        c = FakeControllerForMain(base_url=base_url, token_store=token_store)
        c.next_reconnect_ok = False
        record["controllers"].append(c)
        return c

    monkeypatch.setattr(cli_main, "ReconnectController", failing_controller_factory)

    _run_main(monkeypatch, ["/go\n", "/quit\n"])

    out = capsys.readouterr().out
    assert "stream ended -- reconnecting" in out
    assert "*** reconnect failed -- role lost; /room (DM) or /join to start fresh ***" in out
    controller = record["controllers"][0]
    assert controller.reconnect_calls == 1
    # Decision 6: the token was DROPPED by the failed reconnect.
    assert record["dispatchers"][-1].token_store.has_token is False
    # The loop continued: /quit was still processed, and the session closed cleanly.
    dispatcher = record["dispatchers"][-1]
    assert dispatcher.handled == ["/go\n", "/quit\n"]
    assert record["sessions"][0].closed == 1


def test_drain_replay_renders_minimal_subset_and_stops_on_timeout(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """_drain_replay renders the Option-A minimal subset (replay narration event with speaker,
    live narration frame, pending_approval + id-based hint, error message; room_status SKIPPED),
    anchors every event via note_seq (last_seq = 7), and STOPS on TimeoutError."""
    controller = ReconnectController(base_url="http://x", token_store=TokenStore())
    client = FakeWireClient(
        "http://x",
        "cli-2",
        frames=[
            # Replay narration (event kind=narration, WITH seq + speaker).
            {
                "type": "event",
                "kind": "narration",
                "seq": 7,
                "payload": {"text": "You enter the tavern.", "speaker": "Gnome"},
                "room_id": None,
            },
            # LIVE narration (no seq, no speaker) -- limitation 2: render BOTH shapes.
            {"type": "narration", "text": "A goblin eyes you.", "room_id": None},
            # pending_approval (frontend-api.md 4.5 exact fields).
            {
                "type": "pending_approval",
                "approval_id": "ap-1",
                "summary": "Start a goblin encounter?",
                "tool": "encounter.start",
                "room_id": None,
            },
            # error (frontend-api.md 4.6 exact field: message).
            {"type": "error", "message": "session not started", "room_id": None},
            # room_status: SKIPPED (POST-MVP debt), but note_seq must still run on it (no-op).
            {"type": "room_status", "status": "OPEN", "room_id": None},
            TimeoutError("drain stop"),
        ],
    )
    controller.client = client

    _drain_replay(controller, frame_timeout=0.01)  # must not raise

    out = capsys.readouterr().out
    assert "You enter the tavern." in out
    assert "Gnome" in out  # speaker rendered when present
    assert "A goblin eyes you." in out
    assert "ap-1" in out
    assert "encounter.start" in out
    assert "Start a goblin encounter?" in out
    assert "/approval approve ap-1" in out  # id-based hint (SU-4b-ii: id REQUIRED)
    assert "session not started" in out
    assert "OPEN" not in out  # room_status skipped
    # note_seq anchored the replayed event; TimeoutError stopped the drain.
    assert controller.last_seq == 7
    assert client.next_frame_calls == 6


def test_drain_replay_catches_stream_ended_and_does_not_propagate() -> None:
    """StreamEndedError mid-drain is CAUGHT (we are inside the REPL's except handler): the
    drain stops, never re-raises, and leaves the remaining frames untouched."""
    controller = ReconnectController(base_url="http://x", token_store=TokenStore())
    leftover = {"type": "narration", "text": "never rendered", "room_id": None}
    client = FakeWireClient("http://x", "cli-2", frames=[StreamEndedError("dead"), leftover])
    controller.client = client

    _drain_replay(controller, frame_timeout=0.01)  # must NOT raise

    assert client.next_frame_calls == 1  # stopped at the stream-end, did not consume the rest
    assert client.frames == [leftover]


def test_repl_survives_stream_end_mid_drain(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """End-to-end REPL survival: handle() raises StreamEndedError, reconnect succeeds, the
    drain hits StreamEndedError on the NEW client -- the loop must SURVIVE (no crash) and
    still process the next line."""
    record = _install_fakes(monkeypatch)

    def dispatcher_factory(*, session, controller, token_store, frame_timeout=10.0):
        d = FakeDispatcherForMain(
            session=session, controller=controller, token_store=token_store,
            frame_timeout=frame_timeout,
        )
        d.results = [StreamEndedError("first drop"), True]
        record["dispatchers"].append(d)
        return d

    monkeypatch.setattr(cli_main, "CommandDispatcher", dispatcher_factory)

    def controller_factory(*, base_url, token_store):
        c = FakeControllerForMain(base_url=base_url, token_store=token_store)
        c.post_reconnect_client.frames = [StreamEndedError("second drop, mid-drain")]
        record["controllers"].append(c)
        return c

    monkeypatch.setattr(cli_main, "ReconnectController", controller_factory)

    _run_main(monkeypatch, ["/go\n", "/quit\n"])  # must complete without crashing

    out = capsys.readouterr().out
    assert "stream ended -- reconnecting" in out
    assert record["controllers"][0].reconnect_calls == 1
    dispatcher = record["dispatchers"][-1]
    assert dispatcher.handled == ["/go\n", "/quit\n"]  # loop survived the mid-drain stream-end
    assert record["sessions"][0].closed == 1


def test_initial_client_minted_via_controller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The INITIAL client is minted via controller.mint_conn_id() (first id "cli-1"), started
    BEFORE assignment, and controller.client + session._client both point at that client."""
    record = _install_fakes(monkeypatch)
    _run_main(monkeypatch, ["/quit\n"])  # handle() default returns True; EOF then breaks

    controller = record["controllers"][0]
    client = record["wire_clients"][0]
    assert controller.mint_calls == 1
    assert client.conn_id == "cli-1"
    assert client.base_url == "http://127.0.0.1:8000"  # default when DNT_HOST_URL is unset
    assert client.started is True
    assert controller.client is client  # assigned so the first reconnect closes it
    assert record["sessions"][0]._client is client


# ---------------------------------------------------------------- integration test


def test_repl_end_to_end_with_hermetic_app(
    wire_server: tuple[str, uvicorn.Server, threading.Thread, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end REPL wiring through the REAL CommandDispatcher: boot the hermetic
    GateAdapter app, drive the REPL with scripted stdin (/room DM, /session U4, /go hello,
    approval "y", /quit).

    commands.py _go KEEPS the Slice-1 parked-turn prompt: _approve_parked prints the
    approval_id and reads ONE y/n line from stdin ("y" -> approve). So the scripted stdin
    is unchanged; the /approval approve <id> verb is the ALTERNATIVE route, not a replacement
    for the /go prompt.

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
