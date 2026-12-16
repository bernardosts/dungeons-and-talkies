"""Unit/integration tests for backend/harness/turn_graph.py (Unit 4-4).

These tests exercise the turn graph WITHOUT importing the engine, wire layer,
game logic, or any application source. Every external behavior is supplied by
fakes wired through turn_graph.set_dependencies(), so the tests only depend on
stdlib and langgraph.

Constraints honored here:
  * ASCII-only source (verified with grep -qP '[^\\x00-\\xFF]').
  * Imports limited to stdlib + langgraph (asyncio, pytest, langgraph.errors,
    langgraph.types, backend.harness.tiers).
  * No pytest-asyncio: each async test is driven with asyncio.run(...).
  * Modern type syntax throughout.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from collections.abc import Mapping
from typing import Any

import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.errors import GraphInterrupt
from langgraph.types import Interrupt

from backend.harness import turn_graph as tg
from backend.harness.tiers import Tier

# --------------------------------------------------------------------------- #
# Fakes and dependency wiring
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
    await. A double with only an ``async def invoke`` would mask the await-the-
    sync-call defect (see tests/test_turn_graph_built_contract.py).

    ``raise_on_invoke`` lets a test simulate an adapter/model failure.
    """

    def __init__(self, adapter: FakeAdapter) -> None:
        self._adapter = adapter

    def invoke(self, messages: list[dict[str, Any]]) -> FakeResponse:
        # Recording seam (E2E-U4 Q6.1): capture the messages of every invoke on the
        # adapter so tests can inspect what each LLM pass actually saw. The adapter
        # lives longer than any one bound model (bind_tools returns a fresh model per
        # pass), so the record lives there. Additive: defaults keep every existing
        # test's behavior untouched.
        self._adapter.calls.append([dict(message) for message in messages])
        self._adapter._invoke_count += 1
        if self._adapter.raise_on_invoke:
            raise RuntimeError("model boom")
        tool_calls = self._adapter.tool_calls
        if self._adapter.once and self._adapter._invoke_count > 1:
            tool_calls = []  # stateful double: tool_call once, narration-only after
        return FakeResponse(content=self._adapter.content, tool_calls=tool_calls)

    async def ainvoke(self, messages: list[dict[str, Any]]) -> FakeResponse:
        return self.invoke(messages)


class FakeAdapter:
    """Stand-in for the LLM adapter: bind_tools, extract_content, optional failure."""

    def __init__(
        self,
        content: str = "",
        tool_calls: list[dict[str, Any]] | None = None,
        raise_on_invoke: bool = False,
        once: bool = False,
    ) -> None:
        self.content = content
        self.tool_calls = list(tool_calls) if tool_calls is not None else []
        self.raise_on_invoke = raise_on_invoke
        # Recording seam (E2E-U4 Q6.1): messages captured per invoke (the re-break
        # detector -- the suite was blind to the messages argument before).
        self.calls: list[list[dict[str, Any]]] = []
        self._invoke_count = 0
        # once=True makes this adapter a stateful double: the tool_calls fire on the
        # FIRST invoke only; every later invoke is narration-only (closes the loop).
        self.once = once

    def bind_tools(self, tools: list[Any]) -> FakeBoundModel:
        return FakeBoundModel(self)

    def extract_content(self, response: FakeResponse) -> str:
        return response.content


class FakeEngine:
    """Stand-in for the engine: async call_tool plus roster/encounter lookups.

    Matches the REAL EngineClient surface for the methods assemble_context uses:
    call_tool + character_list + active_encounter (the typed encounter seam that
    resolves the session's encounter pointer internally).
    """

    def __init__(self, raise_on_call: bool = False) -> None:
        self.call_log: list[tuple[str, dict[str, Any]]] = []
        self.raise_on_call = raise_on_call

    async def call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if self.raise_on_call:
            raise RuntimeError("engine boom")
        self.call_log.append((name, args))
        return {"success": True, "tool": name, "called_with": args}

    def character_list(self, session_id: str) -> list[dict[str, Any]]:
        return [{"name": "Hero", "hp_current": 10}]

    def active_encounter(self, session_id: str) -> dict | None:
        return {"status": "active", "participants": [{"id": "pc-1"}]}


class FakeTiers:
    """Delegates tier resolution to the real get_tier (permitted import)."""

    def get_tier(self, name: str, args: Mapping[str, Any]) -> Tier:
        from backend.harness.tiers import get_tier

        return get_tier(name, dict(args))


def _deps(engine: FakeEngine, adapter: FakeAdapter) -> dict[str, object]:
    return {
        "engine": engine,
        "adapter": adapter,
        "tiers": FakeTiers(),
        "checkpoint": None,
        "tools": [],
    }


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
    return {
        "approval_id": approval_id,
        "tool": "character.create",
        "args": {"session_id": "s-1", "name": "Gnome"},
        "summary": 'character.create: {"session_id": "s-1", "name": "Gnome"}',
        "tier": "gated",
    }


def _build_graph(deps: dict[str, object]):
    """Build and compile the turn graph (no checkpointer)."""
    tg.set_dependencies(deps)
    return tg.build_graph(deps)


