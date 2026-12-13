"""E2E-U3 (DEF-4): engine tool schemas reach the LLM's bind_tools call.

The defect this unit closes: the dispatcher built the graph deps with
``"tools": []`` and NOTHING ever populated them, so llm_node bound an empty
schema list, the model could never emit tool_calls, and the whole
execute_tools / approval-gate machinery was dead on the built path.

These tests pin the fix at every layer the defect spanned:

  * Q6-2: the bind-ready dict form {"name", "description", "parameters"} that
    EngineClient.list_tool_schemas produces round-trips through the REAL
    langchain ``convert_to_openai_tool`` (no network).
  * Q6-3: a recording double wired through the REAL LLMAdapter into the REAL
    compiled graph (build_graph) with non-empty deps["tools"] -- the captured
    bind_tools argument equals the schema list.
  * Q6-4: HarnessDispatcher.register_tools late-populates the SAME deps dict
    the graph nodes read live; a turn run afterwards shows the model receiving
    the populated list (and a turn started BEFORE registration binds []).
  * Q6-5: execute_tools round-trip at GRAPH level (where DEF-4 lived): a tool
    call from the model reaches FakeEngine.call_tool flat, and tool_results
    land in the final state.
  * Q6-6: the gated leg end-to-end: character.create (GATED tier) holds an
    interrupt, emits pending_approval, and resume-with-approve executes it.

Offline: fakes + real langchain surfaces only, no network, no engine
subprocess. asyncio.run convention (no pytest-asyncio). ASCII-only.
"""

from __future__ import annotations

import asyncio

from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field
from test_harness_dispatcher import (
    FakeAdapter,
    FakeBoundModel,
    FakeEngine,
    FakeTiers,
    TwoPhaseAdapter,
    TwoPhaseBoundModel,
    _poll_until,
    _run_graph_test,
)

from backend.harness import dispatcher as dispatcher_mod
from backend.harness import turn_graph as tg
from backend.harness.cancel import ROOM_MANAGER
from backend.harness.llm_adapter import LLMAdapter
from backend.room_session import Phase

# Bind-ready schemas in the exact form EngineClient.list_tool_schemas emits
# (name/description/parameters; parameters is the MCP inputSchema passthrough,
# already JSON Schema with flat positional properties per tool-contract.md).
SCHEMAS: list[dict] = [
    {
        "name": "dice.roll",
        "description": "Roll a dice expression with optional modifiers.",
        "parameters": {
            "type": "object",
            "properties": {
                "expression": {"type": "string", "description": "Dice expression."},
                "modifiers": {"type": "object"},
            },
            "required": ["expression"],
        },
    },
    {
        "name": "character.create",
        "description": "Create a character in the session.",
        "parameters": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "name": {"type": "string"},
                "data": {"type": "object"},
            },
            "required": ["session_id", "name"],
        },
    },
]


class _ScriptedRecordingModel(FakeListChatModel):
    """Recording double on the REAL langchain Runnable surface.

    ``bind_tools`` captures the tools argument (the DEF-4 regression probe);
    ``ainvoke`` (the async surface llm_node awaits) returns scripted
    AIMessages: each scripted step may carry tool_calls, and once the script
    is exhausted the model answers narration-only (turn completion).
    """

    bound_tools: object = None
    script: list[dict] = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        self.bound_tools = list(tools)
        return self

    async def ainvoke(self, messages, **kwargs):
        if self.script:
            step = self.script.pop(0)
            return AIMessage(
                content=step.get("content", ""),
                tool_calls=list(step.get("tool_calls", [])),
            )
        return AIMessage(content="The torch flickers on the wall.")


class _RecordingAdapter(FakeAdapter):
    """FakeAdapter that records the tools argument bind_tools received."""

    def __init__(self, content: str = "", tool_calls: list[dict] | None = None) -> None:
        super().__init__(content=content, tool_calls=tool_calls)
        self.bound_tools: list | None = None

    def bind_tools(self, tools: list) -> FakeBoundModel:
        self.bound_tools = list(tools)
        return FakeBoundModel(self)


class _RecordingTwoPhaseAdapter(TwoPhaseAdapter):
    """TwoPhaseAdapter that records the tools argument bind_tools received."""

    def __init__(self, content: str = "", tool_calls: list[dict] | None = None) -> None:
        super().__init__(content=content, tool_calls=tool_calls)
        self.bound_tools: list | None = None

    def bind_tools(self, tools: list) -> TwoPhaseBoundModel:
        self.bound_tools = list(tools)
        return TwoPhaseBoundModel(self)


class _SchemaFakeEngine(FakeEngine):
    """FakeEngine that also exposes the schema seam (list_tool_schemas)."""

    async def list_tool_schemas(self) -> list[dict]:
        return [dict(schema) for schema in SCHEMAS]


