"""E2E-U5 (DEF-5 + DEF-6): wire-safe tool name sanitization + provider-body error capture.

DEF-5: OpenAI-compatible APIs reject function names outside ^[a-zA-Z0-9_-]+$,
and all 16 engine MCP tools have DOTTED names, so every built-path turn died
at llm_node with a 400. The fix sanitizes at bind time (the model sees
``dice_roll``) and resolves back to the REAL dotted name in execute_tools
BEFORE the tier lookup, so tiers, pending_approvals, tool_results and the
engine call all carry real engine names (the tier-registry is keyed by dotted
names; a sanitized name reaching get_tier would silently degrade GATED tools
to AUTO -- the approval-gate bypass hazard this file pins).

DEF-6: llm_node's error record used str(exc), which for openai
APIStatusError-shaped exceptions is just "Error code: 400 - Provider
returned error" -- the actionable provider body (exc.response.text) never
reached State/checkpoint/logs. LLMAdapter.describe_error now appends a
truncated (<=500 char), ASCII-escaped provider body; anything without a
provider body keeps the exact str(exc) behavior.

The 16 real tool names are hardcoded from the engine registration (verified
against engine/mcp/tools/*.py add_tool calls) so this file stays offline.
ASCII-only; asyncio.run convention (no pytest-asyncio).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from test_e2e_u3_tool_binding import SCHEMAS, _graph_state, _ScriptedRecordingModel
from test_harness_dispatcher import FakeEngine, FakeTiers

from backend.harness import turn_graph as tg
from backend.harness.llm_adapter import LLMAdapter
from backend.harness.tool_names import (
    WIRE_NAME_RE,
    build_wire_map,
    resolve_name,
    sanitize_name,
    sanitize_schemas,
)

# The 16 real engine tool names (dotted), verbatim from the engine
# registration -- the source of truth deps["tools"] carries.
REAL_TOOL_NAMES = [
    "world.create",
    "world.get",
    "session.create",
    "session.get",
    "session.update",
    "character.create",
    "character.get",
    "character.update",
    "character.list",
    "npc.create",
    "npc.get",
    "npc.update",
    "encounter.create",
    "encounter.get",
    "encounter.update",
    "dice.roll",
]

_CHARACTER_SCHEMA = {
    "name": "character.create",
    "description": "Create a character in the session.",
    "parameters": {
        "type": "object",
        "properties": {"session_id": {"type": "string"}, "name": {"type": "string"}},
        "required": ["session_id", "name"],
    },
}


# --------------------------------------------------------------------------- #
# 1. Sanitization unit tests (Q4 item 1)
# --------------------------------------------------------------------------- #


def test_all_real_names_sanitize_to_wire_safe_form() -> None:
    """Every sanitized real name matches the provider-side rule and loses its dots."""
    for real in REAL_TOOL_NAMES:
        wire = sanitize_name(real)
        assert WIRE_NAME_RE.match(wire), f"{real!r} -> {wire!r} is not wire-safe"
        assert "." not in wire
        assert wire == real.replace(".", "_")


def test_wire_map_over_real_names_is_bijection_and_disjoint() -> None:
    """build_wire_map over the 16 real names: bijective (16 unique wire keys,
    16 distinct real values) and the sanitized set is DISJOINT from the
    dotted real set (a sanitized name can never alias a real engine name)."""
    wire_map = build_wire_map({"name": n} for n in REAL_TOOL_NAMES)
    assert len(wire_map) == 16
    assert set(wire_map.values()) == set(REAL_TOOL_NAMES)  # surjective + injective
    assert set(wire_map) & set(REAL_TOOL_NAMES) == set()  # disjoint
    for real in REAL_TOOL_NAMES:
        assert wire_map[sanitize_name(real)] == real


def test_resolve_name_round_trip_and_identity_pass_through() -> None:
    """resolve(sanitize(n)) == n for all 16 real names; real dotted names and
    unknown/hallucinated names pass through UNCHANGED (identity), so a dotted
    emission from the model still reaches the real engine tool."""
    wire_map = build_wire_map({"name": n} for n in REAL_TOOL_NAMES)
    for real in REAL_TOOL_NAMES:
        assert resolve_name(sanitize_name(real), wire_map) == real
        assert resolve_name(real, wire_map) == real
    assert resolve_name("hallucinated_tool", wire_map) == "hallucinated_tool"
    assert resolve_name("npc.create.x", wire_map) == "npc.create.x"


def test_build_wire_map_fails_loud_on_collision() -> None:
    """A future engine registering both npc.create and npc_create must raise
    ValueError naming BOTH colliding names -- never a silent alias."""
    schemas = [{"name": "npc.create"}, {"name": "npc_create"}]
    with pytest.raises(ValueError) as excinfo:
        build_wire_map(schemas)
    message = str(excinfo.value)
    assert "npc.create" in message
    assert "npc_create" in message


def test_sanitize_schemas_copies_without_mutating() -> None:
    """sanitize_schemas returns shallow copies with the name replaced; every
    other key is untouched and the input schemas are never mutated."""
    schemas = [dict(schema) for schema in SCHEMAS]
    sanitized = sanitize_schemas(schemas)
    assert [s["name"] for s in sanitized] == ["dice_roll", "character_create"]
    for original, wire in zip(schemas, sanitized, strict=True):
        assert wire is not original
        assert wire["description"] == original["description"]
        assert wire["parameters"] == original["parameters"]
    # inputs untouched (the verbatim deps["tools"] list is the single source of truth)
    assert [s["name"] for s in schemas] == ["dice.roll", "character.create"]
    assert sanitize_schemas([]) == []


# --------------------------------------------------------------------------- #
# 2. Bind-leg round trip through the REAL compiled graph (Q4 item 2)
# --------------------------------------------------------------------------- #


def test_sanitized_bind_round_trip_through_compiled_graph() -> None:
    """Through the REAL compiled graph with the REAL LLMAdapter: the model
    binds SANITIZED schema copies (wire-safe names, description/parameters
    identical), and a scripted tool_call with the SANITIZED name reaches
    FakeEngine.call_tool as the REAL dotted name."""
    engine = FakeEngine()
    model = _ScriptedRecordingModel(
        responses=["unused"],
        script=[
            {
                "content": "Rolling for initiative.",
                "tool_calls": [
                    {
                        "name": "dice_roll",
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

    result = asyncio.run(graph.ainvoke(_graph_state("room-u5-bind")))

    assert result.get("error") == {}, f"llm_node fell into the error path: {result.get('error')}"
    bound_names = {t["name"] for t in model.bound_tools}
    assert bound_names == {"dice_roll", "character_create"}
    for tool in model.bound_tools:
        assert WIRE_NAME_RE.match(tool["name"]), f"bound name {tool['name']!r} is not wire-safe"
    # engine sees the REAL dotted name, resolved before execution
    assert engine.call_log == [("dice.roll", {"expression": "2d6"})], (
        f"the sanitized tool call must resolve to the real name at the engine, got {engine.call_log!r}"
    )
    tool_results = result.get("tool_results") or []
    assert len(tool_results) == 1
    assert tool_results[0]["tool"] == "dice.roll"  # tool_results carry REAL names
    assert result.get("done") is True


# --------------------------------------------------------------------------- #
# 3. Tier-hazard regression: resolve BEFORE get_tier (Q4 items 2-3)
# --------------------------------------------------------------------------- #


def test_resolve_before_tier_gated_leg_carries_real_name() -> None:
    """A GATED tool called by its SANITIZED name: pending_approvals must
    carry the REAL dotted name (proving resolve lands BEFORE get_tier -- a
    sanitized name reaching the dotted-keyed tier registry would silently
    degrade to AUTO and skip the approval gate entirely), and approve must
    execute through the engine with the REAL name (apply_dm_decision inherits
    real names via pending_approvals -- no change needed there)."""
    engine = FakeEngine()
    tg.set_dependencies(
        {
            "engine": engine,
            "adapter": None,
            "tiers": FakeTiers(),  # delegates to the REAL get_tier
            "tools": [dict(_CHARACTER_SCHEMA)],
            "checkpoint": None,
            "emitter": None,
        }
    )
    args = {"session_id": "session-1", "name": "Gnome"}
    state = {
        "room_id": "room-u5-gate",
        "phase": "ACTIVE",
        "response_tools": [{"name": "character_create", "args": args}],
        "pending_approvals": [],
        "tool_results": [],
        "dm_decision": None,
    }

    held = asyncio.run(tg.execute_tools(state))
    assert held["tool_results"] == [], "a GATED tool must not execute before approval"
    assert len(held["pending_approvals"]) == 1
    approval = held["pending_approvals"][0]
    assert approval["tool"] == "character.create", (
        "pending_approvals must carry the REAL dotted name (pre-tier resolution)"
    )

    approved = asyncio.run(
        tg.apply_dm_decision(
            {
                **state,
                "pending_approvals": held["pending_approvals"],
                "dm_decision": {"action": "approve", "approval_id": approval["approval_id"]},
            }
        )
    )
    assert engine.call_log == [("character.create", args)], (
        f"approve must execute the REAL engine name, got {engine.call_log!r}"
    )
    assert approved["tool_results"][0]["tool"] == "character.create"


def test_resolve_before_tier_auto_leg_carries_real_name() -> None:
    """An AUTO tool called by its SANITIZED name executes with the REAL name
    at the engine and lands in tool_results under the REAL name."""
    engine = FakeEngine()
    tg.set_dependencies(
        {
            "engine": engine,
            "adapter": None,
            "tiers": FakeTiers(),
            "tools": [dict(SCHEMAS[0])],  # dice.roll
            "checkpoint": None,
            "emitter": None,
        }
    )
    state = {
        "room_id": "room-u5-auto",
        "phase": "ACTIVE",
        "response_tools": [{"name": "dice_roll", "args": {"expression": "2d6"}}],
        "pending_approvals": [],
        "tool_results": [],
    }
    result = asyncio.run(tg.execute_tools(state))
    assert engine.call_log == [("dice.roll", {"expression": "2d6"})]
    assert result["tool_results"][0]["tool"] == "dice.roll"
    assert result["pending_approvals"] == []


# --------------------------------------------------------------------------- #
# 4. DEF-6: provider-body capture in the error record (Q4 item 5)
# --------------------------------------------------------------------------- #


class _ProviderError(Exception):
    """Exception shaped like openai.APIStatusError: .response.text and .body."""

    def __init__(
        self, message: str, text: str | None = None, body: object | None = None
    ) -> None:
        super().__init__(message)
        if text is not None:
            self.response = SimpleNamespace(text=text)
        if body is not None:
            self.body = body


def _adapter() -> LLMAdapter:
    """LLMAdapter without a real chat model (describe_error needs no model)."""
    return LLMAdapter(chat_model=object())  # type: ignore[arg-type]


def test_describe_error_captures_provider_body() -> None:
    """A provider-shaped exception appends the response body to str(exc)."""
    body = '{"error":{"message":"Function at index 0 has an invalid name: dice.roll"}}'
    exc = _ProviderError("Error code: 400 - Provider returned error", text=body)
    message = _adapter().describe_error(exc)
    assert message.startswith("Error code: 400 - Provider returned error")
    assert "invalid name: dice.roll" in message
    assert message.isascii()


def test_describe_error_truncates_body_to_500_chars() -> None:
    """The captured body snippet never exceeds 500 chars (a 600-char body
    with a tail marker must lose the tail)."""
    text = "x" * 600 + "TAILMARKER"
    message = _adapter().describe_error(_ProviderError("boom", text=text))
    assert "TAILMARKER" not in message
    assert "x" * 100 in message
    assert len(message) <= len("boom") + len(" | provider body: ") + 500


def test_describe_error_body_is_ascii_escaped() -> None:
    """Non-ASCII characters and control chars in a provider body are escaped
    (repo convention: ASCII-only strings); the result is pure ASCII."""
    text = '{"error":{"message":"chemin invalid\xe2\x80\x94 r\xe9essayer\x00\x07"}}'
    message = _adapter().describe_error(_ProviderError("boom", text=text))
    assert message.isascii()
    assert "\xe2" not in message  # raw UTF-8 continuation byte must not survive
    assert "\\xe2" in message or "\\u" in message or "chemin" in message


def test_describe_error_body_falls_back_to_parsed_body() -> None:
    """No .response (or empty text): the parsed .body dict is JSON-serialized."""
    exc = _ProviderError("boom", body={"error": {"code": "invalid_name"}})
    message = _adapter().describe_error(exc)
    assert "invalid_name" in message
    assert message.isascii()


def test_describe_error_plain_exception_unchanged() -> None:
    """Any exception WITHOUT a provider body keeps the exact str(exc)
    behavior (this is what keeps tests/test_harness_turn_graph.py:316,724,805
    green: a bare RuntimeError('model boom') must record exactly 'model boom')."""
    assert _adapter().describe_error(RuntimeError("model boom")) == "model boom"
    assert _adapter().describe_error(ValueError("nope")) == "nope"


def test_describe_error_never_raises_on_unreadable_body() -> None:
    """A .response whose .text access raises degrades to str(exc), never raises."""

    class _BrokenResponse:
        @property
        def text(self) -> str:
            raise RuntimeError("connection lost mid-read")

    exc = _ProviderError("model boom")
    exc.response = _BrokenResponse()
    assert _adapter().describe_error(exc) == "model boom"


def test_llm_node_error_record_captures_provider_body() -> None:
    """Node-level: an adapter WITH describe_error whose invoke raises a
    provider-shaped exception records the body fragment in state['error']
    (shape {stage, message} unchanged)."""

    class _RaisingBound:
        def __init__(self, exc: BaseException) -> None:
            self._exc = exc

        async def ainvoke(self, messages):
            raise self._exc

    class _DescribingAdapter:
        def __init__(self, exc: BaseException) -> None:
            self._exc = exc

        def bind_tools(self, tools):
            return _RaisingBound(self._exc)

        def extract_content(self, response):
            return None

        def describe_error(self, exc: BaseException) -> str:
            return LLMAdapter(chat_model=object()).describe_error(exc)  # type: ignore[arg-type]

    exc = _ProviderError(
        "Error code: 400 - Provider returned error",
        text='{"error":{"message":"invalid name dice.roll"}}',
    )
    tg.set_dependencies({"adapter": _DescribingAdapter(exc), "tools": [], "emitter": None})
    result = asyncio.run(
        tg.llm_node({"room_id": "room-u5-err", "phase": "ACTIVE", "context": {}})
    )
    error = result["error"]
    assert set(error) == {"stage", "message"}  # shape unchanged
    assert error["stage"] == "llm_node"
    assert "invalid name dice.roll" in error["message"]
    assert error["message"].isascii()


def test_llm_node_error_falls_back_without_describe_error() -> None:
    """Node-level: an injected adapter WITHOUT describe_error (the getattr
    probe) falls back to exactly str(exc) -- today's behavior, unchanged."""

    class _RaisingBound:
        async def ainvoke(self, messages):
            raise RuntimeError("model boom")

    class _PlainAdapter:
        def bind_tools(self, tools):
            return _RaisingBound()

        def extract_content(self, response):
            return None

    tg.set_dependencies({"adapter": _PlainAdapter(), "tools": [], "emitter": None})
    result = asyncio.run(
        tg.llm_node({"room_id": "room-u5-fallback", "phase": "ACTIVE", "context": {}})
    )
    assert result["error"] == {"stage": "llm_node", "message": "model boom"}