async def _run_resume_flow(
    deps: dict[str, object],
    cfg: dict[str, Any],
    approve: bool,
) -> dict[str, Any]:
    """Drive a full gate-hold + resume in ONE async context (keeps the saver live).

    The approval-gate resume path (aupdate_state + ainvoke) needs a live
    checkpointer, so this wires a temp SQLite saver into deps and runs the whole
    hold -> aupdate_state -> ainvoke sequence inside a single event loop.
    Returns the resumed state.
    """
    db = os.path.join(tempfile.gettempdir(), "dnt_resume_test.db")
    if os.path.exists(db):
        os.remove(db)

    async with AsyncSqliteSaver.from_conn_string(db) as saver:
        await saver.setup()
        deps["checkpoint"] = saver
        graph = _build_graph(deps)

        result = await graph.ainvoke(_base_state(), cfg)
        interrupts = result.get("__interrupt__") or []
        assert len(interrupts) == 1
        assert deps["engine"].call_log == []  # held, not committed yet

        # NEW-4/A6: echo the GENERATED approval_id (ids are now uuid-unique, so
        # the old hardcoded "approval-1" no longer matches).
        held_id = interrupts[0].value["approvals"][0]["approval_id"]
        action = "approve" if approve else "decline"
        await graph.aupdate_state(
            cfg,
            {"__interrupt__": True, "dm_decision": {"action": action, "approval_id": held_id}},
            as_node="await_dm_decision",
        )
        return await graph.ainvoke(None, cfg)


# --------------------------------------------------------------------------- #
# 1. build_graph_compiles
# --------------------------------------------------------------------------- #


def test_build_graph_compiles() -> None:
    """build_graph compiles and a plain narration-only turn completes (done True)."""
    engine = FakeEngine()
    adapter = FakeAdapter(content="The torch flickers.")
    graph = _build_graph(_deps(engine, adapter))
    result = asyncio.run(graph.ainvoke(_base_state()))
    assert result["done"] is True
    assert result["narration"] == ["The torch flickers."]
    assert engine.call_log == []  # no tool calls -> engine never invoked


# --------------------------------------------------------------------------- #
# 2-4. assemble_context variants
# --------------------------------------------------------------------------- #


def test_assemble_context_refreshes_roster_and_encounter() -> None:
    """With a session_id, both roster and encounter refresh from the engine.

    The typed active_encounter seam resolves the session's encounter pointer
    internally, so context["encounter"] is the engine's live view (not the seed).
    A healthy engine must leave context["error"] empty.
    """
    engine = FakeEngine()
    tg.set_dependencies(_deps(engine, FakeAdapter(content="n")))
    result = tg.assemble_context(_base_state(session_id="session-1", context={}, roster=[], encounter=None))
    assert result["context"]["roster"] == [{"name": "Hero", "hp_current": 10}]
    assert result["context"]["encounter"] == {"status": "active", "participants": [{"id": "pc-1"}]}
    assert "error" not in result["context"]  # healthy engine -> no swallowed error envelope


def test_assemble_context_engine_error_keeps_seeded() -> None:
    """A raising character_list is recorded as context["error"]; the seeded roster is kept."""

    class RaisingEngine(FakeEngine):
        def character_list(self, session_id: str) -> list[dict[str, Any]]:
            raise RuntimeError("engine boom")

    engine = RaisingEngine()
    tg.set_dependencies(_deps(engine, FakeAdapter(content="n")))
    seeded = [{"name": "Custom", "hp_current": 5}]
    result = tg.assemble_context(_base_state(session_id="session-1", context={}, roster=seeded, encounter=None))
    assert result["context"]["error"] == {"stage": "assemble_context", "message": "engine boom"}
    assert result["context"]["roster"] == seeded
    assert result["roster"] == seeded
    assert result["context"]["encounter"] is None


def test_assemble_context_encounter_error_keeps_seeded() -> None:
    """A raising active_encounter is recorded as context["error"]; seeded encounter is kept.

    character_list still succeeds (base FakeEngine), so the roster is fresh while the
    encounter keeps its seeded value -- the encounter failure is isolated.
    """

    class RaisingEncounterEngine(FakeEngine):
        def active_encounter(self, session_id: str) -> dict | None:
            raise RuntimeError("encounter boom")

    engine = RaisingEncounterEngine()
    tg.set_dependencies(_deps(engine, FakeAdapter(content="n")))
    result = tg.assemble_context(_base_state(session_id="session-1", context={}, roster=[], encounter=None))
    assert result["context"]["error"] == {"stage": "assemble_context", "message": "encounter boom"}
    assert result["context"]["roster"] == [{"name": "Hero", "hp_current": 10}]  # roster fed first
    assert result["context"]["encounter"] is None  # seeded value kept on encounter failure


def test_assemble_context_no_active_encounter_keeps_none() -> None:
    """An engine active_encounter of None (no active encounter) leaves context["encounter"] None."""

    class NoneEncounterEngine(FakeEngine):
        def active_encounter(self, session_id: str) -> dict | None:
            return None

    engine = NoneEncounterEngine()
    tg.set_dependencies(_deps(engine, FakeAdapter(content="n")))
    result = tg.assemble_context(_base_state(session_id="session-1", context={}, roster=[], encounter=None))
    assert result["context"]["encounter"] is None
    assert "error" not in result["context"]  # healthy engine -> no swallowed error envelope


def test_assemble_context_keeps_seeded_when_no_session() -> None:
    """Without a session_id, the seeded roster/encounter are kept (no engine call)."""
    engine = FakeEngine()
    tg.set_dependencies(_deps(engine, FakeAdapter(content="n")))
    seeded = {
        "roster": [{"name": "Custom", "hp_current": 5}],
        "encounter": {"status": "active", "participants": [{"name": "Boss"}]},
    }
    result = tg.assemble_context(_base_state(session_id=None, context={}, roster=seeded["roster"], encounter=seeded["encounter"]))
    assert result["context"]["roster"] == seeded["roster"]
    assert result["context"]["encounter"] == seeded["encounter"]
    assert engine.call_log == []


def test_assemble_context_no_session_defaults() -> None:
    """Without a session_id and no seeded data, context falls back to empty defaults."""
    engine = FakeEngine()
    tg.set_dependencies(_deps(engine, FakeAdapter(content="n")))
    result = tg.assemble_context(_base_state(session_id=None, context={}, roster=[], encounter=None))
    assert result["context"]["roster"] == []
    assert result["context"]["encounter"] is None
    assert engine.call_log == []


