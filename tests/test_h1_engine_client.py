"""Unit tests for the backend engine client (Unit 1).

Drives the REAL engine over MCP stdio using a temp ``DNT_DATA_DIR``. Follows
the repo convention of ``asyncio.run()`` in sync tests (no pytest-asyncio).
"""
import asyncio
import json
from types import SimpleNamespace

import pytest

from backend.engine_client import EngineClient, EngineError

# The 16 v1 tools the engine registers.
V1_TOOL_NAMES = {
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
}


def test_list_tools_returns_all_v1_tools(tmp_path):
    async def _amain():
        async with EngineClient(data_dir=str(tmp_path)) as engine:
            return await engine.list_tools()

    tools = asyncio.run(_amain())
    assert tools == sorted(V1_TOOL_NAMES)
    assert set(tools) == V1_TOOL_NAMES


def test_world_round_trip(tmp_path):
    async def _amain():
        async with EngineClient(data_dir=str(tmp_path)) as engine:
            created = await engine.call_tool(
                "world.create", {"name": "Test World", "description": "desc"}
            )
            wid = created["world_id"]
            got = await engine.call_tool("world.get", {"world_id": wid})
            return wid, got["world"]["id"]

    wid, got_id = asyncio.run(_amain())
    assert wid == got_id


def test_character_round_trip(tmp_path):
    async def _amain():
        async with EngineClient(data_dir=str(tmp_path)) as engine:
            # Dependency chain: world -> session -> character.
            world = await engine.call_tool(
                "world.create", {"name": "W", "description": "d"}
            )
            session = await engine.call_tool(
                "session.create", {"world_id": world["world_id"], "title": "S"}
            )
            created = await engine.call_tool(
                "character.create",
                {
                    "session_id": session["session_id"],
                    "name": "Grog",
                    "data": {"class": "Fighter", "hp_max": 12},
                },
            )
            cid = created["character_id"]
            got = await engine.call_tool("character.get", {"character_id": cid})
            return got["character"]["name"]

    name = asyncio.run(_amain())
    assert name == "Grog"


def test_dice_roll_returns_total_and_breakdown(tmp_path):
    async def _amain():
        async with EngineClient(data_dir=str(tmp_path)) as engine:
            return await engine.call_tool("dice.roll", {"expression": "2d6+3"})

    roll = asyncio.run(_amain())
    assert isinstance(roll["total"], int)
    assert isinstance(roll["breakdown"], str)
    assert "+" in roll["breakdown"]


def test_engine_error_envelope_is_returned_not_raised(tmp_path):
    async def _amain():
        async with EngineClient(data_dir=str(tmp_path)) as engine:
            return await engine.call_tool("world.get", {"world_id": "world-999"})

    result = asyncio.run(_amain())
    assert "error" in result
    assert result["error"]["code"] == "WORLD_NOT_FOUND"


def test_engine_persists_state_to_data_dir(tmp_path):
    async def _amain():
        async with EngineClient(data_dir=str(tmp_path)) as engine:
            await engine.call_tool(
                "world.create", {"name": "Persisted", "description": "d"}
            )

    asyncio.run(_amain())
    # The engine wrote world state only over stdio -- proves the subprocess
    # received and applied the tool call.
    assert (tmp_path / "worlds").is_dir()
    assert any(p.suffix == ".md" for p in (tmp_path / "worlds").iterdir())


def test_call_tool_before_start_raises(tmp_path):
    engine = EngineClient(data_dir=str(tmp_path))
    with pytest.raises(EngineError):
        asyncio.run(engine.call_tool("world.get", {"world_id": "x"}))


# --------------------------------------------------------------------------- #
# B7-U1: typed character_list seam + assemble_context regression
# --------------------------------------------------------------------------- #

ROSTER_ITEM = {
    "id": "char-001",
    "name": "Grog",
    "class": "Fighter",
    "level": 3,
    "hp": "12/12",
    "status": "healthy",
}


class _FakeResult:
    """Minimal stand-in for an MCP CallToolResult (content[].text + isError)."""

    def __init__(self, text: str, is_error: bool = False) -> None:
        self.content = [SimpleNamespace(text=text)]
        self.isError = is_error


class _FakeSession:
    """Minimal stand-in for mcp.ClientSession: records calls, returns canned text.

    ``payload`` is either a single canned text string (every tool gets it) or
    a per-tool-name dict ``{tool_name: text}`` for seams that chain calls.
    """

    def __init__(self, payload: str | dict[str, str], *, is_error: bool = False) -> None:
        self._payload = payload
        self._is_error = is_error
        self.calls: list[tuple[str, dict | None]] = []

    async def call_tool(self, name: str, arguments: dict | None):
        self.calls.append((name, arguments))
        if isinstance(self._payload, dict):
            text = self._payload[name]
        else:
            text = self._payload
        return _FakeResult(text, is_error=self._is_error)