def _sanitized(schemas: list[dict]) -> list[dict]:
    """E2E-U5 (DEF-5): the expected bind argument -- shallow copies of the
    schemas with wire-safe sanitized names (dots -> underscores); every other
    key passes through untouched. llm_node binds sanitized copies, NOT the
    verbatim dotted engine schemas."""
    from backend.harness.tool_names import sanitize_name

    return [{**schema, "name": sanitize_name(schema["name"])} for schema in schemas]


def _active_room_unique(room_id: str) -> str:
    """Create an ACTIVE room with a UNIQUE invite code (kickoff gate requires
    phase == ACTIVE).

    Deliberately NOT reusing test_harness_dispatcher's _active_room: that
    helper hardcodes the invite code "code", and the module-global
    ROOM_MANAGER outlives the test file -- closed rooms stay in its linear
    invite-code scan. test_host_bridge's join tests resolve rooms by the code
    "code"; leaving closed "code" rooms behind would make them join OUR
    leftover and fail with IndexError on the error-only response. Pre-existing
    fragility (the clean suite only survives because test_harness_cancel
    leaves an OPEN "code" room first); this file must not perturb it.
    """
    ROOM_MANAGER.create_room(
        room_id,
        f"u3code-{room_id}",
        title="test room",
        world_background="",
        rpg_system="dnd",
        owner_player_id="player-000000000001",
        owner_display_name="dm",
        owner_token="0123456789abcdef0123456789abcdef",
    )
    ROOM_MANAGER.transition_phase(room_id, Phase.ACTIVE)
    return room_id


def _graph_state(room_id: str) -> dict:
    """Minimal ACTIVE-turn state for a direct compiled-graph ainvoke."""
    return {
        "room_id": room_id,
        "phase": "ACTIVE",
        "session_id": None,
        "world_id": None,
        "turn_actor": None,
        "objective": "Obj",
        "context": {},
        "last_response": {},
        "response_tools": [],
        "tool_results": [],
        "pending_approvals": [],
        "narration": [],
        "roster": [],
        "encounter": None,
        "recent_chat": [],
        "recent_events": [],
        "dm_instruction": "",
        "dm_decision": None,
        "done": False,
        "__canceled__": False,
        "turn_count": 0,
        "incremental_summary": "",
        "error": {},
    }


# --- Q6-2: schema wrap round-trips through the real langchain converter -----


def test_schemas_round_trip_through_convert_to_openai_tool() -> None:
    """The {"name", "description", "parameters"} wrap converts to a valid
    OpenAI function tool via the REAL convert_to_openai_tool (no network)."""
    for schema in SCHEMAS:
        converted = convert_to_openai_tool(schema)
        assert converted["type"] == "function"
        function = converted["function"]
        assert function["name"] == schema["name"]
        assert function["description"] == schema["description"]
        assert function["parameters"] == schema["parameters"]


# --- Q6-3: bound tools reach the model through the REAL compiled graph ------


def test_bound_schemas_reach_model_via_compiled_graph() -> None:
    """Through the REAL LLMAdapter + REAL build_graph with non-empty
    deps["tools"], the model's bind_tools captures exactly the schema list and
    the turn completes. RED if anyone re-hardcodes an empty tool list into
    the graph deps or drops the live _DEPS["tools"] read in llm_node."""
    model = _ScriptedRecordingModel(responses=["unused"])
    adapter = LLMAdapter(chat_model=model)
    deps: dict[str, object] = {
        "engine": FakeEngine(),
        "adapter": adapter,
        "tiers": FakeTiers(),
        "tools": [dict(schema) for schema in SCHEMAS],
        "checkpoint": None,
        "emitter": None,
    }
    graph = tg.build_graph(deps)

    result = asyncio.run(graph.ainvoke(_graph_state("room-u3-bound")))

    assert model.bound_tools == _sanitized(SCHEMAS), (
        f"bind_tools must receive the sanitized schema copies, got {model.bound_tools!r}"
    )
    assert result.get("error") == {}, f"llm_node fell into the error path: {result.get('error')}"
    assert result.get("done") is True
    assert result.get("response_tools") == []


# --- Q6-4: dispatcher late-population of deps["tools"] ---------------------


def test_dispatcher_register_tools_end_to_end() -> None:
    """register_tools mutates the SAME deps dict the graph nodes read live:
    a turn run AFTER registration binds the populated list. RED today
    (register_tools does not exist) and RED if the ctor drops the deps
    reference or re-hardcodes []."""
    room_id = "room-u3-late-e2e"
    _active_room_unique(room_id)
    try:
        adapter = _RecordingAdapter(content="The candles gutter.")

        async def _body(disp) -> None:
            # Turns started before registration bind [] (register_emitter's
            # live-read contract, mirrored by register_tools).
            await disp.run_turn(room_id)
            assert adapter.bound_tools == [], "pre-registration turn must bind []"

            disp.register_tools([dict(schema) for schema in SCHEMAS])

            await disp.run_turn(room_id)
            assert adapter.bound_tools == _sanitized(SCHEMAS), (
                "post-registration turn must bind the sanitized registered schemas"
            )

        asyncio.run(_run_graph_test(_SchemaFakeEngine(), adapter, _body))
    finally:
        ROOM_MANAGER.close_room(room_id)