# --------------------------------------------------------------------------- #
# 5-7. llm_node variants
# --------------------------------------------------------------------------- #


def test_llm_node_produces_narration_and_tools() -> None:
    """An adapter returning narration + tool_calls populates last_response/response_tools/narration."""
    adapter = FakeAdapter(content="The dungeon looms.", tool_calls=[{"name": "roll_damage", "args": {"damage": 2}}])
    tg.set_dependencies(_deps(FakeEngine(), adapter))
    result = asyncio.run(tg.llm_node(_base_state()))
    assert result["last_response"] == {"narration": "The dungeon looms.", "tools": [{"name": "roll_damage", "args": {"damage": 2}}]}
    assert result["response_tools"] == [{"name": "roll_damage", "args": {"damage": 2}}]
    assert result["narration"] == ["The dungeon looms."]


def test_llm_node_empty_response() -> None:
    """An adapter returning only narration yields empty response_tools and an empty narration list."""
    adapter = FakeAdapter(content="")
    tg.set_dependencies(_deps(FakeEngine(), adapter))
    result = asyncio.run(tg.llm_node(_base_state()))
    assert result["last_response"] == {"narration": "", "tools": []}
    assert result["response_tools"] == []
    assert result["narration"] == []


def test_llm_node_adapter_error_is_recorded_not_raised() -> None:
    """An adapter failure is recorded in state['error'] and never crashes the node.

    NOTE (E2E-U2): this is a NODE-LEVEL contract test only. A direct node call
    bypasses langgraph's channel filtering, so it proves nothing about the
    State-survival of the error key -- that is how DEF-3 shipped green. Only the
    graph-level test (test_graph_level_failed_turn_observability, via ainvoke)
    proves the channel survives a compiled run.
    """
    adapter = FakeAdapter(content="x", raise_on_invoke=True)
    tg.set_dependencies(_deps(FakeEngine(), adapter))
    result = asyncio.run(tg.llm_node(_base_state()))
    assert result.get("error") == {"stage": "llm_node", "message": "model boom"}
    assert result["last_response"] == {"narration": "", "tools": []}
    assert result["response_tools"] == []


# --------------------------------------------------------------------------- #
# 8-10. execute_tools variants
# --------------------------------------------------------------------------- #


def test_execute_tools_auto_executes() -> None:
    """An AUTO (tier 0) tool call is executed via the engine with a structured result."""
    engine = FakeEngine()
    tg.set_dependencies(_deps(engine, FakeAdapter(content="n")))
    result = asyncio.run(tg.execute_tools(_base_state(response_tools=[{"name": "roll_damage", "args": {"damage": 3}}])))
    assert result["tool_results"] == [
        {
            "tool": "roll_damage",
            "args": {"damage": 3},
            "result": {"success": True, "tool": "roll_damage", "called_with": {"damage": 3}},
            "tier": "0",
            "gated": False,
        }
    ]
    assert engine.call_log == [("roll_damage", {"damage": 3})]


def test_execute_tools_gated_holds() -> None:
    """A GATED (tier 2) tool call is held in pending_approvals and NOT executed."""
    engine = FakeEngine()
    tg.set_dependencies(_deps(engine, FakeAdapter(content="n")))
    result = asyncio.run(tg.execute_tools(_base_state(response_tools=[{"name": "character.create", "args": {"session_id": "s", "name": "G"}}])))
    assert result["tool_results"] == []
    assert len(result["pending_approvals"]) == 1
    # NEW-4/A6: the id is an opaque unique string (uuid-suffixed), not a
    # per-pending-set counter value; pin the shape, not the exact number.
    approval_id = result["pending_approvals"][0]["approval_id"]
    assert isinstance(approval_id, str) and approval_id.startswith("approval-")
    assert result["pending_approvals"][0]["tier"] == "gated"
    assert engine.call_log == []  # gated call never executed here


def test_execute_tools_engine_error_recorded() -> None:
    """A call_tool failure is recorded as a structured error result and never crashes."""
    engine = FakeEngine(raise_on_call=True)
    tg.set_dependencies(_deps(engine, FakeAdapter(content="n")))
    result = asyncio.run(tg.execute_tools(_base_state(response_tools=[{"name": "roll_damage", "args": {"damage": 3}}])))
    assert result["tool_results"] == [
        {
            "tool": "roll_damage",
            "args": {"damage": 3},
            "result": None,
            "tier": "0",
            "gated": False,
            "error": {"stage": "execute_tools", "message": "engine boom"},
        }
    ]
    assert engine.call_log == []


# --------------------------------------------------------------------------- #
# 11-13. should_continue precedence
# --------------------------------------------------------------------------- #


def test_should_continue_precedence_publish_when_done() -> None:
    """done takes precedence: publish even when response_tools and pending_approvals are populated."""
    state = _base_state(done=True, response_tools=[{"name": "x"}], pending_approvals=[{"x": 1}])
    assert tg.should_continue(state) == "publish"


def test_should_continue_precedence_await_when_pending() -> None:
    """pending_approvals takes precedence over response_tools: await the DM decision."""
    state = _base_state(phase="ACTIVE", done=False, response_tools=[{"name": "x"}], pending_approvals=[{"x": 1}])
    assert tg.should_continue(state) == "await_dm_decision"


def test_should_continue_routes_execute_tools_when_response_tools() -> None:
    """With response_tools and no pending approvals: execute the tools."""
    state = _base_state(phase="ACTIVE", done=False, response_tools=[{"name": "x"}], pending_approvals=[])
    assert tg.should_continue(state) == "execute_tools"


def test_should_continue_pending_over_response_tools() -> None:
    """pending_approvals takes precedence over response_tools (the gate wins)."""
    state = _base_state(response_tools=[{"name": "dice_roll", "args": {}}], pending_approvals=[_gated_approval()])
    assert tg.should_continue(state) == "await_dm_decision"


