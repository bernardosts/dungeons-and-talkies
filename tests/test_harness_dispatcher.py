"""Unit/integration tests for backend/harness/dispatcher.py (Unit H2 - HarnessDispatcher).

These tests exercise the per-room turn-graph host WITHOUT importing the engine, wire
layer, game logic, or any application source. Every external behavior is supplied by
fakes wired through turn_graph.set_dependencies(), so the tests only depend on stdlib,
langgraph, and harness primitives (turn_graph, cancel, turn_bookkeeping).

The compiled turn graph carries a real SQLite checkpoint, so each graph-running test
builds the dispatcher and runs it INSIDE an `async with AsyncSqliteSaver` context that
keeps the saver's connection thread alive for the whole run (verified pattern from
tests/test_harness_turn_graph.py). A unique DB file per test avoids cross-test thread
conflicts.

Constraints honored here:
  * ASCII-only source (verified with grep -qP '[^\\x00-\\xFF]').
  * Imports limited to stdlib + langgraph + harness primitives + ROOM_MANAGER singleton
    (from backend.harness.cancel, where it is defined) + backend.harness.turn_graph.
  * No engine/wire/game imports.
  * No pytest-asyncio: each async test is driven with asyncio.run(...).
"""

from __future__ import annotations

import asyncio
import logging
import os
import tempfile
import uuid
from types import SimpleNamespace
from typing import Any

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from backend.harness import dispatcher
from backend.harness.cancel import ROOM_MANAGER
from backend.harness.dispatcher import HarnessDispatcher
from backend.room_session import Phase

# --------------------------------------------------------------------------- #
# Fakes and dependency wiring (verbatim patterns from
# tests/test_harness_turn_graph.py)
# --------------------------------------------------------------------------- #


class FakeResponse:
    """Minimal LLM response: content text plus an optional list of tool calls."""

    def __init__(self, content: str = "", tool_calls: list[dict[str, Any]] | None = None) -> None:
        self.content = content
        self.tool_calls = list(tool_calls) if tool_calls is not None else []


class FakeBoundModel:
    """Bound model returned by FakeAdapter.bind_tools.

    Mirrors the REAL langchain Runnable contract: ``invoke`` is SYNC (returns
    the message directly) and ``ainvoke`` is the async surface the harness must
    await (see tests/test_turn_graph_built_contract.py for the red-on-revert
    proof against the real langchain surface).
    """

    def __init__(self, adapter: FakeAdapter) -> None:
        self._adapter = adapter

    def invoke(self, messages: list[dict[str, Any]]) -> FakeResponse:
        return FakeResponse(content=self._adapter.content, tool_calls=self._adapter.tool_calls)

    async def ainvoke(self, messages: list[dict[str, Any]]) -> FakeResponse:
        return self.invoke(messages)


class FakeAdapter:
    """Stand-in for the LLM adapter: bind_tools + extract_content."""

    def __init__(self, content: str = "", tool_calls: list[dict[str, Any]] | None = None) -> None:
        self.content = content
        self.tool_calls = list(tool_calls) if tool_calls is not None else []

    def bind_tools(self, tools: list[Any]) -> FakeBoundModel:
        return FakeBoundModel(self)

    def extract_content(self, response: FakeResponse) -> str:
        return response.content


class SlowBoundModel(FakeBoundModel):
    """Bound model whose async call is slow (simulates a long LLM call)."""

    async def ainvoke(self, messages: list[dict[str, Any]]) -> FakeResponse:
        await asyncio.sleep(0.2)
        return self.invoke(messages)


class SlowAdapter(FakeAdapter):
    """Adapter whose bound model is slow (drives the case-b drain window)."""

    def bind_tools(self, tools: list[Any]) -> SlowBoundModel:
        return SlowBoundModel(self)


class TwoPhaseBoundModel(FakeBoundModel):
    """Bound model that emits tool_calls on the first call, narration-only after.

    Overrides the SYNC invoke; the inherited async ainvoke delegates to it.
    """

    def invoke(self, messages: list[dict[str, Any]]) -> FakeResponse:
        if self._adapter._round == 0:
            self._adapter._round = 1
            return FakeResponse(content=self._adapter.content, tool_calls=self._adapter.tool_calls)
        return FakeResponse(content=self._adapter.content, tool_calls=[])


class TwoPhaseAdapter(FakeAdapter):
    """Adapter producing a gated tool round first, then narration-only (one approve completes)."""

    def __init__(self, content: str = "", tool_calls: list[dict[str, Any]] | None = None) -> None:
        super().__init__(content=content, tool_calls=tool_calls)
        self._round = 0

    def bind_tools(self, tools: list[Any]) -> TwoPhaseBoundModel:
        return TwoPhaseBoundModel(self)


class SlowResumeBoundModel(TwoPhaseBoundModel):
    """Two-phase model whose post-gate (narration) call is slow, widening the
    RUNNING window of a resumed run so tests can poll it mid-resume."""

    async def ainvoke(self, messages: list[dict[str, Any]]) -> FakeResponse:
        first_round = self._adapter._round == 0
        response = self.invoke(messages)
        if not first_round:
            await asyncio.sleep(0.3)
        return response


class SlowResumeTwoPhaseAdapter(TwoPhaseAdapter):
    """Two-phase adapter with a slow resumed phase (see SlowResumeBoundModel)."""

    def bind_tools(self, tools: list[Any]) -> SlowResumeBoundModel:
        return SlowResumeBoundModel(self)


class FakeEngine:
    """Stand-in for the engine: async call_tool plus a roster lookup (real EngineClient surface)."""

    def __init__(self) -> None:
        self.call_log: list[tuple[str, dict[str, Any]]] = []

    async def call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        self.call_log.append((name, args))
        return {"success": True, "tool": name}

    def character_list(self, session_id: str) -> list[dict[str, Any]]:
        return [{"name": "Hero", "hp_current": 10}]


def FakeTiers() -> Any:
    """Delegates tier resolution to the real get_tier (permitted import)."""
    from backend.harness.tiers import get_tier

    class _T:
        def get_tier(self, name: str, args: dict[str, Any]):
            return get_tier(name, dict(args))

    return _T()


def _base_state(**overrides: Any) -> dict[str, Any]:
    """Full base_state template with every State field initialized."""
    state: dict[str, Any] = {
        "room_id": "room-1",
        "phase": "ACTIVE",
        "session_id": "session-1",
        "world_id": "world-1",
        "turn_actor": None,
        "objective": "Obj",
        "context": {},
        "last_response": {},
        "response_tools": [],
        "tool_results": [],
        "pending_approvals": [],
        "narration": [],
        "roster": [{"name": "Hero", "hp_current": 10}],
        "encounter": {"status": "inactive", "participants": []},
        "recent_chat": [],
        "recent_events": [],
        "dm_instruction": "x",
        "dm_decision": None,
        "done": False,
        "turn_count": 0,
        "incremental_summary": "",
    }
    state.update(overrides)
    return state


def _gated_approval(approval_id: str = "approval-1") -> dict[str, Any]:
    """A tier-2 gated tool call that execute_tools holds in pending_approvals."""
    return {
        "approval_id": approval_id,
        "tool": "character.create",
        "args": {"session_id": "session-1", "name": "Gnome"},
        "summary": 'character.create: {"session_id": "session-1", "name": "Gnome"}',
        "tier": "gated",
    }


