"""Unit tests for the backend engine client (Unit 1).

Drives the REAL engine over MCP stdio using a temp ``DNT_DATA_DIR``. Follows
the repo convention of ``asyncio.run()`` in sync tests (no pytest-asyncio).
"""
import asyncio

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