def test_should_continue_publish_when_phase_not_active() -> None:
    """A non-ACTIVE phase routes to publish regardless of pending/response_tools."""
    state = _base_state(phase="COMPLETED", done=False, response_tools=[{"name": "x"}], pending_approvals=[{"x": 1}])
    assert tg.should_continue(state) == "publish"


# --------------------------------------------------------------------------- #
# 22-25. should_continue __canceled__ routing (CANCEL flow)
# --------------------------------------------------------------------------- #


def test_should_continue_canceled_wins_over_everything() -> None:
    """__canceled__=True routes to publish even with ACTIVE phase, done=False, and both pending_approvals/response_tools."""
    state = _base_state(
        __canceled__=True,
        phase="ACTIVE",
        done=False,
        pending_approvals=[{"x": 1}],
        response_tools=[{"x": 1}],
    )
    assert tg.should_continue(state) == "publish"


def test_should_continue_canceled_with_inactive_phase() -> None:
    """__canceled__=True routes to publish regardless of the phase (INACTIVE or otherwise)."""
    state = _base_state(__canceled__=True, phase="INACTIVE", done=False, pending_approvals=[{"x": 1}])
    assert tg.should_continue(state) == "publish"


def test_should_continue_normal_routing_without_canceled() -> None:
    """No __canceled__ marker: normal precedence routing (pending -> await_dm_decision, tools -> execute_tools, else publish)."""
    # pending_approvals non-empty -> await_dm_decision
    state = _base_state(phase="ACTIVE", done=False, response_tools=[{"x": 1}], pending_approvals=[{"x": 1}])
    assert tg.should_continue(state) == "await_dm_decision"
    # response_tools non-empty (no pending approvals) -> execute_tools
    state = _base_state(phase="ACTIVE", done=False, response_tools=[{"x": 1}], pending_approvals=[])
    assert tg.should_continue(state) == "execute_tools"
    # otherwise -> publish
    state = _base_state(phase="ACTIVE", done=False, response_tools=[], pending_approvals=[])
    assert tg.should_continue(state) == "publish"


def test_should_continue_false_done_keeps_existing_publish() -> None:
    """__canceled__=False with done=True keeps the existing publish behavior."""
    state = _base_state(__canceled__=False, done=True, response_tools=[{"x": 1}], pending_approvals=[{"x": 1}])
    assert tg.should_continue(state) == "publish"


# --------------------------------------------------------------------------- #
# 14-15. await_dm_decision
# --------------------------------------------------------------------------- #


def test_await_dm_decision_raises_when_pending() -> None:
    """With pending approvals, await_dm_decision raises GraphInterrupt carrying the approvals."""
    tg.set_dependencies(_deps(FakeEngine(), FakeAdapter(content="n")))
    with pytest.raises(GraphInterrupt) as exc_info:
        asyncio.run(tg.await_dm_decision(_base_state(pending_approvals=[_gated_approval()])))
    value = exc_info.value.args[0][0].value
    assert value["stage"] == "await_dm_decision"
    assert len(value["approvals"]) == 1
    assert value["approvals"][0]["tool"] == "character.create"


def test_await_dm_decision_returns_when_empty() -> None:
    """With no pending approvals, await_dm_decision returns {} and does not raise."""
    tg.set_dependencies(_deps(FakeEngine(), FakeAdapter(content="n")))
    result = asyncio.run(tg.await_dm_decision(_base_state(pending_approvals=[])))
    assert result == {}


# --------------------------------------------------------------------------- #
# 16-19. apply_dm_decision variants
# --------------------------------------------------------------------------- #


def test_apply_dm_decision_approve_executes_tool() -> None:
    """Approving an approval executes the gated tool via the engine, records a gated result, clears it."""
    engine = FakeEngine()
    tg.set_dependencies(_deps(engine, FakeAdapter(content="n")))
    result = asyncio.run(tg.apply_dm_decision(_base_state(pending_approvals=[_gated_approval()], dm_decision={"action": "approve", "approval_id": "approval-1"})))
    assert result["tool_results"] == [
        {
            "tool": "character.create",
            "args": {"session_id": "s-1", "name": "Gnome"},
            "result": {"success": True, "tool": "character.create", "called_with": {"session_id": "s-1", "name": "Gnome"}},
            "tier": "gated",
            "gated": True,
        }
    ]
    assert result["pending_approvals"] == []
    assert engine.call_log == [("character.create", {"session_id": "s-1", "name": "Gnome"})]


def test_apply_dm_decision_decline_discards() -> None:
    """Declining discards the approval: the engine is never called and the approval is cleared."""
    engine = FakeEngine()
    tg.set_dependencies(_deps(engine, FakeAdapter(content="n")))
    result = asyncio.run(tg.apply_dm_decision(_base_state(pending_approvals=[_gated_approval()], dm_decision={"action": "decline", "approval_id": "approval-1"})))
    assert result["tool_results"] == []
    assert result["pending_approvals"] == []
    assert engine.call_log == []


def test_apply_dm_decision_reject_discards() -> None:
    """The wire decision 'reject' maps to decline: the engine is never called and the approval is cleared."""
    engine = FakeEngine()
    tg.set_dependencies(_deps(engine, FakeAdapter(content="n")))
    result = asyncio.run(tg.apply_dm_decision(_base_state(pending_approvals=[_gated_approval()], dm_decision={"action": "reject", "approval_id": "approval-1"})))
    assert result["tool_results"] == []
    assert result["pending_approvals"] == []
    assert engine.call_log == []