def _active_room(room_id: str) -> None:
    """Create a room and move it to ACTIVE (the kickoff gate requires phase == ACTIVE)."""
    ROOM_MANAGER.create_room(
        room_id,
        "code",
        title="test room",
        world_background="",
        rpg_system="dnd",
        owner_player_id="player-000000000001",
        owner_display_name="dm",
        owner_token="0123456789abcdef0123456789abcdef",
    )
    ROOM_MANAGER.transition_phase(room_id, Phase.ACTIVE)


def _gate_adapter() -> FakeAdapter:
    """Adapter that produces a tier-2 gated tool call (opens the approval gate)."""
    return FakeAdapter(
        content="The gate opens.",
        tool_calls=[{"name": "character.create", "args": {"session_id": "session-1", "name": "Gnome"}}],
    )


# --------------------------------------------------------------------------- #
# Saver-lifetime helper: build the dispatcher and run it INSIDE the saver context.
# The compiled graph carries a live SQLite checkpoint; the connection thread must stay
# alive for the whole run (see module docstring). A unique DB per test avoids cross-test
# thread conflicts.
# --------------------------------------------------------------------------- #


async def _run_graph_test(engine: Any, adapter: Any, body: Any) -> None:
    db = os.path.join(tempfile.gettempdir(), f"dnt_disp_{uuid.uuid4().hex}.db")
    async with AsyncSqliteSaver.from_conn_string(db) as saver:
        disp = HarnessDispatcher(engine, adapter, FakeTiers(), saver, ROOM_MANAGER)
        await body(disp)


async def _poll_until(state_fn: Any, target: Any, timeout: float = 2.0) -> bool:
    """Poll a (possibly async) predicate until it returns target (or after timeout)."""
    loop = asyncio.get_event_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if state_fn() is target:
            return True
        await asyncio.sleep(0.01)
    return state_fn() is target


# --------------------------------------------------------------------------- #
# Tests
# --------------------------------------------------------------------------- #


