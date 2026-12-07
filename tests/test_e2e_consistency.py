"""E2E consistency test for the Dungeons & Talkies MCP engine.

Drives "The Crossroads" full session through the v1 tools and asserts that
every piece of state stays consistent across the session. Mirrors the proven
pattern in tests/test_engine.py: a synchronous ``env`` fixture (a fresh
``Store`` + ``FastMCP("test")`` + ``register_tools`` for all 16 tools), an
async ``_run`` closure driven with ``asyncio.run`` (no pytest-asyncio, no
asyncio_mode config), and on-disk reads with ``encoding="ascii"`` so
persistence is asserted independently of the tool return values.

ASCII only (enforced by the localdev ASCII check). No em-dashes are used.

The engine is the authoritative source for the envelopes, state model, and
event log this test asserts against. Where the design doc (docs/design/
e2e-test-design.md) and the engine differ, the engine wins and the deviation
is documented in the relevant test.
"""

import asyncio
import json
import os
import tempfile
from collections import Counter

import pytest
import yaml
from mcp.server.fastmcp import FastMCP

from engine.core.dice import engine
from engine.core.store import Store
from engine.mcp.server import register_tools

# -- Scenario constants ("The Crossroads") --------------------------------

WORLD_NAME = "Eldergarde"
SESSION_TITLE = "At the Crossroads"
COMBAT_NAME = "Ambush at the Crossroads"
SOCIAL_NAME = "The Innkeeper's Request"
KAELEN = "Ser Kaelen"
MIRA = "Mira Vane"
ODO = "Brother Odo"
HILDRA = "Old Hildra"
GRIK = "Grik the Brutish"
SNAG = "Snag"
WREN = "Wren"
RUNEBLADE = "Runeblade of Eldergarde"
SCROLL = "Scroll of Warding"


@pytest.fixture
def env():
    """Fresh store/server for one test (state persists across its calls)."""
    tmp = tempfile.mkdtemp()
    store = Store(tmp)
    server = FastMCP("test")
    register_tools(server, store)

    async def _run(name, args):
        return json.loads((await server.call_tool(name, args))[0].text)

    return store, server, _run


def _read_json(store, relpath):
    """Open store.root/relpath with ascii encoding and return json.load(...).

    Used for the JSON entity files (sessions and encounters) so their contents
    are verified on disk, independently of the tool return values.
    """
    with open(os.path.join(store.root, relpath), "r", encoding="ascii") as fh:
        return json.load(fh)


def _read_frontmatter(store, relpath):
    """Open a markdown entity file (ascii) and return its YAML frontmatter.

    Used for character/NPC sheets, which are stored as markdown (not JSON), so
    equipment and hp can be verified on disk independently of the tool returns.
    """
    with open(os.path.join(store.root, relpath), "r", encoding="ascii") as fh:
        text = fh.read()
    lines = text.splitlines()
    assert lines[0] == "---"
    end = lines.index("---", 1)
    return yaml.safe_load("\n".join(lines[1:end])) or {}


# -- Scenario builders -----------------------------------------------------


def _build_world_and_session(_run):
    """world.create + session.create; return (world_id, session_id)."""
    r = asyncio.run(
        _run("world.create", {"name": WORLD_NAME, "description": "The realm of the Crossroads", "system": "dnd5e"})
    )
    world_id = r["world_id"]
    r = asyncio.run(_run("session.create", {"world_id": world_id, "title": SESSION_TITLE}))
    session_id = r["session_id"]
    return world_id, session_id


def _create_pc(_run, session_id, name, cls, level, hp, ac):
    """character.create for a player character; return its char id."""
    r = asyncio.run(
        _run(
            "character.create",
            {
                "session_id": session_id,
                "name": name,
                "data": {"class": cls, "class_level": level, "hp_current": hp, "hp_max": hp, "ac": ac},
            },
        )
    )
    return r["character_id"]


def _create_npc(_run, world_id, session_id, name, data):
    """npc.create with explicit hp_current/hp_max; return its npc id."""
    r = asyncio.run(
        _run(
            "npc.create",
            {"world_id": world_id, "session_id": session_id, "name": name, "data": data},
        )
    )
    return r["npc_id"]


def _apply_hp(_run, entity_id, kind, hp_current):
    """Apply final hp to an entity sheet (character.update / npc.update)."""
    tool = "character.update" if kind == "character" else "npc.update"
    id_param = "character_id" if kind == "character" else "npc_id"
    return asyncio.run(_run(tool, {id_param: entity_id, "updates": {"hp_current": hp_current}}))