def test_apply_dm_decision_edit_merges_args() -> None:
    """An edit decision re-runs the tool with edits merged into the args, flagged edited:True."""
    engine = FakeEngine()
    tg.set_dependencies(_deps(engine, FakeAdapter(content="n")))
    result = asyncio.run(
        tg.apply_dm_decision(
            _base_state(
                pending_approvals=[_gated_approval()],
                dm_decision={"action": "edit", "approval_id": "approval-1", "edits": {"name": "EditedGnome"}},
            )
        )
    )
    assert result["tool_results"] == [
        {
            "tool": "character.create",
            "args": {"session_id": "s-1", "name": "EditedGnome"},
            "result": {"success": True, "tool": "character.create", "called_with": {"session_id": "s-1", "name": "EditedGnome"}},
            "tier": "gated",
            "gated": True,
            "edited": True,
        }
    ]
    assert engine.call_log == [("character.create", {"session_id": "s-1", "name": "EditedGnome"})]


def test_apply_dm_decision_unmatched_keeps_pending() -> None:
    """An approval_id that matches nothing leaves the approval pending and calls no tool."""
    engine = FakeEngine()
    tg.set_dependencies(_deps(engine, FakeAdapter(content="n")))
    result = asyncio.run(tg.apply_dm_decision(_base_state(pending_approvals=[_gated_approval()], dm_decision={"action": "approve", "approval_id": "approval-9"})))
    assert result["tool_results"] == []
    assert result["pending_approvals"] == [_gated_approval()]
    assert engine.call_log == []


# --------------------------------------------------------------------------- #
# 20. publish
# --------------------------------------------------------------------------- #


def test_publish_finalizes_turn() -> None:
    """publish marks the turn done (done uses the module-level replace reducer)."""
    result = tg.publish(_base_state(done=False))
    assert result == {"done": True, "turn_count": 1}


# --------------------------------------------------------------------------- #
# 21. end_to_end_with_approval_gate
# --------------------------------------------------------------------------- #


def test_end_to_end_with_approval_gate() -> None:
    """Full turn via ainvoke HOLDS at the approval gate, and the gate logic is verified by direct nodes.

    Part A drives the whole graph with an adapter that always requests a GATED tool
    (character.create). The graph runs assemble_context -> llm_node -> execute_tools ->
    should_continue -> await_dm_decision and HOLDS: ainvoke returns the final state with
    the interrupt carried under ``__interrupt__`` (langgraph 1.x holds rather than raises
    under the values stream mode), the pending approval is the gated tool, and the engine
    was never called (the gated tool did not commit).

    Part B covers the gate logic directly (the fallback the task permits when the full
    async interrupt-resume is hard to drive in a unit): await_dm_decision raises carrying
    the approval, and apply_dm_decision approve/edit/decline behave correctly.
    """
    # ---- Part A: full turn holds at the gate ----
    engine = FakeEngine()
    adapter = FakeAdapter(content="spell", tool_calls=[{"name": "character.create", "args": {"session_id": "s-1", "name": "Gnome"}}])
    graph = _build_graph(_deps(engine, adapter))
    result = asyncio.run(graph.ainvoke(_base_state()))

    interrupts = result.get("__interrupt__") or []
    assert len(interrupts) == 1
    assert isinstance(interrupts[0], Interrupt)
    value = interrupts[0].value
    assert value["stage"] == "await_dm_decision"
    assert len(value["approvals"]) == 1
    assert value["approvals"][0]["tool"] == "character.create"
    assert value["approvals"][0]["tier"] == "gated"
    # The gated tool was held, never executed.
    assert engine.call_log == []
    assert result["done"] is False
    assert len(result["pending_approvals"]) == 1

    # ---- Part B: gate logic via direct node calls ----
    tg.set_dependencies(_deps(engine, adapter))

    # await_dm_decision raises carrying the pending approval.
    with pytest.raises(GraphInterrupt) as exc_info:
        asyncio.run(tg.await_dm_decision(_base_state(pending_approvals=[_gated_approval()])))
    assert exc_info.value.args[0][0].value["stage"] == "await_dm_decision"

    # apply_dm_decision approve executes the gated tool.
    approve_result = asyncio.run(
        tg.apply_dm_decision(_base_state(pending_approvals=[_gated_approval()], dm_decision={"action": "approve", "approval_id": "approval-1"}))
    )
    assert approve_result["tool_results"][0]["gated"] is True
    assert approve_result["pending_approvals"] == []

    # apply_dm_decision decline discards without executing.
    decline_result = asyncio.run(
        tg.apply_dm_decision(_base_state(pending_approvals=[_gated_approval()], dm_decision={"action": "decline", "approval_id": "approval-1"}))
    )
    assert decline_result["tool_results"] == []
    assert decline_result["pending_approvals"] == []

    # apply_dm_decision edit merges edits into the tool args.
    edit_result = asyncio.run(
        tg.apply_dm_decision(
            _base_state(
                pending_approvals=[_gated_approval()],
                dm_decision={"action": "edit", "approval_id": "approval-1", "edits": {"name": "EditedGnome"}},
            )
        )
    )
    assert edit_result["tool_results"][0]["edited"] is True
    assert edit_result["tool_results"][0]["args"]["name"] == "EditedGnome"


def test_end_to_end_resume_after_gate() -> None:
    """Full turn HOLDS at the gate, then RESUMES via aupdate_state+dm_decision+ainvoke.

    Approve -> the held gated tool commits (engine.call_log populated). Decline ->
    the gate re-holds (tool never commits, pending_approvals still held). This drives
    the real interrupt-resume contract the design doc section 7 describes.
    """
    cfg = {"configurable": {"thread_id": "resume-thread"}}

    # ---- Approve path: resume with an approve decision commits the tool ----
    engine = FakeEngine()
    adapter = FakeAdapter(content="spell", tool_calls=[{"name": "character.create", "args": {"session_id": "s-1", "name": "Gnome"}}])
    resumed = asyncio.run(_run_resume_flow(_deps(engine, adapter), cfg, approve=True))

    assert resumed["tool_results"][0]["gated"] is True
    assert len(engine.call_log) == 1  # committed on approve
    assert len(resumed["pending_approvals"]) == 1  # re-held after the loop

    # ---- Decline path: resume with a decline decision re-holds the gate ----
    engine2 = FakeEngine()
    adapter2 = FakeAdapter(content="spell", tool_calls=[{"name": "character.create", "args": {"session_id": "s-1", "name": "Gnome"}}])
    resumed2 = asyncio.run(_run_resume_flow(_deps(engine2, adapter2), cfg, approve=False))

    assert engine2.call_log == []  # never committed on decline
    assert len(resumed2["pending_approvals"]) == 1  # re-held