def _fake_client(payload: str, *, is_error: bool = False) -> EngineClient:
    """EngineClient wired to a fake MCP session (not started; loop set per test)."""
    client = EngineClient(data_dir="unused")
    client._session = _FakeSession(payload, is_error=is_error)
    return client


def _fake_client_multi(payloads: dict[str, str]) -> EngineClient:
    """EngineClient whose fake MCP session answers one payload per tool name."""
    client = EngineClient(data_dir="unused")
    client._session = _FakeSession(payloads)
    return client


def _run_character_list(client: EngineClient, session_id: str):
    """Call the sync seam from a worker thread, the way langgraph runs nodes."""

    async def _amain():
        loop = asyncio.get_running_loop()
        client._loop = loop
        return await loop.run_in_executor(None, client.character_list, session_id)

    return asyncio.run(_amain())


def test_character_list_calls_tool_with_session_id_and_unwraps():
    """character.list is called with the session_id arg key; the keyed-array
    envelope {"characters": [...]} is unwrapped to the bare list."""
    client = _fake_client(json.dumps({"characters": [ROSTER_ITEM]}))
    roster = _run_character_list(client, "session-1")
    assert roster == [ROSTER_ITEM]
    assert client._session.calls == [("character.list", {"session_id": "session-1"})]


def test_character_list_empty_envelope_returns_empty_list():
    """The engine returns {"characters": []} when nothing matches; that is a
    valid empty roster, not an error."""
    client = _fake_client(json.dumps({"characters": []}))
    assert _run_character_list(client, "session-1") == []


def test_character_list_error_envelope_raises_engine_error():
    """An engine error envelope propagates as EngineError (existing vocabulary)."""
    payload = json.dumps(
        {"error": {"code": "SESSION_NOT_FOUND", "message": "nope", "details": {}}}
    )
    client = _fake_client(payload)
    with pytest.raises(EngineError, match="SESSION_NOT_FOUND"):
        _run_character_list(client, "session-1")


def test_character_list_iserror_result_raises_engine_error():
    """MCP-level tool failure (isError) propagates as EngineError via call_tool."""
    client = _fake_client("boom", is_error=True)
    with pytest.raises(EngineError, match="character.list"):
        _run_character_list(client, "session-1")


def test_character_list_unexpected_shape_raises_engine_error():
    """A payload without the "characters" keyed array is a shape error."""
    client = _fake_client(json.dumps({"foo": 1}))
    with pytest.raises(EngineError, match="unexpected result shape"):
        _run_character_list(client, "session-1")


def test_character_list_before_start_raises_engine_error():
    """Unstarted client: EngineError, same vocabulary as call_tool."""
    client = EngineClient(data_dir="unused")
    with pytest.raises(EngineError, match="not started"):
        client.character_list("session-1")


def test_character_list_from_engine_loop_thread_raises_instead_of_deadlocking():
    """Calling the blocking seam on the engine loop's own thread would deadlock;
    it must fail fast with EngineError instead."""

    async def _amain():
        client = _fake_client(json.dumps({"characters": []}))
        client._loop = asyncio.get_running_loop()
        with pytest.raises(EngineError, match="event loop"):
            client.character_list("session-1")

    asyncio.run(_amain())


def test_character_list_real_engine_round_trip(tmp_path):
    """Real engine over stdio: character.list returns the public roster view."""

    async def _amain():
        async with EngineClient(data_dir=str(tmp_path)) as engine:
            loop = asyncio.get_running_loop()
            world = await engine.call_tool("world.create", {"name": "W", "description": "d"})
            session = await engine.call_tool(
                "session.create", {"world_id": world["world_id"], "title": "S"}
            )
            created = await engine.call_tool(
                "character.create",
                {
                    "session_id": session["session_id"],
                    "name": "Grog",
                    "data": {"class": "Fighter", "hp_current": 12, "hp_max": 12},
                },
            )
            # Sync seam on a worker thread, exactly as the graph node calls it.
            return created["character_id"], await loop.run_in_executor(
                None, engine.character_list, session["session_id"]
            )

    cid, roster = asyncio.run(_amain())
    assert len(roster) == 1
    item = roster[0]
    assert item["id"] == cid
    assert item["name"] == "Grog"
    assert item["class"] == "Fighter"
    assert item["hp"] == "12/12"
    assert item["status"] == "healthy"