# -- Main session test: invariants 1-7 ------------------------------------


def test_crossroads_full_session_consistency(env):
    """Drive the full "Crossroads" session and assert invariants 1-7."""
    store, _server, _run = env

    # 1. World + session.
    world_id, session_id = _build_world_and_session(_run)

    # 2. Three player characters.
    kaelen = _create_pc(_run, session_id, KAELEN, "Fighter", 5, 44, 18)
    mira = _create_pc(_run, session_id, MIRA, "Wizard", 5, 28, 13)
    odo = _create_pc(_run, session_id, ODO, "Cleric", 5, 36, 16)

    # 3. Four NPCs (1 ally + 3 hostiles). hp_current/hp_max are passed
    # explicitly because they default to None on npc.create.
    hildra = _create_npc(
        _run, world_id, session_id, HILDRA, {"role": "innkeeper", "faction": "townsfolk", "hp_current": 12, "hp_max": 12}
    )
    grik = _create_npc(_run, world_id, session_id, GRIK, {"role": "captain", "hp_current": 32, "hp_max": 32, "ac": 13})
    snag = _create_npc(_run, world_id, session_id, SNAG, {"hp_current": 22, "hp_max": 22, "ac": 12})
    wren = _create_npc(_run, world_id, session_id, WREN, {"hp_current": 22, "hp_max": 22, "ac": 12})

    # 4. Combat encounter: Ambush at the Crossroads.
    r = asyncio.run(
        _run(
            "encounter.create",
            {
                "session_id": session_id,
                "name": COMBAT_NAME,
                "type": "combat",
                "location": "Mistwood Crossroads",
                "participants": {"player_characters": [kaelen, mira, odo], "hostile": [grik, snag, wren], "neutral": []},
            },
        )
    )
    enc_1 = r["encounter_id"]

    # 5. Ambush dice (Mira fireball) -- wires the dice tool mid-session.
    asyncio.run(_run("dice.roll", {"expression": "2d6"}))

    # 6. Apply final hp to the entity sheets (source of truth for the roster).
    _apply_hp(_run, snag, "npc", 0)
    _apply_hp(_run, wren, "npc", 9)
    _apply_hp(_run, grik, "npc", 5)
    _apply_hp(_run, mira, "character", 14)
    _apply_hp(_run, odo, "character", 0)

    # 7. Push the SAME values into the manual participant_state snapshot.
    asyncio.run(
        _run(
            "encounter.update",
            {
                "encounter_id": enc_1,
                "participant_updates": {
                    snag: {"hp_current": 0},
                    wren: {"hp_current": 9},
                    grik: {"hp_current": 5},
                    mira: {"hp_current": 14},
                    odo: {"hp_current": 0},
                },
            },
        )
    )

    # 8. Per-round dice (Kaelen flat, Wren disadvantage on Kaelen, Odo heal).
    asyncio.run(_run("dice.roll", {"expression": "1d20+7"}))
    asyncio.run(_run("dice.roll", {"expression": "1d20+4", "modifiers": {"disadvantage": True}}))
    asyncio.run(_run("dice.roll", {"expression": "1d8+2"}))

    # 9. Item findings -> character.equipment (no separate item model at MVP).
    asyncio.run(_run("character.update", {"character_id": kaelen, "updates": {"equipment": [RUNEBLADE]}}))
    asyncio.run(_run("character.update", {"character_id": mira, "updates": {"equipment": [SCROLL]}}))

    # 10. Complete the combat encounter.
    asyncio.run(_run("encounter.update", {"encounter_id": enc_1, "status": "completed"}))

    # Invariant 4 (part 1): current_encounter_id is NOT cleared on completion.
    session_disk = _read_json(store, f"sessions/{session_id}.json")
    assert session_disk["current_encounter_id"] == enc_1

    # 11. Social encounter: The Innkeeper's Request.
    r = asyncio.run(
        _run(
            "encounter.create",
            {
                "session_id": session_id,
                "name": SOCIAL_NAME,
                "type": "social",
                "location": "The Prancing Boar Inn",
                "participants": {"player_characters": [kaelen, mira, odo], "neutral": [hildra], "hostile": []},
            },
        )
    )
    enc_2 = r["encounter_id"]

    # Invariant 4 (part 2): after the new encounter is created, it is current.
    session_disk = _read_json(store, f"sessions/{session_id}.json")
    assert session_disk["current_encounter_id"] == enc_2

    # 12. Session note (Hildra hires the party).
    asyncio.run(_run("session.update", {"session_id": session_id, "updates": {"notes": "Hildra hires the party"}}))

    # 13. Complete the social encounter.
    asyncio.run(_run("encounter.update", {"encounter_id": enc_2, "status": "completed"}))

    # Re-read the session fresh after all mutations for the consistency asserts.
    session_disk = _read_json(store, f"sessions/{session_id}.json")

    # -- Invariant 1: roster mirrors sheets (tool + disk). --
    session = asyncio.run(_run("session.get", {"session_id": session_id}))["session"]
    roster = {entry["name"]: entry for entry in session["roster"]}
    assert set(roster) == {KAELEN, MIRA, ODO}
    assert roster[KAELEN] == {
        "id": kaelen,
        "name": KAELEN,
        "class": "Fighter",
        "level": 5,
        "hp": "44/44",
    }
    assert roster[MIRA] == {"id": mira, "name": MIRA, "class": "Wizard", "level": 5, "hp": "14/28"}
    assert roster[ODO] == {"id": odo, "name": ODO, "class": "Cleric", "level": 5, "hp": "0/36"}
    # Roster membership persisted on disk (independent of the tool return).
    assert set(session_disk["characters"]) == {kaelen, mira, odo}

    # -- Invariant 2: exact event sequence and counts. --
    events = session_disk["events"]
    assert events[0]["type"] == "session_started"
    assert events[-1]["type"] == "encounter_ended"
    counts = Counter(event["type"] for event in events)
    assert counts["character_created"] == 3
    assert counts["npc_created"] == 4
    assert counts["encounter_started"] == 2
    assert counts["note_added"] == 1
    assert counts["encounter_ended"] == 2
    # The damage updates are recorded (PC + NPC updated events present).
    assert counts["character_updated"] >= 1
    assert counts["npc_updated"] >= 1

    # -- Invariant 2 (ordering): structural events run in the engine's actual
    # order. The two encounters are sequential (each fully started and ended
    # before the next starts), so drop the interleaved damage events and lock
    # the remaining sequence.
    structural = [
        event["type"]
        for event in events
        if event["type"] not in ("character_updated", "npc_updated")
    ]
    assert structural == [
        "session_started",
        "character_created",
        "character_created",
        "character_created",
        "npc_created",
        "npc_created",
        "npc_created",
        "npc_created",
        "encounter_started",
        "encounter_ended",
        "encounter_started",
        "note_added",
        "encounter_ended",
    ]

    # -- Invariant 3: participant concat on each encounter_started event. --
    started = [event for event in events if event["type"] == "encounter_started"]
    assert started[0]["data"]["participant_ids"] == [kaelen, mira, odo, grik, snag, wren]
    assert started[1]["data"]["participant_ids"] == [kaelen, mira, odo, hildra]

    # -- Invariant 4 (part 3): encounter membership on disk. --
    enc_1_disk = _read_json(store, f"sessions/encounters/{enc_1}.json")
    assert enc_1_disk["participants"]["player_characters"] == [kaelen, mira, odo]
    assert enc_1_disk["participants"]["hostile"] == [grik, snag, wren]
    assert enc_1_disk["participants"]["neutral"] == []

    # -- Invariant 5: hp across sheet + snapshot + derived status. --
    enc_1_snapshot = enc_1_disk["participant_state"]
    assert enc_1_snapshot[snag] == {"hp_current": 0}
    assert enc_1_snapshot[wren] == {"hp_current": 9}
    assert enc_1_snapshot[grik] == {"hp_current": 5}
    assert enc_1_snapshot[mira] == {"hp_current": 14}
    assert enc_1_snapshot[odo] == {"hp_current": 0}
    # Sheet hp (via the read tools, which read the persisted sheets).
    assert asyncio.run(_run("npc.get", {"npc_id": snag}))["npc"]["hp_current"] == 0
    assert asyncio.run(_run("npc.get", {"npc_id": wren}))["npc"]["hp_current"] == 9
    assert asyncio.run(_run("npc.get", {"npc_id": grik}))["npc"]["hp_current"] == 5
    assert asyncio.run(_run("character.get", {"character_id": mira}))["character"]["hp_current"] == 14
    assert asyncio.run(_run("character.get", {"character_id": odo}))["character"]["hp_current"] == 0
    # character.list (session-scoped via the session's character index, so the
    # 3 session PCs are listed; NPCs are world entities and never indexed here).
    listed = asyncio.run(_run("character.list", {"session_id": session_id}))["characters"]
    listed = {entry["name"]: entry for entry in listed}
    assert set(listed) == {KAELEN, MIRA, ODO}
    assert listed[KAELEN]["hp"] == "44/44"
    assert listed[MIRA]["hp"] == "14/28"
    assert listed[ODO]["hp"] == "0/36"
    # Derived status: healthy / wounded / down.
    assert listed[KAELEN]["status"] == "healthy"
    assert listed[MIRA]["status"] == "wounded"
    assert listed[ODO]["status"] == "down"

    # -- Invariant 6: item findings on disk and still listed. --
    kaelen_sheet = _read_frontmatter(store, f"characters/{kaelen}.md")
    mira_sheet = _read_frontmatter(store, f"characters/{mira}.md")
    assert RUNEBLADE in kaelen_sheet["equipment"]
    assert SCROLL in mira_sheet["equipment"]
    # Both finders remain listed in character.list after the findings.
    assert KAELEN in listed
    assert MIRA in listed

    # -- Invariant 7: both encounters completed with outcome + event. --
    enc_2_disk = _read_json(store, f"sessions/encounters/{enc_2}.json")
    for disk in (enc_1_disk, enc_2_disk):
        assert disk["status"] == "completed"
        assert disk["ended_at"] is not None
    # The outcome "completed" is recorded in the encounter_ended event data
    # (the engine does not persist an outcome field on the encounter entity).
    ended = [event for event in events if event["type"] == "encounter_ended"]
    assert len(ended) == 2
    assert all(event["data"]["outcome"] == "completed" for event in ended)