def test_end_to_end_no_tools() -> None:
    """Full turn via ainvoke with a narration-only adapter completes the turn (done True)."""
    engine = FakeEngine()
    adapter = FakeAdapter(content="The door creaks open.")
    graph = _build_graph(_deps(engine, adapter))
    result = asyncio.run(graph.ainvoke(_base_state()))
    assert result["done"] is True
    assert result["narration"] == ["The door creaks open."]
    assert result["response_tools"] == []
    assert result["tool_results"] == []
    assert engine.call_log == []
    assert result["turn_count"] == 1  # increment reducer advanced by publish


# --------------------------------------------------------------------------- #
# Emitter output (Unit HB1): nodes push produced output through an emitter sink
# --------------------------------------------------------------------------- #


def _deps_with_emitter(engine: Any, adapter: Any, events: list[tuple[str, str, object]]) -> dict[str, object]:
    """Like _deps() but injects a capturing emitter into the shared-dependency registry."""
    deps = _deps(engine, adapter)
    deps["emitter"] = lambda room_id, event_type, payload: events.append((room_id, event_type, payload))
    return deps


def test_llm_node_emits_narration_through_emitter() -> None:
    """A narration-producing turn emits exactly one (narration, {text}) event via the emitter."""
    events: list[tuple[str, str, object]] = []
    engine = FakeEngine()
    deps = _deps_with_emitter(engine, FakeAdapter(content="the dragon appears"), events)
    graph = _build_graph(deps)
    asyncio.run(graph.ainvoke(_base_state()))

    narrations = [ev for ev in events if ev[1] == "narration"]
    assert len(narrations) == 1
    room_id, event_type, payload = narrations[0]
    assert room_id == "room-1"
    assert event_type == "narration"
    assert payload == {"text": "the dragon appears"}


def test_graph_level_failed_turn_observability() -> None:
    """GRAPH-LEVEL (E2E-U2 / DEF-3): a failing adapter yields an observable failed turn.

    Compiled graph + ainvoke ONLY: langgraph filters node returns against the declared
    State channels, so a direct node call cannot prove the ``error`` key survives (that
    blind spot is how DEF-3 shipped: the node-level test below passes against a key a
    compiled run silently drops). Asserts, through ainvoke:
      * final state carries error == {"stage": "llm_node", ...} (the dropped channel);
      * the recording emitter captured EXACTLY ONE bridge narration frame (BRIDGE_TEXT);
      * turn_complete was still emitted (fail-forward: the turn completes observably).
    """
    events: list[tuple[str, str, object]] = []
    engine = FakeEngine()
    adapter = FakeAdapter(raise_on_invoke=True)
    deps = _deps_with_emitter(engine, adapter, events)
    graph = _build_graph(deps)
    result = asyncio.run(graph.ainvoke(_base_state()))

    # 1. The error record SURVIVES the compiled run (pre-fix: langgraph drops the
    #    undeclared "error" key, so result has no "error" and this assert fails).
    assert result.get("error") == {"stage": "llm_node", "message": "model boom"}

    # 2. Exactly ONE bridge narration frame -- at most one bridge per turn.
    bridges = [
        ev for ev in events if ev[1] == "narration" and ev[2] == {"text": tg.BRIDGE_TEXT}
    ]
    assert len(bridges) == 1
    assert bridges[0][0] == "room-1"
    assert len([ev for ev in events if ev[1] == "narration"]) == 1

    # 3. Fail-forward: the turn still publishes turn_complete.
    assert result["done"] is True
    turn_complete = [ev for ev in events if ev[1] == "event" and ev[2] == {"kind": "turn_complete"}]
    assert len(turn_complete) == 1


def test_publish_emits_turn_complete_event() -> None:
    """A completed turn emits one (event, {kind: turn_complete}) event at the terminal node."""
    events: list[tuple[str, str, object]] = []
    deps = _deps_with_emitter(FakeEngine(), FakeAdapter(content="done"), events)
    graph = _build_graph(deps)
    asyncio.run(graph.ainvoke(_base_state()))

    turn_complete = [ev for ev in events if ev[1] == "event" and ev[2] == {"kind": "turn_complete"}]
    assert len(turn_complete) == 1


def test_dispatcher_fresh_state_seeds_error_channel() -> None:
    """dispatcher._fresh_state() seeds error == {} at run start (request-lifecycle.md:293).

    The State ``error`` channel is a plain overwrite field cleared per run; without
    this seed a stale checkpoint error could leak into a fresh turn.
    """
    from types import SimpleNamespace

    from backend.harness.dispatcher import HarnessDispatcher

    class _StubManager:
        """Minimal manager stub: _fresh_state reads room/steer/buffer only."""

        def get_room(self, room_id: str) -> object:
            return SimpleNamespace(
                phase=SimpleNamespace(value="ACTIVE"),
                session_id="session-1",
                world_id="world-1",
            )

        def take_pending_steer(self, room_id: str) -> None:
            return None

        def flush_buffer(self, room_id: str) -> list[dict[str, Any]]:
            return []

    disp = HarnessDispatcher(
        engine=None, adapter=None, tiers=None, saver=None, manager=_StubManager()  # type: ignore[arg-type]
    )
    state = disp._fresh_state("room-1")
    assert state["error"] == {}