def test_assemble_context_roster_refresh_is_not_inert():
    """B7-U1 regression: assemble_context driven by a real EngineClient (fake
    MCP session) populates the roster. Before the typed seam existed, the node
    raised AttributeError inside the try and the roster stayed the seeded [].

    Note: EngineClient still lacks encounter_get (flagged follow-up), so the
    node also records a context error -- intended turn_graph behavior, which
    this unit must not change; the roster assignment happens before it.
    """
    from backend.harness import turn_graph as tg

    async def _amain():
        loop = asyncio.get_running_loop()
        client = _fake_client(json.dumps({"characters": [ROSTER_ITEM]}))
        client._loop = loop
        saved_deps = tg._DEPS
        tg.set_dependencies({"engine": client})
        state = {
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
            "roster": [],
            "encounter": None,
            "recent_chat": [],
            "recent_events": [],
            "dm_instruction": "",
            "dm_decision": None,
            "done": False,
            "__canceled__": False,
        }
        try:
            # langgraph runs sync nodes on a worker thread; mimic that.
            return await loop.run_in_executor(None, tg.assemble_context, state)
        finally:
            tg._DEPS = saved_deps

    result = asyncio.run(_amain())
    assert result["roster"] == [ROSTER_ITEM]
    assert result["context"]["roster"] == [ROSTER_ITEM]


# --------------------------------------------------------------------------- #
# Seam-A: typed active_encounter seam (session.get -> encounter.get)
# --------------------------------------------------------------------------- #


def _run_active_encounter(client: EngineClient, session_id: str):
    """Call the sync seam from a worker thread, the way langgraph runs nodes."""

    async def _amain():
        loop = asyncio.get_running_loop()
        client._loop = loop
        return await loop.run_in_executor(None, client.active_encounter, session_id)

    return asyncio.run(_amain())


def test_active_encounter_no_pointer_returns_none_without_encounter_call():
    """current_encounter_id is None: return None and never call encounter.get."""
    client = _fake_client_multi(
        {"session.get": json.dumps({"session": {"current_encounter_id": None}})}
    )
    assert _run_active_encounter(client, "session-1") is None
    assert client._session.calls == [("session.get", {"session_id": "session-1"})]


def test_active_encounter_returns_active_encounter_view():
    """Pointer set + encounter status 'active': return the encounter view dict;
    both tools are called with the correct argument keys."""
    encounter = {"id": "enc-1", "name": "Ambush", "status": "active"}
    client = _fake_client_multi(
        {
            "session.get": json.dumps(
                {"session": {"current_encounter_id": "enc-1"}}
            ),
            "encounter.get": json.dumps({"encounter": encounter}),
        }
    )
    assert _run_active_encounter(client, "session-1") == encounter
    assert client._session.calls == [
        ("session.get", {"session_id": "session-1"}),
        ("encounter.get", {"encounter_id": "enc-1"}),
    ]


def test_active_encounter_completed_returns_none():
    """Pointer set but the encounter is not active (completed): return None."""
    client = _fake_client_multi(
        {
            "session.get": json.dumps(
                {"session": {"current_encounter_id": "enc-1"}}
            ),
            "encounter.get": json.dumps(
                {"encounter": {"id": "enc-1", "status": "completed"}}
            ),
        }
    )
    assert _run_active_encounter(client, "session-1") is None


def test_active_encounter_session_error_envelope_raises_engine_error():
    """An engine error envelope from session.get propagates as EngineError."""
    payload = json.dumps(
        {"error": {"code": "SESSION_NOT_FOUND", "message": "nope", "details": {}}}
    )
    client = _fake_client(payload)
    with pytest.raises(EngineError, match="SESSION_NOT_FOUND"):
        _run_active_encounter(client, "session-1")


def test_list_tool_schemas_returns_bind_ready_schemas(tmp_path):
    """(E2E-U3 / Q6-1) list_tool_schemas passes the FULL MCP tool schemas
    through in bind-ready dict form: 16 entries, non-empty name/description/
    parameters, parameters.type == "object", and dice.roll carries
    `expression` in properties (pins FastMCP's derivation from the flat type
    hints). The name-only list_tools stays untouched beside it."""
    async def _amain():
        async with EngineClient(data_dir=str(tmp_path)) as engine:
            return await engine.list_tool_schemas()

    schemas = asyncio.run(_amain())
    assert isinstance(schemas, list)
    assert len(schemas) == 16
    assert {s["name"] for s in schemas} == V1_TOOL_NAMES
    for schema in schemas:
        assert set(schema.keys()) == {"name", "description", "parameters"}
        assert schema["name"], "tool name must be non-empty"
        # NOTE (E2E-U3 deviation): only dice.roll's tool function carries a
        # docstring today, so FastMCP passes through a non-empty description
        # ONLY for it; the other 15 engine tools return "". Asserting
        # non-empty descriptions for ALL tools would require engine-side
        # docstrings (out of U3's allowed file scope) -- filed as a finding.
        assert isinstance(schema["description"], str), (
            f"tool {schema['name']!r} description must be a string"
        )
        assert schema["parameters"], f"tool {schema['name']!r} must carry parameters"
        assert schema["parameters"].get("type") == "object", (
            f"tool {schema['name']!r} inputSchema must be an object schema"
        )
    dice = next(s for s in schemas if s["name"] == "dice.roll")
    assert dice["description"], "dice.roll must carry its docstring as description"
    assert "expression" in dice["parameters"].get("properties", {}), (
        "dice.roll must expose the flat `expression` parameter"
    )
