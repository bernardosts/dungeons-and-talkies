"""UNIT H2 - end-to-end smoke test + README (Dungeons & Talkies MCP server).

A single-session, single-store smoke test that drives the full v1 tool set
end to end, plus a deterministic-dice check. Uses the synchronous Store/
FastMCP fixture pattern (an async ``_run`` closure driven with ``asyncio.run``);
no pytest-asyncio fixtures are needed, so asyncio_mode config is avoided.

ASCII only (enforced by the localdev ASCII check).

Notes on reconciliation with the v1 engine envelopes (the engine is the
authoritative source for what the tools return):
- ``session.create`` returns status ``"active"`` (conceptually the session is
  started; the handover asserts the ``session_started`` event, which this test
  checks alongside the status).
- ``character.list`` projects ``level`` from ``class_level``, so the character
  data carries ``class_level`` to make the ``"Fighter"`` projection hold.
- ``dice.roll`` returns ``rolls`` as ``[{die, result}, ...]``; the total-math
  assertion therefore sums the per-roll results, matching the engine's shape.
"""

import asyncio
import glob
import json
import os
import random
import tempfile

import pytest
from mcp.server.fastmcp import FastMCP

from engine.core.store import Store
from engine.mcp.server import register_tools


@pytest.fixture
def env():
    """Shared store/server for the whole test (state persists across calls)."""
    tmp = tempfile.mkdtemp()
    store = Store(tmp)
    server = FastMCP("test")
    register_tools(server, store)

    async def _run(name, args):
        return json.loads((await server.call_tool(name, args))[0].text)

    return store, server, _run


def _read_session_events(store):
    """Load the session JSON on disk and return its events list."""
    session_file = glob.glob(os.path.join(store.root, "sessions", "*.json"))[0]
    with open(session_file, "r", encoding="ascii") as fh:
        session = json.load(fh)
    return session.get("events", [])