# --- Q6-5: execute_tools round-trip at GRAPH level --------------------------


def test_execute_tools_round_trip_at_graph_level() -> None:
    """A tool_call from the model reaches the engine FLAT and tool_results
    land in the final state -- the full loop on the built path (assemble ->
    llm -> execute_tools -> assemble -> llm -> publish) where DEF-4 lived."""
    engine = FakeEngine()
    model = _ScriptedRecordingModel(
        responses=["unused"],
        script=[
            {
                "content": "Rolling for initiative.",
                "tool_calls": [
                    {
                        "name": "dice.roll",
                        "args": {"expression": "2d6"},
                        "id": "call-1",
                        "type": "tool_call",
                    }
                ],
            }
        ],
    )
    adapter = LLMAdapter(chat_model=model)
    deps: dict[str, object] = {
        "engine": engine,
        "adapter": adapter,
        "tiers": FakeTiers(),
        "tools": [dict(schema) for schema in SCHEMAS],
        "checkpoint": None,
        "emitter": None,
    }
    graph = tg.build_graph(deps)

    result = asyncio.run(graph.ainvoke(_graph_state("room-u3-exec")))

    assert engine.call_log == [("dice.roll", {"expression": "2d6"})], (
        f"the flat tool call must reach the engine, got {engine.call_log!r}"
    )
    tool_results = result.get("tool_results") or []
    assert len(tool_results) == 1
    entry = tool_results[0]
    assert entry["tool"] == "dice.roll"
    assert entry["args"] == {"expression": "2d6"}
    assert entry["result"] == {"success": True, "tool": "dice.roll"}
    assert entry["gated"] is False
    assert result.get("error") == {}, f"turn fell into an error path: {result.get('error')}"
    assert result.get("done") is True


# --- Q6-6: gated leg end-to-end (interrupt -> pending_approval -> approve) --


def test_gated_tool_leg_end_to_end() -> None:
    """character.create (GATED tier) after late tool registration: the run
    parks at PAUSED_AT_GATE with pending_approval emitted, and resume-with-
    approve executes the tool through the engine. Pattern of
    tests/test_harness_dispatcher.py test_gate_hold_and_resume /
    test_gate_open_emits_pending_approval, extended over the U3 seam."""
    room_id = "room-u3-gated"
    _active_room_unique(room_id)
    try:
        engine = _SchemaFakeEngine()
        adapter = _RecordingTwoPhaseAdapter(
            content="The gate opens.",
            tool_calls=[
                {
                    "name": "character.create",
                    "args": {"session_id": "session-1", "name": "Gnome"},
                }
            ],
        )

        async def _body(disp) -> None:
            events: list[tuple[str, str, object]] = []
            disp.register_emitter(lambda rid, et, p: events.append((rid, et, p)))
            disp.register_tools([dict(schema) for schema in SCHEMAS])

            task = asyncio.create_task(disp.run_turn(room_id))
            assert await _poll_until(
                lambda: disp.run_state_for(room_id),
                dispatcher_mod.RunState.PAUSED_AT_GATE,
            ), "the gated call must hold the run at the gate"

            approvals = [e for e in events if e[1] == "pending_approval"]
            assert len(approvals) == 1, f"expected one pending_approval, got {events!r}"
            payload = approvals[0][2]
            # NEW-4/A6: approval ids are uuid-unique, opaque strings; echo the emitted id.
            assert payload["approval_id"].startswith("approval-")
            assert payload["tool"] == "character.create"

            # Held, NOT executed while the gate is open.
            assert engine.call_log == [], "a GATED tool must not execute before approval"

            disp.set_room_decision(room_id, {"action": "approve", "approval_id": payload["approval_id"]})
            await task

            assert adapter.bound_tools == _sanitized(SCHEMAS), "the gated turn must bind the sanitized registered schemas"
            assert ("character.create", {"session_id": "session-1", "name": "Gnome"}) in engine.call_log, (
                f"approve must execute the gated tool, got {engine.call_log!r}"
            )
            cfg = disp.config_for(room_id)
            st = await disp.graph.ainvoke(None, config=cfg)
            assert st.get("done") is True

        asyncio.run(_run_graph_test(engine, adapter, _body))
    finally:
        ROOM_MANAGER.close_room(room_id)