def test_graph_level_error_path_survives_raising_emitter() -> None:
    """Guard test (E2E-U2 Q3): a raising emitter must NOT crash the failed turn.

    Simulates the fail-loud narration branch (RoomNotFoundError/RoomClosedError on
    a closed/unknown room): the bridge emit inside llm_node's error path is guarded,
    so the error is still recorded in State and the turn still publishes.
    """
    calls: list[tuple[str, str, object]] = []

    def _closed_room_emitter(room_id: str, event_type: str, payload: object) -> None:
        calls.append((room_id, event_type, payload))
        if event_type == "narration":
            raise RuntimeError("room closed")  # fail-loud narration branch

    deps = _deps(FakeEngine(), FakeAdapter(raise_on_invoke=True))
    deps["emitter"] = _closed_room_emitter
    graph = _build_graph(deps)
    result = asyncio.run(graph.ainvoke(_base_state()))

    # The bridge emit was attempted (and swallowed), the error is recorded, the turn publishes.
    assert ("room-1", "narration", {"text": tg.BRIDGE_TEXT}) in calls
    assert result.get("error") == {"stage": "llm_node", "message": "model boom"}
    assert result["done"] is True
    turn_complete = [ev for ev in calls if ev[1] == "event" and ev[2] == {"kind": "turn_complete"}]
    assert len(turn_complete) == 1


def test_two_pass_tool_loop_closes() -> None:
    """THE E2E-U4 regression: tool results reach the SECOND LLM pass and the loop closes.

    A stateful double returns a dice.roll tool_call on the first invoke and is
    narration-only after. Through the real compiled graph (ainvoke): the turn must
    complete (done True), the engine sees exactly ONE flat call, and the pass-2
    captured messages must contain a user message carrying the tool name and the
    structured result (json fragment) -- DEF-5 was that pass 2 saw the identical
    context and could not narrate consequences.
    """
    engine = FakeEngine()
    adapter = FakeAdapter(
        content="A 17 -- the gate shudders open.",
        tool_calls=[{"name": "dice.roll", "args": {"expression": "2d6"}, "id": "c1", "type": "tool_call"}],
        once=True,
    )
    graph = _build_graph(_deps(engine, adapter))
    result = asyncio.run(graph.ainvoke(_base_state()))

    assert result["done"] is True
    assert engine.call_log == [("dice.roll", {"expression": "2d6"})]  # exactly one flat call
    assert len(adapter.calls) == 2  # pass 1 (tool_call) + pass 2 (narration)

    # Pass 2 (THE regression): a user message carries the tool name AND the result payload.
    pass2_users = [m for m in adapter.calls[1] if m["role"] == "user"]
    assert any(
        m["content"].count("dice.roll") >= 1
        and '"success": true' in m["content"]
        and '"expression": "2d6"' in m["content"]
        for m in pass2_users
    ), f"pass-2 messages lack the tool result: {pass2_users}"

    # Pass 1: no tool results yet -- rendered as "none" (pass-1 shape unchanged).
    pass1_tool_line = [m for m in adapter.calls[0] if "Tool results this turn" in m["content"]]
    assert pass1_tool_line and pass1_tool_line[0]["content"].endswith("none")


def test_pass1_messages_render_tool_results_none() -> None:
    """Pass-1 shape pin (E2E-U4 Q6.3): with no tool results yet, the third user message
    renders the empty tool_results as "none" -- the no-tools path keeps its original shape
    (exactly three user messages; the tools-free turn reads identically to before E2E-U4)."""
    engine = FakeEngine()
    adapter = FakeAdapter(content="The torch flickers.")
    graph = _build_graph(_deps(engine, adapter))
    result = asyncio.run(graph.ainvoke(_base_state()))

    assert result["done"] is True
    assert len(adapter.calls) == 1
    users = [m for m in adapter.calls[0] if m["role"] == "user"]
    assert len(users) == 3  # objective/roster/encounter + chat/events/summary + tool results
    tool_line = users[-1]["content"]
    assert tool_line.startswith("Tool results this turn (0 entries): ")
    assert tool_line.endswith("none")
    assert engine.call_log == []


def test_gated_approve_result_reaches_post_resume_pass() -> None:
    """Gated approve leg (E2E-U4 Q6.4): the SAME fix point feeds approved results back.

    Drive the hold + resume flow with the recording one-shot adapter: pass 1 holds the
    gated character.create; the DM approves; apply_dm_decision commits it; the final
    post-resume llm_node call must see the gated result (tool name + structured payload,
    gated: true) in its rebuilt context messages, and the turn then completes. (LangGraph
    replays the pre-gate super-step on resume, so there may be an extra replayed call
    carrying the OLD context; the assertion pins the LAST call, the one after the
    decision was applied.)
    """
    cfg = {"configurable": {"thread_id": "e2e-u4-gated-leg"}}
    engine = FakeEngine()
    adapter = FakeAdapter(
        content="spell",
        tool_calls=[{"name": "character.create", "args": {"session_id": "s-1", "name": "Gnome"}}],
        once=True,
    )
    resumed = asyncio.run(_run_resume_flow(_deps(engine, adapter), cfg, approve=True))

    assert resumed["done"] is True  # narration-only pass after the decision closed the loop
    assert engine.call_log == [("character.create", {"session_id": "s-1", "name": "Gnome"})]
    assert len(adapter.calls) >= 2  # pre-gate pass + post-resume pass(es)

    post_resume_users = [m for m in adapter.calls[-1] if m["role"] == "user"]
    assert any(
        "character.create" in m["content"]
        and '"success": true' in m["content"]
        and '"gated": true' in m["content"]
        for m in post_resume_users
    ), f"post-resume messages lack the gated result: {post_resume_users}"