# -- Negative paths: invariant 9 ------------------------------------------


def test_crossroads_negative_paths(env):
    """Assert the documented error paths (invariant 9) on a fresh store."""
    _store, _server, _run = env

    # A valid world + session are needed so the encounter type check is reached
    # (the engine validates session existence before the encounter type enum).
    _world_id, session_id = _build_world_and_session(_run)

    # encounter.create with an unknown type -> INVALID_ENCOUNTER_TYPE.
    r = asyncio.run(
        _run(
            "encounter.create",
            {
                "session_id": session_id,
                "name": "Bad Type",
                "type": "dragonfight",
                "location": "somewhere",
                "participants": {"player_characters": [], "hostile": [], "neutral": []},
            },
        )
    )
    assert r["error"]["code"] == "INVALID_ENCOUNTER_TYPE"

    # character.create against a missing session -> SESSION_NOT_FOUND.
    r = asyncio.run(_run("character.create", {"session_id": "session-bogus", "name": "Ghost", "data": {}}))
    assert r["error"]["code"] == "SESSION_NOT_FOUND"

    # world.get against a missing world -> WORLD_NOT_FOUND.
    r = asyncio.run(_run("world.get", {"world_id": "nope"}))
    assert r["error"]["code"] == "WORLD_NOT_FOUND"

    # npc.update against a missing npc -> NPC_NOT_FOUND.
    r = asyncio.run(_run("npc.update", {"npc_id": "nope", "updates": {"hp_current": 1}}))
    assert r["error"]["code"] == "NPC_NOT_FOUND"


# -- Dice: invariant 8 + seeded determinism -------------------------------


def test_crossroads_dice_determinism(env):
    """Confirm dice is wired through the tool and deterministic under a seed."""
    _store, _server, _run = env

    # Invariant 8 (structural, always true): the tool returns the canonical
    # envelope with total == sum(per-roll results) + flat.
    r = asyncio.run(_run("dice.roll", {"expression": "2d6+3"}))
    assert r["total"] == sum(roll["result"] for roll in r["rolls"]) + 3
    assert len(r["rolls"]) == 2
    for roll in r["rolls"]:
        assert set(roll.keys()) == {"die", "result"}

    # Seeded determinism: the engine roll is reproducible under a fixed seed.
    # NOTE: the dice MCP tool does not expose a seed (it builds random.Random(None),
    # seeded from system entropy), so a global random.seed() does not reach it.
    # Determinism is therefore asserted against the engine's seeded roll, which is
    # where the fixed-seed behavior actually lives.
    first = engine.roll("2d6+3", seed=42)
    second = engine.roll("2d6+3", seed=42)
    assert first["total"] == second["total"]
    assert first["rolls"] == second["rolls"]