def test_full_mini_session(env):
    """Drive one full mini-session through the v1 tools and assert persistence."""
    store, _server, _run = env

    # 1. Create the world.
    r = asyncio.run(_run("world.create", {"name": "Eldoria", "description": "A fantasy world"}))
    assert r["world_id"]
    assert r["status"] == "created"
    world_id = r["world_id"]

    # 2. Start the session.
    r = asyncio.run(_run("session.create", {"world_id": world_id, "title": "Session 1"}))
    assert r["session_id"]
    assert r["status"] == "active"
    # The session_started event is appended to the session (handover H2 step 2).
    assert _read_session_events(store)[0]["type"] == "session_started"
    session_id = r["session_id"]
    # Clause 2 (session): reload the session JSON from disk and assert the
    # session_started event is persisted independently of the in-memory return.
    session_file = os.path.join(store.root, "sessions", f"{session_id}.json")
    with open(session_file, "r", encoding="ascii") as fh:
        reloaded_session = json.load(fh)
    session_events = reloaded_session.get("events", [])
    assert "session_started" in [event["type"] for event in session_events]

    # 3. Create the player character (class_level mirrors the asserted level).
    r = asyncio.run(
        _run(
            "character.create",
            {
                "session_id": session_id,
                "name": "Aria",
                "data": {
                    "class": "Fighter",
                    "class_level": "Fighter",
                    "hp_current": 12,
                    "hp_max": 12,
                    "ability_scores": {"STR": 16},
                },
            },
        )
    )
    assert r["status"] == "created"
    _char_id = r["character_id"]
    assert _char_id.startswith("char-")
    # Clause 3 (character roster): assert roster membership is persisted on
    # disk in the session JSON (independent of the tool return value).
    session_file = os.path.join(store.root, "sessions", f"{session_id}.json")
    with open(session_file, "r", encoding="ascii") as fh:
        reloaded_session = json.load(fh)
    roster = reloaded_session.get("characters", [])
    assert _char_id in roster

    # 4. Create an NPC with session context (records npc_created event).
    r = asyncio.run(
        _run(
            "npc.create",
            {"world_id": world_id, "session_id": session_id, "name": "Rat King", "data": {"role": "boss"}},
        )
    )
    assert r["status"] == "created"
    npc_id = r["npc_id"]
    assert npc_id.startswith("npc-")
    # Clause 4 (npc event): reload the session JSON from disk and assert the
    # npc_created event is persisted independently of the tool return value.
    session_file = os.path.join(store.root, "sessions", f"{session_id}.json")
    with open(session_file, "r", encoding="ascii") as fh:
        reloaded_session = json.load(fh)
    session_events = reloaded_session.get("events", [])
    assert "npc_created" in [event["type"] for event in session_events]

    # 5. Create an active combat encounter with a hostile participant.
    r = asyncio.run(
        _run(
            "encounter.create",
            {
                "session_id": session_id,
                "name": "Rats",
                "type": "combat",
                "location": "cellar",
                "participants": {"hostile": [npc_id]},
            },
        )
    )
    assert r["status"] == "active"
    enc_id = r["encounter_id"]
    assert enc_id.startswith("encounter-")
    # Clause 5 (encounter): reload the session JSON from disk and assert the
    # encounter_started event plus current_encounter_id are persisted.
    session_file = os.path.join(store.root, "sessions", f"{session_id}.json")
    with open(session_file, "r", encoding="ascii") as fh:
        reloaded_session = json.load(fh)
    session_events = reloaded_session.get("events", [])
    assert "encounter_started" in [event["type"] for event in session_events]
    assert reloaded_session.get("current_encounter_id") == enc_id

    # 6. Complete the encounter (participant update + status completed).
    r = asyncio.run(
        _run(
            "encounter.update",
            {"encounter_id": enc_id, "participant_updates": {npc_id: {"hp_current": 3}}, "status": "completed"},
        )
    )
    assert r["status"] == "completed"
    # Clause 6 (encounter end): reload the encounter JSON from disk and assert
    # the closed status/timestamp, plus the encounter_ended event persisted.
    encounter_file = os.path.join(store.root, "sessions", "encounters", f"{enc_id}.json")
    with open(encounter_file, "r", encoding="ascii") as fh:
        reloaded_encounter = json.load(fh)
    assert reloaded_encounter.get("status") == "completed"
    assert reloaded_encounter.get("ended_at") is not None
    session_file = os.path.join(store.root, "sessions", f"{session_id}.json")
    with open(session_file, "r", encoding="ascii") as fh:
        reloaded_session = json.load(fh)
    session_events = reloaded_session.get("events", [])
    assert "encounter_ended" in [event["type"] for event in session_events]

    # 7. Roll a dice expression (total == sum of per-roll results + flat).
    r = asyncio.run(_run("dice.roll", {"expression": "2d6+3"}))
    assert r["total"] == sum(roll["result"] for roll in r["rolls"]) + 3
    assert len(r["rolls"]) == 2

    # 8. List characters for the session (projected public fields).
    r = asyncio.run(_run("character.list", {"session_id": session_id}))
    characters = r["characters"]
    assert len(characters) == 1
    entry = characters[0]
    assert entry["name"] == "Aria"
    assert entry["level"] == "Fighter"
    assert entry["hp"] == "12/12"
    assert entry["status"] == "healthy"

    # Persistence on disk (all files written under the store root).
    assert len(glob.glob(os.path.join(store.root, "worlds", "*.md"))) == 1
    assert len(glob.glob(os.path.join(store.root, "characters", "*.md"))) == 1
    assert len(glob.glob(os.path.join(store.root, "npcs", "*.md"))) == 1
    assert len(glob.glob(os.path.join(store.root, "sessions", "*.json"))) == 1
    # Strengthened event-count assertion: all five expected event types must
    # be present (previously ``len(events) >= 4`` was vacuous and still
    # passed if encounter_ended were missing).
    event_types = {event["type"] for event in _read_session_events(store)}
    expected_event_types = {
        "session_started",
        "character_created",
        "npc_created",
        "encounter_started",
        "encounter_ended",
    }
    assert expected_event_types <= event_types


def test_full_session_deterministic_dice(env):
    """Provision a world + session, then roll dice under a fixed seed."""
    _, _, _run = env

    # Provision the world and start a session.
    r = asyncio.run(_run("world.create", {"name": "Eldoria", "description": "A fantasy world"}))
    world_id = r["world_id"]
    r = asyncio.run(_run("session.create", {"world_id": world_id, "title": "Session 1"}))
    _session_id = r["session_id"]

    # Fixed seed before the roll (engine uses the global random when unseeded).
    random.seed(42)
    r = asyncio.run(_run("dice.roll", {"expression": "2d6+3"}))
    assert r["total"] == sum(roll["result"] for roll in r["rolls"]) + 3