def test_fresh_state_seeds_empty_tool_results() -> None:
    """Scoping pin (E2E-U4 Q6.6): _fresh_state() seeds tool_results == [] at run start, so
    the operator.add accumulator is per-RUN and nothing leaks across turns (the context
    tail rendered to the LLM can only ever hold THIS turn's results)."""
    from types import SimpleNamespace

    from backend.harness.dispatcher import HarnessDispatcher

    class _StubManager:
        """Minimal manager stub: _fresh_state reads room/steer/buffer only."""

        def get_room(self, room_id: str) -> object:
            return SimpleNamespace(
                phase=SimpleNamespace(value="ACTIVE"),
                session_id="session-1",
                world_id="world-1",
            )

        def take_pending_steer(self, room_id: str) -> None:
            return None

        def flush_buffer(self, room_id: str) -> list[dict[str, Any]]:
            return []

    disp = HarnessDispatcher(
        engine=None, adapter=None, tiers=None, saver=None, manager=_StubManager()  # type: ignore[arg-type]
    )
    state = disp._fresh_state("room-1")
    assert state["tool_results"] == []


def test_no_emitter_registered_is_noop() -> None:
    """Without a registered emitter, a producing turn emits nothing (no crash)."""
    tg.set_dependencies(_deps(FakeEngine(), FakeAdapter(content="silent")))
    graph = _build_graph(_deps(FakeEngine(), FakeAdapter(content="silent")))
    result = asyncio.run(graph.ainvoke(_base_state()))
    assert result.get("done") is True


# --------------------------------------------------------------------------- #
# A6 (NEW-4): approval_id uniqueness
# --------------------------------------------------------------------------- #


def _gated_call(name: str = "character.create") -> dict[str, Any]:
    return {"name": name, "args": {"session_id": "s-1", "name": "Gnome"}}


def test_approval_ids_unique_across_consecutive_gates_in_one_turn() -> None:
    """Two gates in ONE turn (first gate resolved, second opens) get distinct ids.

    NEW-4 regression: ids used to be f"approval-{len(pending)+1}", which restarts
    at approval-1 for every gate once the pending list empties.
    """
    engine = FakeEngine()
    tg.set_dependencies(_deps(engine, FakeAdapter(content="n")))
    r1 = asyncio.run(tg.execute_tools(_base_state(response_tools=[_gated_call()])))
    assert len(r1["pending_approvals"]) == 1
    first_id = r1["pending_approvals"][0]["approval_id"]
    # First gate resolved (decline clears it); pending is now empty again.
    resolved = asyncio.run(
        tg.apply_dm_decision(
            _base_state(
                response_tools=[],
                pending_approvals=r1["pending_approvals"],
                dm_decision={"action": "decline", "approval_id": first_id},
            )
        )
    )
    assert resolved["pending_approvals"] == []
    r2 = asyncio.run(tg.execute_tools(_base_state(response_tools=[_gated_call()])))
    assert len(r2["pending_approvals"]) == 1
    second_id = r2["pending_approvals"][0]["approval_id"]
    assert second_id != first_id, "consecutive gates in one turn must not reuse an approval_id"


def test_approval_ids_unique_across_turns() -> None:
    """Two gates in two turns (_fresh_state seeds pending_approvals: []) get distinct ids."""
    engine = FakeEngine()
    tg.set_dependencies(_deps(engine, FakeAdapter(content="n")))
    turn1 = asyncio.run(tg.execute_tools(_base_state(response_tools=[_gated_call()])))
    turn2 = asyncio.run(tg.execute_tools(_base_state(response_tools=[_gated_call()])))  # fresh pending list
    id1 = turn1["pending_approvals"][0]["approval_id"]
    id2 = turn2["pending_approvals"][0]["approval_id"]
    assert id1 != id2, "the next turn must not restart the approval id space"


def test_approval_ids_unique_within_one_multi_approval_gate() -> None:
    """Two GATED calls in ONE batch get two distinct ids."""
    engine = FakeEngine()
    tg.set_dependencies(_deps(engine, FakeAdapter(content="n")))
    result = asyncio.run(
        tg.execute_tools(_base_state(response_tools=[_gated_call("character.create"), _gated_call("encounter.create")]))
    )
    ids = [a["approval_id"] for a in result["pending_approvals"]]
    assert len(ids) == 2
    assert ids[0] != ids[1]


def test_approval_id_matching_unchanged_with_generated_ids() -> None:
    """Decision matching is id-exact: approve-by-generated-id resolves only that
    approval; a stale/foreign id is dropped exactly as before (nothing matches,
    everything stays pending, nothing executes)."""
    engine = FakeEngine()
    tg.set_dependencies(_deps(engine, FakeAdapter(content="n")))
    result = asyncio.run(
        tg.execute_tools(_base_state(response_tools=[_gated_call("character.create"), _gated_call("encounter.create")]))
    )
    first_id = result["pending_approvals"][0]["approval_id"]
    second_id = result["pending_approvals"][1]["approval_id"]

    # Approve by the SECOND generated id: only that approval resolves and executes.
    decided = asyncio.run(
        tg.apply_dm_decision(
            _base_state(
                response_tools=[],
                pending_approvals=result["pending_approvals"],
                dm_decision={"action": "approve", "approval_id": second_id},
            )
        )
    )
    assert [a["approval_id"] for a in decided["pending_approvals"]] == [first_id]
    assert len(decided["tool_results"]) == 1
    assert decided["tool_results"][0]["tool"] == "encounter.create"
    assert engine.call_log == [("encounter.create", {"session_id": "s-1", "name": "Gnome"})]

    # Stale/foreign id: dropped, nothing matched, everything stays pending.
    stale = asyncio.run(
        tg.apply_dm_decision(
            _base_state(
                response_tools=[],
                pending_approvals=result["pending_approvals"],
                dm_decision={"action": "approve", "approval_id": "approval-1"},
            )
        )
    )
    assert [a["approval_id"] for a in stale["pending_approvals"]] == [first_id, second_id]
    assert stale["tool_results"] == []