def test_narration_only_completes():
    """A plain narration-only turn completes (done True) and releases the lock."""
    room_id = "room-narration"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            await disp.run_turn(room_id)
            cfg = disp.config_for(room_id)
            st = await disp.graph.ainvoke(None, config=cfg)
            assert st.get("done") is True
            assert ROOM_MANAGER.is_thinking(room_id) is False

        asyncio.run(
            _run_graph_test(FakeEngine(), FakeAdapter(content="The torch flickers on the wall."), _body)
        )
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_queue_serialization():
    """run_turn queue serializes concurrent dispatch against the room lock."""
    room_id = "room-queue"
    ROOM_MANAGER.create_room(
        room_id,
        "code",
        title="test room",
        world_background="",
        rpg_system="dnd",
        owner_player_id="player-000000000001",
        owner_display_name="dm",
        owner_token="0123456789abcdef0123456789abcdef",
    )
    try:
        assert ROOM_MANAGER.begin_turn(room_id) is True
        # Busy now: a second begin_turn returns False (caller would queue).
        assert ROOM_MANAGER.begin_turn(room_id) is False
        ROOM_MANAGER.enqueue_run_turn(room_id, "tok")
        assert ROOM_MANAGER.pop_queued_run_turn(room_id) == "tok"
        assert ROOM_MANAGER.pop_queued_run_turn(room_id) is None
        ROOM_MANAGER.end_turn(room_id)
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_gate_hold_and_resume():
    """A gate-open turn parks at PAUSED_AT_GATE; a DM decision resumes it to done."""
    room_id = "room-gate"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))
            task = asyncio.create_task(disp.run_turn(room_id))
            assert await _poll_until(lambda: disp.run_state_for(room_id), dispatcher.RunState.PAUSED_AT_GATE)
            # NEW-4/A6: echo the generated uuid approval id from the emitted payload.
            approval_id = next(p["approval_id"] for _, et, p in events if et == "pending_approval")
            disp.set_room_decision(room_id, {"action": "approve", "approval_id": approval_id})
            await task
            cfg = disp.config_for(room_id)
            st = await disp.graph.ainvoke(None, config=cfg)
            assert st.get("done") is True
            assert ROOM_MANAGER.is_thinking(room_id) is False

        adapter = TwoPhaseAdapter(
            content="The gate opens.",
            tool_calls=[{"name": "character.create", "args": {"session_id": "session-1", "name": "Gnome"}}],
        )
        asyncio.run(_run_graph_test(FakeEngine(), adapter, _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_run_state_is_running_during_resumed_run():
    """S1 regression: once the DM decision resolves the gate, run_state must go back to
    RUNNING for the whole resumed run -- it must NOT stay stale at PAUSED_AT_GATE. Without
    the reset at the resume choke point, _on_steer would wrongly refuse steers and
    handle_cancel would take the mark_canceled branch instead of the drain branch."""
    room_id = "room-resume-running"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))
            task = asyncio.create_task(disp.run_turn(room_id))
            assert await _poll_until(lambda: disp.run_state_for(room_id), dispatcher.RunState.PAUSED_AT_GATE)
            # NEW-4/A6: echo the generated uuid approval id from the emitted payload.
            approval_id = next(p["approval_id"] for _, et, p in events if et == "pending_approval")
            disp.set_room_decision(room_id, {"action": "approve", "approval_id": approval_id})
            # The resumed phase is deliberately slow, so RUNNING is observable mid-resume.
            assert await _poll_until(lambda: disp.run_state_for(room_id), dispatcher.RunState.RUNNING)
            await task  # the run must still complete normally
            assert disp.run_state_for(room_id) == dispatcher.RunState.IDLE
            cfg = disp.config_for(room_id)
            st = await disp.graph.ainvoke(None, config=cfg)
            assert st.get("done") is True

        adapter = SlowResumeTwoPhaseAdapter(
            content="The gate opens.",
            tool_calls=[{"name": "character.create", "args": {"session_id": "session-1", "name": "Gnome"}}],
        )
        asyncio.run(_run_graph_test(FakeEngine(), adapter, _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_reaper_auto_decline():
    """An unattended gate is auto-declined by the reaper (timeout); turn finishes."""
    room_id = "room-reaper"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            disp._reaper_timeout = 0.05
            task = asyncio.create_task(disp.run_turn(room_id))
            assert await _poll_until(lambda: disp.run_state_for(room_id), dispatcher.RunState.PAUSED_AT_GATE)
            await task  # reaper auto-declines after timeout; resume routes to publish
            assert disp.run_state_for(room_id) == dispatcher.RunState.IDLE
            cfg = disp.config_for(room_id)
            st = await disp.graph.ainvoke(None, config=cfg)
            assert st.get("done") is True

        adapter = TwoPhaseAdapter(
            content="The gate opens.",
            tool_calls=[{"name": "character.create", "args": {"session_id": "session-1", "name": "Gnome"}},]
        )
        asyncio.run(_run_graph_test(FakeEngine(), adapter, _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_on_cancel_case_a_parked():
    """Cancel a gate-parked turn: mark_canceled + reaper-resume routes to done (non-replayable)."""
    room_id = "room-cancel"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            task = asyncio.create_task(disp.run_turn(room_id))
            assert await _poll_until(lambda: disp.run_state_for(room_id), dispatcher.RunState.PAUSED_AT_GATE)
            await disp.on_cancel(room_id)
            await task
            cfg = disp.config_for(room_id)
            st = await disp.graph.ainvoke(None, config=cfg)
            assert st.get("done") is True
            assert ROOM_MANAGER.is_thinking(room_id) is False
            seq = disp.turn_seq_for(room_id)
            assert disp.book_for(room_id).is_aborted(seq) is True

        adapter = TwoPhaseAdapter(
            content="The gate opens.",
            tool_calls=[{"name": "character.create", "args": {"session_id": "session-1", "name": "Gnome"}},]
        )
        asyncio.run(_run_graph_test(FakeEngine(), adapter, _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_graph_drain_case_b():
    """Case-b: a cooperative drain (request_drain) stops the run and yields IDLE."""
    room_id = "room-drain"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            state = _base_state(room_id=room_id, session_id="session-1", phase="ACTIVE", done=False)
            task = asyncio.create_task(disp._run_until_complete(room_id, state))
            await asyncio.sleep(0.05)
            disp.control_for(room_id).request_drain("cancel")
            await task  # GraphDrained is caught inside _run_until_complete -> returns IDLE
            assert disp.run_state_for(room_id) == dispatcher.RunState.IDLE

        asyncio.run(_run_graph_test(FakeEngine(), SlowAdapter(content="Slow turn."), _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_gate_open_emits_pending_approval():
    """A gate-open turn emits one pending_approval per held approval before parking at PAUSED_AT_GATE."""
    room_id = "room-gate-emitter"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))
            task = asyncio.create_task(disp.run_turn(room_id))
            assert await _poll_until(lambda: disp.run_state_for(room_id), dispatcher.RunState.PAUSED_AT_GATE)

            approvals = [e for e in events if e[1] == "pending_approval"]
            assert len(approvals) == 1
            rid, _et, payload = approvals[0]
            assert rid == room_id
            # NEW-4/A6: approval ids are uuid-unique, opaque strings; echo the emitted id.
            assert payload["approval_id"].startswith("approval-")
            assert payload["tool"] == "character.create"

            disp.set_room_decision(room_id, {"action": "approve", "approval_id": payload["approval_id"]})
            await task

        adapter = TwoPhaseAdapter(
            content="The gate opens.",
            tool_calls=[{"name": "character.create", "args": {"session_id": "session-1", "name": "Gnome"}}],
        )
        asyncio.run(_run_graph_test(FakeEngine(), adapter, _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


# --------------------------------------------------------------------------- #
# HB3-10: approval-gate wiring (control-plane gate_resolved signals)
# --------------------------------------------------------------------------- #


def _gate_adapter_two_phase() -> TwoPhaseAdapter:
    """Adapter producing one gated tool round, then narration-only (one approve completes)."""
    return TwoPhaseAdapter(
        content="The gate opens.",
        tool_calls=[{"name": "character.create", "args": {"session_id": "session-1", "name": "Gnome"}}],
    )


def test_gate_resume_emits_gate_resolved_after_pending_approval():
    """(HB3-10 dispatcher test 1) On the approval-resume path the emitter records a
    gate_resolved AFTER the pending_approval, before run_turn returns."""
    room_id = "room-gate-resolved"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))
            task = asyncio.create_task(disp.run_turn(room_id))
            assert await _poll_until(lambda: disp.run_state_for(room_id), dispatcher.RunState.PAUSED_AT_GATE)
            assert [e for e in events if e[1] == "pending_approval"]  # gate prompt went out

            # NEW-4/A6: echo the generated uuid approval id from the emitted payload.
            approval_id = next(p["approval_id"] for _, et, p in events if et == "pending_approval")
            disp.set_room_decision(room_id, {"action": "approve", "approval_id": approval_id})
            await task  # run has fully returned; both close points must have fired

            kinds = [e[1] for e in events]
            assert "pending_approval" in kinds
            # The pause choke point closes the gate BEFORE the run resumes, i.e. strictly after
            # the prompt and before run_turn returned. The run_turn finally adds a defensive
            # second close; either way at least one gate_resolved follows the pending_approval.
            first_pending = kinds.index("pending_approval")
            closes = [i for i, k in enumerate(kinds) if k == "gate_resolved"]
            assert closes and all(i > first_pending for i in closes)
            assert all(e[0] == room_id for e in events if e[1] == "gate_resolved")

        asyncio.run(_run_graph_test(FakeEngine(), _gate_adapter_two_phase(), _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_cancel_at_gate_emits_gate_resolved():
    """(HB3-10 dispatcher test 2) Cancelling a gate-parked turn resolves the waiter; the
    choke point records a gate_resolved after the pending_approval."""
    room_id = "room-cancel-gate"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))
            task = asyncio.create_task(disp.run_turn(room_id))
            assert await _poll_until(lambda: disp.run_state_for(room_id), dispatcher.RunState.PAUSED_AT_GATE)
            await disp.on_cancel(room_id)
            await task

            kinds = [e[1] for e in events]
            first_pending = kinds.index("pending_approval")
            closes = [i for i, k in enumerate(kinds) if k == "gate_resolved"]
            assert closes and all(i > first_pending for i in closes)

        asyncio.run(_run_graph_test(FakeEngine(), _gate_adapter_two_phase(), _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_recursion_cap_is_observable(caplog, monkeypatch) -> None:
    """(E2E-U4 Q6.5) A model that never stops calling tools hits the graph recursion cap;
    the hard stop must be OBSERVABLE (request-lifecycle.md:502-504): logger.error fires,
    a controlled closing narration is emitted through the emitter, and the run state
    returns to IDLE. Today the except GraphRecursionError branch swallows everything
    silently -- this test is the red-on-revert guard for that silence."""
    # The installed langgraph (1.2.24) defaults recursion_limit to 10007 (NOT 25 as the
    # design brief assumed): riding that cap in a test would take ~10k super-steps and
    # ~1.4GB of checkpoint writes. Pin a small cap for THIS test only, via the module
    # default langgraph's ensure_config reads at call time. Production config is
    # untouched -- this is a test-scoped bound, same spirit as the brief's "do not set
    # recursion_limit" (which forbids a PRODUCT change, not a test fixture).
    import langgraph._internal._config as _lg_config

    monkeypatch.setattr(
        _lg_config, "DEFAULT_RECURSION_LIMIT", _lg_config._DefaultRecursionLimit(12)
    )

    room_id = "room-recursion"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))
            await disp.run_turn(room_id)
            # Hard stop still ends the turn cleanly: IDLE, no crash out of run_turn.
            assert disp.run_state_for(room_id) == dispatcher.RunState.IDLE
            # Exactly ONE controlled closing narration frame via the emitter.
            hard_stops = [
                e for e in events if e[1] == "narration" and e[2] == {"text": dispatcher.HARD_STOP_TEXT}
            ]
            assert len(hard_stops) == 1
            assert hard_stops[0][0] == room_id

        # An AUTO tool (dice.roll) always re-emitted: llm_node/execute_tools loop until
        # langgraph's recursion cap raises GraphRecursionError inside the dispatcher.
        adapter = FakeAdapter(
            content="",
            tool_calls=[{"name": "dice.roll", "args": {"expression": "2d6"}}],
        )
        with caplog.at_level(logging.ERROR, logger="backend.harness.dispatcher"):
            asyncio.run(_run_graph_test(FakeEngine(), adapter, _body))
        assert any("recursion" in r.message.lower() for r in caplog.records), (
            f"expected a recursion-cap error log, got: {[r.message for r in caplog.records]}"
        )
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_run_turn_finally_emits_gate_resolved_without_gate():
    """(HB3-10 dispatcher test 3, defensive) A gate-free narration-only run still emits
    exactly one gate_resolved from run_turn's finally (harmless idempotent close; no stuck
    gate can survive any exit path). H2b: the finally payload carries the finished run's seq."""
    room_id = "room-no-gate-close"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))
            await disp.run_turn(room_id)

            kinds = [e[1] for e in events]
            assert "pending_approval" not in kinds
            assert kinds.count("gate_resolved") == 1
            # H2b: the finally site labels the frame with the run that just ended.
            assert events[-1] == (room_id, "gate_resolved", {"turn_seq": 1})

        asyncio.run(
            _run_graph_test(FakeEngine(), FakeAdapter(content="The torch flickers on the wall."), _body)
        )
    finally:
        ROOM_MANAGER.close_room(room_id)


# --------------------------------------------------------------------------- #
# A5 regression (triage item 13): _run_until_complete must not strand
# _run_state at PAUSED_AT_GATE (or RUNNING) when an exception escapes the loop.
# --------------------------------------------------------------------------- #


def test_wait_for_decision_crash_resets_run_state():
    """(A5) If _wait_for_decision raises while the run is parked, the exception still
    escapes run_turn, but the finally inside _run_until_complete must reset the stale
    PAUSED_AT_GATE to IDLE. Without the reset, handle_cancel takes the
    mark_canceled branch on a dead run instead of the IDLE no-op branch, and the room
    state leaks as 'parked' forever. RED before the try/finally lands."""
    room_id = "room-crash-wait"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))

            async def _boom(_room_id: str) -> dict[str, Any]:
                # Yield first so the PAUSED_AT_GATE park is observable to the poll
                # (a raise with no await point never lets the scheduler interleave).
                await asyncio.sleep(0.01)
                raise RuntimeError("wait_for_decision exploded")

            disp._wait_for_decision = _boom  # type: ignore[method-assign]
            task = asyncio.create_task(disp.run_turn(room_id))
            assert await _poll_until(
                lambda: disp.run_state_for(room_id), dispatcher.RunState.PAUSED_AT_GATE
            )
            crashed = False
            try:
                await task
            except RuntimeError:
                crashed = True  # the exception must STILL escape (fix resets state, not raises)
            assert crashed
            # The dust settles: no leaked PAUSED_AT_GATE after an abnormal exit.
            assert disp.run_state_for(room_id) == dispatcher.RunState.IDLE
            # run_turn's finally still closed the gate and released the lock.
            assert any(e[1] == "gate_resolved" for e in events)
            assert ROOM_MANAGER.is_thinking(room_id) is False
            # Cancel-after-crash takes the IDLE branch: no-op, nothing aborted.
            outcome = await disp.on_cancel(room_id)
            assert outcome.case is dispatcher.RunState.IDLE
            assert outcome.aborted is False
            assert outcome.lock_released is False

        asyncio.run(_run_graph_test(FakeEngine(), _gate_adapter_two_phase(), _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_aupdate_state_crash_resets_run_state():
    """(A5) Same class of defect on the resume side: if aupdate_state raises after the
    decision resolved, the run strands at RUNNING (a live-drain state on a dead run:
    handle_cancel would 'drain' a corpse). The finally must reset to IDLE as well.
    RED before the try/finally lands."""
    room_id = "room-crash-aupdate"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))
            task = asyncio.create_task(disp.run_turn(room_id))
            assert await _poll_until(
                lambda: disp.run_state_for(room_id), dispatcher.RunState.PAUSED_AT_GATE
            )

            async def _boom(*args: Any, **kwargs: Any) -> Any:
                raise RuntimeError("aupdate_state exploded")

            disp._graph.aupdate_state = _boom  # type: ignore[method-assign]
            # NEW-4/A6: echo the generated uuid approval id from the emitted payload.
            approval_id = next(
                p["approval_id"]
                for _, et, p in events
                if et == "pending_approval"
            )
            disp.set_room_decision(room_id, {"action": "approve", "approval_id": approval_id})
            crashed = False
            try:
                await task
            except RuntimeError:
                crashed = True
            assert crashed
            assert disp.run_state_for(room_id) == dispatcher.RunState.IDLE
            assert ROOM_MANAGER.is_thinking(room_id) is False

        asyncio.run(_run_graph_test(FakeEngine(), _gate_adapter_two_phase(), _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_park_stays_paused_until_decision():
    """(A5 over-correction guard) The crash reset must only fire on FRAME EXIT. A parked
    run is an AWAIT inside the loop, not an exit: while the gate is open the state must
    STAY PAUSED_AT_GATE (cancel case-a semantics depend on it), and the normal
    decision-resumed run still ends IDLE/done."""
    room_id = "room-park-stable"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))
            task = asyncio.create_task(disp.run_turn(room_id))
            assert await _poll_until(
                lambda: disp.run_state_for(room_id), dispatcher.RunState.PAUSED_AT_GATE
            )
            # Hold the gate open across several scheduler turns: a finally that reset on
            # park (not exit) would flip this to IDLE within milliseconds.
            for _ in range(10):
                await asyncio.sleep(0.05)
                assert disp.run_state_for(room_id) == dispatcher.RunState.PAUSED_AT_GATE
            # NEW-4/A6: echo the generated uuid approval id from the emitted payload.
            approval_id = next(p["approval_id"] for _, et, p in events if et == "pending_approval")
            disp.set_room_decision(room_id, {"action": "approve", "approval_id": approval_id})
            await task
            assert disp.run_state_for(room_id) == dispatcher.RunState.IDLE
            cfg = disp.config_for(room_id)
            st = await disp.graph.ainvoke(None, config=cfg)
            assert st.get("done") is True

        asyncio.run(_run_graph_test(FakeEngine(), _gate_adapter_two_phase(), _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


# --------------------------------------------------------------------------- #
# H2a: harness_state run-lifecycle emissions (started/queued/complete/failed).
# gate_resolved/canceled/reaped emissions are H2b -- covered in the H2b section below.
# --------------------------------------------------------------------------- #


def _hs(events: list[tuple[str, str, Any]], room_id: str) -> list[tuple[int, str]]:
    """The (turn_seq, state) pairs of every harness_state frame for room_id, in order."""
    return [
        (p["turn_seq"], p["state"])
        for rid, et, p in events
        if et == "harness_state" and rid == room_id
    ]


class BoomBoundModel(FakeBoundModel):
    """Bound model whose async call always raises (simulates a provider failure)."""

    async def ainvoke(self, messages: list[dict[str, Any]]) -> FakeResponse:
        raise RuntimeError("provider down")


class BoomAdapter(FakeAdapter):
    """Adapter whose bound model raises inside llm_node (records a State error)."""

    def bind_tools(self, tools: list[Any]) -> BoomBoundModel:
        return BoomBoundModel(self)


def test_harness_state_started_and_complete_share_seq():
    """H2a: a plain narration-only run emits started then complete, SAME turn_seq,
    exactly one of each (red-on-revert guard for the emission sites)."""
    room_id = "room-hs-basic"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))
            await disp.run_turn(room_id)

            frames = _hs(events, room_id)
            assert frames == [(1, "started"), (1, "complete")]
            # started precedes complete in the emitter order.
            kinds = [et for _, et, _ in events]
            hs_indices = [i for i, k in enumerate(kinds) if k == "harness_state"]
            assert len(hs_indices) == 2

        asyncio.run(
            _run_graph_test(FakeEngine(), FakeAdapter(content="The torch flickers on the wall."), _body)
        )
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_harness_state_queued_on_busy_room_carries_drain_seq():
    """H2a (OQ4): run_turn on a busy room emits harness_state(queued) instead of silence.
    turn_seq semantics: the queued frame carries the seq the DRAINED run WILL get
    (current counter + 1, the value _run_until_complete assigns at run start) -- asserted
    here by pairing it with the drained run's started frame."""
    room_id = "room-hs-queued"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))
            first = asyncio.create_task(disp.run_turn(room_id))
            assert await _poll_until(lambda: disp.run_state_for(room_id), dispatcher.RunState.RUNNING)
            # The room is busy: this call queues the trigger and returns at once.
            second = asyncio.create_task(disp.run_turn(room_id))
            await second
            queued = [p for _, et, p in events if et == "harness_state" and p["state"] == "queued"]
            assert len(queued) == 1
            assert queued[0]["turn_seq"] == disp.turn_seq_for(room_id) + 1
            await first  # the first run drains the queue: a second full run follows.
            frames = _hs(events, room_id)
            # queued fires MID-RUN (while run 1 is still going), so run 1's complete
            # follows it; the drained run then gets its own started/complete pair.
            assert frames == [
                (1, "started"),
                (2, "queued"),
                (1, "complete"),
                (2, "started"),
                (2, "complete"),
            ]

        asyncio.run(_run_graph_test(FakeEngine(), SlowAdapter(content="Slow turn."), _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_harness_state_failed_on_recorded_state_error():
    """H2a: a provider failure recorded as a TOP-LEVEL State error (DEF-3 shape) makes
    the run FAIL even though the graph exits normally -- the terminal frame is
    harness_state(failed), INSTEAD of complete, with the run's started turn_seq."""
    room_id = "room-hs-llm-fail"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))
            await disp.run_turn(room_id)

            frames = _hs(events, room_id)
            assert frames == [(1, "started"), (1, "failed")]
            assert disp.run_state_for(room_id) == dispatcher.RunState.IDLE

        asyncio.run(_run_graph_test(FakeEngine(), BoomAdapter(content=""), _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_harness_state_failed_on_recursion_cap(monkeypatch) -> None:
    """H2a: the recursion-cap hard stop emits harness_state(failed) (same turn_seq as
    the run's started) alongside the HARD_STOP narration -- no complete frame."""
    import langgraph._internal._config as _lg_config

    monkeypatch.setattr(
        _lg_config, "DEFAULT_RECURSION_LIMIT", _lg_config._DefaultRecursionLimit(12)
    )

    room_id = "room-hs-recursion"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))
            await disp.run_turn(room_id)

            frames = _hs(events, room_id)
            assert frames == [(1, "started"), (1, "failed")]
            assert disp.run_state_for(room_id) == dispatcher.RunState.IDLE

        # Same auto-tool loop as test_recursion_cap_is_observable: rides the cap.
        adapter = FakeAdapter(
            content="",
            tool_calls=[{"name": "dice.roll", "args": {"expression": "2d6"}}],
        )
        asyncio.run(_run_graph_test(FakeEngine(), adapter, _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_harness_state_failed_on_exception_with_a5_guard_intact():
    """H2a + A5: an exception escaping the gate loop emits exactly ONE harness_state
    (failed) -- no complete -- and the A5 reset still returns the run to IDLE (the
    guarded emit must not weaken the try/finally guard)."""
    room_id = "room-hs-crash"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))

            async def _boom(_room_id: str) -> dict[str, Any]:
                await asyncio.sleep(0.01)
                raise RuntimeError("wait_for_decision exploded")

            disp._wait_for_decision = _boom  # type: ignore[method-assign]
            task = asyncio.create_task(disp.run_turn(room_id))
            assert await _poll_until(
                lambda: disp.run_state_for(room_id), dispatcher.RunState.PAUSED_AT_GATE
            )
            crashed = False
            try:
                await task
            except RuntimeError:
                crashed = True
            assert crashed
            # A5 guard intact: the stale PAUSED_AT_GATE is reset on the abnormal exit.
            assert disp.run_state_for(room_id) == dispatcher.RunState.IDLE
            # Exactly ONE terminal harness_state frame (failed); started preceded it.
            frames = _hs(events, room_id)
            assert frames == [(1, "started"), (1, "failed")]
            assert ROOM_MANAGER.is_thinking(room_id) is False

        asyncio.run(_run_graph_test(FakeEngine(), _gate_adapter_two_phase(), _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


# --------------------------------------------------------------------------- #
# W-ERRFRAME: the Error frame companion of harness_state(failed).
# Each of the three turn-failure paths emits EXACTLY ONE internal "turn_error"
# event (bridge-mapped to the room-wide Error wire frame) together with its
# harness_state(failed), in the documented order (failed FIRST, turn_error second).
# Exactly-once pin: the per-path tests below each assert count == 1 for BOTH frames.
# --------------------------------------------------------------------------- #


def _te(events: list[tuple[str, str, Any]], room_id: str) -> list[Any]:
    """The payloads of every turn_error (Error-frame) event for room_id, in order."""
    return [p for rid, et, p in events if et == "turn_error" and rid == room_id]


def _assert_companion_pair(
    events: list[tuple[str, str, Any]], room_id: str, seq: int, message: str
) -> None:
    """Pin the W-ERRFRAME contract for ONE failed run: exactly ONE harness_state
    (failed) with the run's seq and EXACTLY ONE turn_error carrying the message,
    in the documented order (harness_state(failed) FIRST, turn_error second)."""
    failed = [
        p for rid, et, p in events
        if et == "harness_state" and rid == room_id and p["state"] == "failed"
    ]
    errors = _te(events, room_id)
    assert len(failed) == 1, "exactly one harness_state(failed) per failed run"
    assert len(errors) == 1, "exactly one Error frame per failed run (never two)"
    assert failed[0]["turn_seq"] == seq
    assert errors[0]["message"] == message
    # Documented ordering: harness_state(failed) precedes the companion Error frame.
    hs_idx = next(
        i for i, (r, et, p) in enumerate(events)
        if et == "harness_state" and r == room_id and p["state"] == "failed"
    )
    te_idx = next(i for i, (rid2, et, _) in enumerate(events) if et == "turn_error" and rid2 == room_id)
    assert hs_idx < te_idx


def test_w_errframe_recorded_error_emits_companion_pair():
    """W-ERRFRAME path (1): a recorded State error emits harness_state(failed) PLUS one
    Error frame carrying "turn failed: {stage}: {message}" from the recorded DEF-3 shape."""
    room_id = "room-wef-llm-fail"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))
            await disp.run_turn(room_id)

            _assert_companion_pair(
                events, room_id, 1, "turn failed: llm_node: provider down"
            )
            assert disp.run_state_for(room_id) == dispatcher.RunState.IDLE

        asyncio.run(_run_graph_test(FakeEngine(), BoomAdapter(content=""), _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_w_errframe_recursion_cap_emits_companion_pair(monkeypatch) -> None:
    """W-ERRFRAME path (2): the recursion-cap hard stop emits harness_state(failed) PLUS
    one Error frame with the recursion-cap wording -- alongside, NOT instead of, the
    HARD_STOP narration (additive, not a replacement)."""
    import langgraph._internal._config as _lg_config

    monkeypatch.setattr(
        _lg_config, "DEFAULT_RECURSION_LIMIT", _lg_config._DefaultRecursionLimit(12)
    )

    room_id = "room-wef-recursion"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))
            await disp.run_turn(room_id)

            _assert_companion_pair(
                events, room_id, 1, "turn failed: recursion cap exceeded (hard stop)"
            )
            # The HARD_STOP narration still fires (the Error frame does not replace it).
            assert [
                e for e in events
                if e[1] == "narration" and e[2] == {"text": dispatcher.HARD_STOP_TEXT}
            ]
            assert disp.run_state_for(room_id) == dispatcher.RunState.IDLE

        adapter = FakeAdapter(
            content="",
            tool_calls=[{"name": "dice.roll", "args": {"expression": "2d6"}}],
        )
        asyncio.run(_run_graph_test(FakeEngine(), adapter, _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_w_errframe_dispatcher_exception_emits_companion_pair():
    """W-ERRFRAME path (3): an exception escaping the gate loop emits harness_state
    (failed) PLUS one Error frame carrying the escapee's str -- exactly once (the A5
    finally fires once per exit and the terminal paths never reach it)."""
    room_id = "room-wef-crash"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))

            async def _boom(_room_id: str) -> dict[str, Any]:
                await asyncio.sleep(0.01)
                raise RuntimeError("wait_for_decision exploded")

            disp._wait_for_decision = _boom  # type: ignore[method-assign]
            task = asyncio.create_task(disp.run_turn(room_id))
            assert await _poll_until(
                lambda: disp.run_state_for(room_id), dispatcher.RunState.PAUSED_AT_GATE
            )
            crashed = False
            try:
                await task
            except RuntimeError:
                crashed = True
            assert crashed
            _assert_companion_pair(
                events, room_id, 1, "turn failed: wait_for_decision exploded"
            )
            assert disp.run_state_for(room_id) == dispatcher.RunState.IDLE

        asyncio.run(_run_graph_test(FakeEngine(), _gate_adapter_two_phase(), _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_w_errframe_guarded_emitter_does_not_crash_failed_run():
    """W-ERRFRAME guard: an emitter that raises ON THE Error EMIT (closed/unknown-room
    class of failure) must NOT crash the failure reporting itself -- the failed run
    still completes, still lands IDLE, and the companion Error emission was attempted.
    Scoped to the turn_error emit: other emit paths keep their existing guard posture
    (unchanged by this unit)."""
    room_id = "room-wef-guard"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            seen: list[tuple[str, str, Any]] = []

            def _hostile(rid: str, et: str, p: Any) -> None:
                seen.append((rid, et, p))
                if et == "turn_error":
                    raise RuntimeError("sink exploded")

            disp.register_emitter(_hostile)
            await disp.run_turn(room_id)  # must NOT raise despite the hostile Error emit
            # The companion Error emission was attempted (and its raise swallowed).
            assert "turn_error" in [et for _, et, _ in seen]
            # The harness_state(failed) lifecycle frame still went through.
            failed = [
                p for _, et, p in seen
                if et == "harness_state" and p["state"] == "failed"
            ]
            assert len(failed) == 1
            assert disp.run_state_for(room_id) == dispatcher.RunState.IDLE

        asyncio.run(_run_graph_test(FakeEngine(), BoomAdapter(content=""), _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_w_errframe_drained_cancel_emits_neither_failed_nor_error():
    """W-ERRFRAME negative pin: the GraphDrained cancel path (case-b cooperative drain)
    emits NEITHER harness_state(failed) NOR an Error frame -- a drain is not a failure."""
    room_id = "room-wef-drain"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))
            state = _base_state(room_id=room_id, session_id="session-1", phase="ACTIVE", done=False)
            task = asyncio.create_task(disp._run_until_complete(room_id, state))
            await asyncio.sleep(0.05)
            disp.control_for(room_id).request_drain("cancel")
            await task
            states = [p["state"] for _, et, p in events if et == "harness_state"]
            assert "failed" not in states
            assert _te(events, room_id) == []
            assert disp.run_state_for(room_id) == dispatcher.RunState.IDLE

        asyncio.run(_run_graph_test(FakeEngine(), SlowAdapter(content="Slow turn."), _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


# --------------------------------------------------------------------------- #
# H2b: harness_state gate_resolved/canceled/reaped emissions + idle-cancel silence.
# gate_resolved rides the control-plane event (payload {"turn_seq": seq}); the bridge
# emit arm turns it into the room-wide HarnessState frame (bridge tests cover that hop).
# --------------------------------------------------------------------------- #


def test_h2b_gate_resolved_carries_run_seq_at_both_sites():
    """H2b: a gate-paused run resolved by a DM decision emits gate_resolved with the
    parked run's seq -- at the decision choke point AND at run_turn's defensive finally
    (both sites carry the SAME seq, the one the started frame carries)."""
    room_id = "room-h2b-gate-seq"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))
            task = asyncio.create_task(disp.run_turn(room_id))
            assert await _poll_until(
                lambda: disp.run_state_for(room_id), dispatcher.RunState.PAUSED_AT_GATE
            )
            approval_id = next(p["approval_id"] for _, et, p in events if et == "pending_approval")
            disp.set_room_decision(room_id, {"action": "approve", "approval_id": approval_id})
            await task

            started = next(p for rid, et, p in events if et == "harness_state" and p["state"] == "started")
            closes = [p for _, et, p in events if et == "gate_resolved"]
            # The decision choke point fired (plus the defensive finally close), and BOTH
            # carry the run's seq -- exactly the value the started frame carries.
            assert closes == [{"turn_seq": started["turn_seq"]}, {"turn_seq": started["turn_seq"]}]

        asyncio.run(_run_graph_test(FakeEngine(), _gate_adapter_two_phase(), _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_h2b_gate_resolved_finally_carries_abandoned_run_seq():
    """H2b (finally-site seq semantics, abandoned/parked exit): a run that CRASHES while
    parked at the gate still emits gate_resolved from run_turn's finally carrying the
    seq of the run that just died -- _turn_seqs survives the A5 reset by design."""
    room_id = "room-h2b-abandoned"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))

            async def _boom(_room_id: str) -> dict[str, Any]:
                await asyncio.sleep(0.01)
                raise RuntimeError("wait_for_decision exploded")

            disp._wait_for_decision = _boom  # type: ignore[method-assign]
            task = asyncio.create_task(disp.run_turn(room_id))
            assert await _poll_until(
                lambda: disp.run_state_for(room_id), dispatcher.RunState.PAUSED_AT_GATE
            )
            crashed = False
            try:
                await task
            except RuntimeError:
                crashed = True
            assert crashed

            closes = [p for _, et, p in events if et == "gate_resolved"]
            # Abandoned exit: ONLY the defensive finally close fires (the decision choke
            # point never ran), labelled with the parked run's seq.
            assert closes == [{"turn_seq": 1}]

        asyncio.run(_run_graph_test(FakeEngine(), _gate_adapter_two_phase(), _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_h2b_cancel_at_gate_emits_canceled_and_keeps_turn_complete():
    """H2b: canceling a gate-paused mid-run turn emits EXACTLY ONE harness_state(canceled)
    with the canceled run's seq, and the existing behavior is unchanged: the rule-0
    resumed run STILL emits its turn_complete Event. (Probe-verified: the resumed run also
    still reaches the H2a terminal site, so a harness_state(complete) follows -- that is
    the H2a terminal-site's cancel-blindness, deliberately NOT fixed here.)"""
    room_id = "room-h2b-cancel-gate"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))
            task = asyncio.create_task(disp.run_turn(room_id))
            assert await _poll_until(
                lambda: disp.run_state_for(room_id), dispatcher.RunState.PAUSED_AT_GATE
            )
            await disp.on_cancel(room_id)
            await task

            canceled = [
                p for rid, et, p in events
                if et == "harness_state" and p["state"] == "canceled"
            ]
            # exactly ONE canceled frame, carrying the canceled run's seq
            assert [p["turn_seq"] for p in canceled] == [1]
            # Existing behavior unchanged (surprise-1): the resumed rule-0 run still
            # completes and emits the turn_complete Event frame.
            assert [p for _, et, p in events if et == "event" and p == {"kind": "turn_complete"}]
            # canceled precedes the resumed run's frames (emitted before the waiter resolves).
            canceled_idx = next(
                i for i, (_, et, p) in enumerate(events)
                if et == "harness_state" and p["state"] == "canceled"
            )
            first_close = next(i for i, (_, et, _) in enumerate(events) if et == "gate_resolved")
            assert canceled_idx < first_close

        asyncio.run(_run_graph_test(FakeEngine(), _gate_adapter_two_phase(), _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_h2b_idle_cancel_emits_no_harness_state():
    """H2b/OQ4: an IDLE room's cancel emits NOTHING room-wide at the dispatcher seam
    (there is no run to label; the bridge acks the canceller sender-scoped instead)."""
    room_id = "room-h2b-idle-cancel"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))
            outcome = await disp.on_cancel(room_id)
            assert outcome.case is dispatcher.RunState.IDLE
            assert events == []  # total silence: no harness_state, nothing at all

        asyncio.run(_run_graph_test(FakeEngine(), FakeAdapter(content="x"), _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_h2b_reaper_emits_reaped_with_run_seq():
    """H2b: a reaper timeout on a parked gate emits EXACTLY ONE harness_state(reaped)
    carrying the parked run's seq, BEFORE the auto-decline resumes the run (so the frame
    precedes the decision choke point's gate_resolved). (H4 now adds the slow-DM narration
    AFTER this frame -- covered by test_h4_reaper_narrates_the_slow_dm_line; the "timed out"
    guard below stays valid: the narration text is the doc's slow-DM line, not "timed out".)"""
    room_id = "room-h2b-reaped"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))
            disp._reaper_timeout = 0.05
            task = asyncio.create_task(disp.run_turn(room_id))
            assert await _poll_until(
                lambda: disp.run_state_for(room_id), dispatcher.RunState.PAUSED_AT_GATE
            )
            await task  # reaper auto-declines; the run then resumes and completes

            reaped = [
                p for rid, et, p in events
                if et == "harness_state" and p["state"] == "reaped"
            ]
            # exactly ONE reaped frame, carrying the parked run's seq
            assert [p["turn_seq"] for p in reaped] == [1]
            kinds = [et for _, et, _ in events]
            reaped_idx = next(
                i for i, (_, et, p) in enumerate(events)
                if et == "harness_state" and p["state"] == "reaped"
            )
            first_close = kinds.index("gate_resolved")
            assert reaped_idx < first_close  # reaped precedes the auto-decline's gate close
            assert not any(et == "narration" and "timed out" in str(p) for _, et, p in events)

        asyncio.run(_run_graph_test(FakeEngine(), _gate_adapter_two_phase(), _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


# --------------------------------------------------------------------------- #
# H4: reaper narration line (request-lifecycle.md section 12: the reaper
# "auto-decline[s] the gated tool with a narrated 'the DM is slow to respond;
# nothing happens'"). Ruling surprise-2: THE DOC IS RIGHT, FIX THE CODE.
# --------------------------------------------------------------------------- #


def test_h4_reaper_narrates_the_slow_dm_line():
    """H4: a reaper timeout emits EXACTLY ONE narration frame carrying the promised
    slow-DM line, plus the (kept) harness_state(reaped) frame, in the order
    reaped THEN narration (the lifecycle fact first, then the words). The
    auto-decline decision dict itself is unchanged: {"action": "decline",
    "approval_id": None}."""
    room_id = "room-h4-reaper-narration"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))
            disp._reaper_timeout = 0.05
            task = asyncio.create_task(disp.run_turn(room_id))
            assert await _poll_until(
                lambda: disp.run_state_for(room_id), dispatcher.RunState.PAUSED_AT_GATE
            )
            await task  # reaper auto-declines; the run then resumes and completes

            # EXACTLY ONE narration frame with the promised text (any other
            # narration the resumed run may produce is out of H4's scope).
            narrations = [
                (rid, p) for rid, et, p in events
                if et == "narration" and p == {"text": dispatcher.REAPER_NARRATION_TEXT}
            ]
            assert len(narrations) == 1
            # Exactly ONE harness_state(reaped) (H2b contract kept).
            reaped_idx = [
                i for i, (_, et, p) in enumerate(events)
                if et == "harness_state" and p["state"] == "reaped"
            ]
            assert len(reaped_idx) == 1
            narration_idx = [
                i for i, (_, et, p) in enumerate(events)
                if et == "narration" and p == {"text": dispatcher.REAPER_NARRATION_TEXT}
            ]
            assert len(narration_idx) == 1
            # Emission order: harness_state(reaped) BEFORE the narration frame.
            assert reaped_idx[0] < narration_idx[0]

        asyncio.run(_run_graph_test(FakeEngine(), _gate_adapter_two_phase(), _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_h4_reaper_auto_decline_dict_unchanged():
    """H4: the reaper's returned decision is STILL the auto-decline dict
    {"action": "decline", "approval_id": None} -- the narration is an extra
    OBSERVABLE frame, not a change of the resume payload."""
    room_id = "room-h4-decline-dict"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))
            disp._reaper_timeout = 0.05
            future = asyncio.get_event_loop().create_future()
            disp._decision_waiters[room_id] = future
            decision = await disp._wait_for_decision(room_id)
            assert decision == {"action": "decline", "approval_id": None}

        asyncio.run(_run_graph_test(FakeEngine(), FakeAdapter(content="x"), _body))
    finally:
        ROOM_MANAGER.close_room(room_id)

# --------------------------------------------------------------------------- #
# H3 (OQ1 robust option): held-approval memory for the join/resume snapshot.
# The dispatcher remembers the pending_approval payloads while a run is
# PAUSED_AT_GATE and clears them at EVERY gate-resolution site (post-decision,
# run_turn finally, reaper, cancel) so a stale list can never be re-emitted.
# --------------------------------------------------------------------------- #


def test_h3_held_approvals_remembered_while_parked_and_cleared_on_decision():
    """While parked, held_approvals_for returns EXACTLY the pending_approval
    payloads the gate-open site emitted (same dicts); once the DM decision
    resolves the gate, the memory is cleared (no stale list survives)."""
    room_id = "room-h3-held"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            events: list[tuple[str, str, Any]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))
            task = asyncio.create_task(disp.run_turn(room_id))
            assert await _poll_until(
                lambda: disp.run_state_for(room_id), dispatcher.RunState.PAUSED_AT_GATE
            )
            emitted = [p for rid, et, p in events if et == "pending_approval"]
            assert len(emitted) == 1
            # The snapshot source IS the live payload, verbatim.
            assert disp.held_approvals_for(room_id) == emitted
            # The accessor returns COPIES: mutating them cannot poison dispatcher memory.
            disp.held_approvals_for(room_id)[0]["tool"] = "tampered"
            assert disp.held_approvals_for(room_id) == emitted
            disp.set_room_decision(room_id, {"action": "approve", "approval_id": emitted[0]["approval_id"]})
            await task
            # Post-decision path cleared the memory.
            assert disp.held_approvals_for(room_id) == []

        asyncio.run(_run_graph_test(FakeEngine(), _gate_adapter_two_phase(), _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_h3_held_approvals_cleared_on_cancel():
    """on_cancel resolves the gate (decline), so the held-approval memory must be
    empty as soon as on_cancel returns -- before the parked run even resumes."""
    room_id = "room-h3-cancel"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            task = asyncio.create_task(disp.run_turn(room_id))
            assert await _poll_until(
                lambda: disp.run_state_for(room_id), dispatcher.RunState.PAUSED_AT_GATE
            )
            assert disp.held_approvals_for(room_id)  # parked: the memory exists
            await disp.on_cancel(room_id)
            # Cleared AT cancel resolution, synchronously with on_cancel's return.
            assert disp.held_approvals_for(room_id) == []
            await task
            assert disp.held_approvals_for(room_id) == []

        asyncio.run(_run_graph_test(FakeEngine(), _gate_adapter_two_phase(), _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_h3_held_approvals_cleared_on_reaper():
    """The reaper auto-decline resolves the gate; after it fires the memory is gone."""
    room_id = "room-h3-reaper"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            disp._reaper_timeout = 0.05
            task = asyncio.create_task(disp.run_turn(room_id))
            assert await _poll_until(
                lambda: disp.run_state_for(room_id), dispatcher.RunState.PAUSED_AT_GATE
            )
            assert disp.held_approvals_for(room_id)
            await task  # reaper declines, the run resumes and completes
            assert disp.held_approvals_for(room_id) == []

        asyncio.run(_run_graph_test(FakeEngine(), _gate_adapter_two_phase(), _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_h3_held_approvals_cleared_on_abnormal_exit():
    """An exception escaping the gate loop (A5 crash class) leaves the run via
    run_turn's finally, which closes the gate -- the held-approval memory must be
    cleared in lockstep, or a later snapshot would re-emit approvals of a dead run.
    RED before the finally-site clear lands."""
    room_id = "room-h3-crash"
    _active_room(room_id)
    try:
        async def _body(disp: HarnessDispatcher) -> None:
            async def _boom(_room_id: str) -> dict[str, Any]:
                await asyncio.sleep(0.01)  # let the PAUSED_AT_GATE park become observable
                raise RuntimeError("wait_for_decision exploded")

            disp._wait_for_decision = _boom  # type: ignore[method-assign]
            task = asyncio.create_task(disp.run_turn(room_id))
            assert await _poll_until(
                lambda: disp.run_state_for(room_id), dispatcher.RunState.PAUSED_AT_GATE
            )
            assert disp.held_approvals_for(room_id)  # the gate-open site stored the payloads
            try:
                await task
            except RuntimeError:
                pass  # the exception still escapes (A5 contract); the state resets
            # run_turn's finally cleared the gate AND the held-approval memory.
            assert disp.run_state_for(room_id) == dispatcher.RunState.IDLE
            assert disp.held_approvals_for(room_id) == []

        asyncio.run(_run_graph_test(FakeEngine(), _gate_adapter_two_phase(), _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_h3_held_approvals_for_unknown_room_is_empty():
    """A room the dispatcher has never run reads an empty list (the snapshot is a
    no-op for the common case)."""
    disp = HarnessDispatcher(None, FakeAdapter(content="x"), FakeTiers(), None, ROOM_MANAGER)
    assert disp.held_approvals_for("room-never-run") == []


# --------------------------------------------------------------------------- #
# Gap 4: recent_events seed in _fresh_state (event-log tail -> DM-relevant
# entries, mapped to {seq, kind, payload}, capped at the last 20; never crashes).
# --------------------------------------------------------------------------- #


def test_fresh_state_seeds_recent_events_from_event_log_tail(monkeypatch) -> None:
    """(Gap 4) _fresh_state seeds recent_events from the event-log tail: only
    DM-relevant kinds survive (an irrelevant room_closed entry is dropped),
    entries map to plain {seq, kind, payload} dicts, and the result is capped
    at the LAST 20 entries (mirrors the assemble_context [-20:] trim)."""
    room_id = "room-recent-events"
    _active_room(room_id)
    try:
        # 22 relevant events (kinds drawn from the DM-relevant set) plus 3
        # irrelevant room_closed entries: the filter must drop the irrelevant
        # ones and the [-20:] cap must trim 22 relevant entries down to 20.
        relevant_kinds = sorted(HarnessDispatcher._RECENT_EVENT_KINDS)
        events: list[Any] = []
        for i in range(1, 23):
            events.append(
                SimpleNamespace(
                    seq=i, ts="", room_id=room_id,
                    kind=relevant_kinds[i % len(relevant_kinds)], payload={"i": i},
                )
            )
        for j, seq in enumerate((100, 101, 102), start=1):
            events.append(
                SimpleNamespace(seq=seq, ts="", room_id=room_id, kind="room_closed", payload={"j": j})
            )
        monkeypatch.setattr(ROOM_MANAGER, "replay_events", lambda _rid: list(events))

        disp = HarnessDispatcher(None, FakeAdapter(content="x"), FakeTiers(), None, ROOM_MANAGER)
        seeded = disp._fresh_state(room_id)["recent_events"]

        # Only DM-relevant kinds survive; the room_closed entries are dropped.
        assert all(e["kind"] in HarnessDispatcher._RECENT_EVENT_KINDS for e in seeded)
        assert all(e["kind"] != "room_closed" for e in seeded)
        # Capped at the LAST 20 relevant entries (seqs 3..22 of the 22 relevant).
        assert len(seeded) == 20
        assert [e["seq"] for e in seeded] == list(range(3, 23))
        # Plain dicts with exactly {seq, kind, payload}; payload mapped verbatim.
        assert all(set(e) == {"seq", "kind", "payload"} for e in seeded)
        assert all(e["payload"] == {"i": e["seq"]} for e in seeded)
    finally:
        ROOM_MANAGER.close_room(room_id)


def test_fresh_state_recent_events_seed_degrades_to_empty(monkeypatch) -> None:
    """(Gap 4) The seed never crashes the run: a storeless replay ([]) and a
    raising replay both degrade to an empty recent_events seed."""
    room_id = "room-recent-events-degrade"
    _active_room(room_id)
    try:
        disp = HarnessDispatcher(None, FakeAdapter(content="x"), FakeTiers(), None, ROOM_MANAGER)

        # Storeless manager: replay_events returns [] -> the seed is [].
        monkeypatch.setattr(ROOM_MANAGER, "replay_events", lambda _rid: [])
        assert disp._fresh_state(room_id)["recent_events"] == []

        # Raising replay: the exception is swallowed and the seed degrades to [].
        def _boom(_rid: str) -> list[Any]:
            raise RuntimeError("event store exploded")

        monkeypatch.setattr(ROOM_MANAGER, "replay_events", _boom)
        assert disp._fresh_state(room_id)["recent_events"] == []
    finally:
        ROOM_MANAGER.close_room(room_id)
