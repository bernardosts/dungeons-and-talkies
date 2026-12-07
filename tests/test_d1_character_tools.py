"""Tests for UNIT D1 (character tools): create, get, update, list.

Uses the FastMCP call_tool pattern (async, content[0].text is JSON) through
the _env helper. The store is reused across calls within a test.
"""

import asyncio
import glob
import json
import os
import tempfile

from mcp.server.fastmcp import FastMCP

from engine.core.persistence.markdown import read_markdown
from engine.core.store import Store
from engine.mcp.tools import character_tools, npc_tools


def _env(modules=(character_tools,)):
    """Build an isolated Store + FastMCP with the tools registered once.

    Returns (store, run) where run(name, args) calls the tool through
    FastMCP (async), parses the JSON result block, and returns the dict.
    """
    tmp = tempfile.mkdtemp()
    store = Store(tmp)
    server = FastMCP("test")
    for module in modules:
        module.register(server, store)

    async def _run(name, args):
        return json.loads((await server.call_tool(name, args))[0].text)

    return store, _run


def _call(run, name, args):
    """Invoke the async tool helper and return the parsed JSON result."""
    return asyncio.run(run(name, args))


def test_character_create_get_roundtrip():
    store, run = _env()
    store.save_session(
        "session-1",
        {"id": "session-1", "world_id": "world-1", "characters": [], "events": [], "notes": ""},
    )

    result = _call(run, "character.create", {
        "session_id": "session-1",
        "name": "Aria",
        "data": {"class": "wizard", "hp_current": 10, "hp_max": 10, "ability_scores": {}},
    })
    character_id = result["character_id"]
    assert character_id.startswith("char-")
    assert result["status"] == "created"
    assert result["type"] == "player_character"

    # The character sheet must exist on disk with a matching id.
    char_files = glob.glob(os.path.join(store.root, "characters", "*.md"))
    assert any(os.path.basename(path) == f"{character_id}.md" for path in char_files)
    frontmatter, _ = read_markdown(store.character_path(character_id))
    assert frontmatter["id"] == character_id
    assert frontmatter["name"] == "Aria"
    assert frontmatter["session_id"] == "session-1"

    # get returns the character under a single-entity envelope.
    got = _call(run, "character.get", {"character_id": character_id})
    assert got["character"]["id"] == character_id

    # The character is registered in the session's character list.
    session = store.get_session("session-1")
    assert character_id in session["characters"]

    # A character_created event exists in the session's event log.
    events = store.get_session("session-1")["events"]
    assert any(event["type"] == "character_created" for event in events)
    created_event = next(event for event in events if event["type"] == "character_created")
    assert created_event["data"]["character_id"] == character_id


def test_character_update_changes_and_event():
    store, run = _env()
    store.save_session(
        "session-1",
        {"id": "session-1", "world_id": "world-1", "characters": [], "events": [], "notes": ""},
    )
    created = _call(run, "character.create", {
        "session_id": "session-1",
        "name": "Bella",
        "data": {"class": "rogue", "hp_current": 8, "hp_max": 8, "ability_scores": {}},
    })
    character_id = created["character_id"]

    updated = _call(run, "character.update", {"character_id": character_id, "updates": {"hp_current": 5}})
    assert updated["updated_fields"] == ["hp_current"]

    # A character_updated event exists in the session's event log.
    events = store.get_session("session-1")["events"]
    updated_events = [event for event in events if event["type"] == "character_updated"]
    assert len(updated_events) >= 1
    assert "hp_current" in updated_events[-1]["data"]["updated_fields"]
    assert updated_events[-1]["data"]["changes"]["hp_current"]["after"] == 5


def test_character_list_projects_public_fields():
    store, run = _env()
    store.save_session(
        "session-1",
        {"id": "session-1", "world_id": "world-1", "characters": [], "events": [], "notes": ""},
    )

    _call(run, "character.create", {
        "session_id": "session-1",
        "name": "Aria",
        "data": {"class": "wizard", "class_level": 3, "hp_current": 10, "hp_max": 10, "ability_scores": {}},
    })
    _call(run, "character.create", {
        "session_id": "session-1",
        "name": "Grog",
        "data": {"class": "fighter", "class_level": 2, "hp_current": 0, "hp_max": 10, "ability_scores": {}},
    })
    _call(run, "character.create", {
        "session_id": "session-1",
        "name": "Thief",
        "data": {"class": "rogue", "class_level": 1, "hp_current": 3, "hp_max": 10, "ability_scores": {}},
    })

    listed = _call(run, "character.list", {"session_id": "session-1"})
    entries = listed["characters"]
    assert len(entries) == 3

    healthy = next(entry for entry in entries if entry["status"] == "healthy")
    assert healthy["level"] == 3
    assert healthy["hp"] == "10/10"

    down = next(entry for entry in entries if entry["status"] == "down")
    assert down["hp"] == "0/10"

    wounded = next(entry for entry in entries if entry["status"] == "wounded")
    assert wounded["hp"] == "3/10"


# ---------------------------------------------------------------------------
# Scoping break-tests (wire-freeze S1): character.list must scope by the
# session's character index, never leak across sessions, and fail explicitly
# on unknown ids instead of silently scanning the global directories.
# ---------------------------------------------------------------------------


def _seed_session(store, session_id: str, world_id: str):
    """Persist a minimal session record for the scoping tests."""
    store.save_session(
        session_id,
        {"id": session_id, "world_id": world_id, "characters": [], "events": [], "notes": ""},
    )


def test_character_list_session_scope_no_cross_session_leak():
    """Break-test: character.list(session_id=A) returns exactly A's PCs.

    Two sessions with two PCs each; listing session A must never include
    session B's characters (the pre-fix global scan leaked both).
    """
    store, run = _env()
    _seed_session(store, "session-a", "world-1")
    _seed_session(store, "session-b", "world-2")

    a_ids = set()
    b_ids = set()
    for name in ("Aria", "Grog"):
        r = _call(run, "character.create", {"session_id": "session-a", "name": name})
        a_ids.add(r["character_id"])
    for name in ("Bella", "Thief"):
        r = _call(run, "character.create", {"session_id": "session-b", "name": name})
        b_ids.add(r["character_id"])

    listed = _call(run, "character.list", {"session_id": "session-a"})
    ids = {entry["id"] for entry in listed["characters"]}
    assert ids == a_ids
    assert ids.isdisjoint(b_ids)


def test_character_list_unknown_session_returns_SESSION_NOT_FOUND():
    """Break-test: an unknown session_id yields the explicit SESSION_NOT_FOUND
    envelope -- never a silent empty result, never a global dump."""
    store, run = _env()
    _seed_session(store, "session-a", "world-1")
    _call(run, "character.create", {"session_id": "session-a", "name": "Aria"})

    result = _call(run, "character.list", {"session_id": "session-ghost"})
    assert result["error"]["code"] == "SESSION_NOT_FOUND"


def test_character_list_empty_session_returns_empty_characters():
    """Break-test: a session with no characters lists as {characters: []},
    even when other sessions' characters exist in the global store."""
    store, run = _env()
    _seed_session(store, "session-empty", "world-1")
    _seed_session(store, "session-a", "world-2")
    _call(run, "character.create", {"session_id": "session-a", "name": "Aria"})

    listed = _call(run, "character.list", {"session_id": "session-empty"})
    assert listed == {"characters": []}


def _seed_world_entities(store, run, world_id: str, prefix: str):
    """Create one PC (via a session in the world) and one NPC in the world."""
    store.save_world(world_id, {"id": world_id, "name": world_id, "type": "world"})
    session_id = f"session-{prefix}"
    _seed_session(store, session_id, world_id)
    char = _call(run, "character.create", {"session_id": session_id, "name": f"PC-{prefix}"})
    npc_id = f"npc-{prefix}"
    store.save_npc(
        npc_id,
        {
            "id": npc_id,
            "name": f"NPC-{prefix}",
            "type": "npc",
            "world_id": world_id,
            "session_id": None,
            "hp_current": 5,
            "hp_max": 10,
        },
    )
    return char["character_id"], npc_id


def test_character_list_world_path_field_filters_characters_and_npcs():
    """Break-test: character.list(world_id=W) returns ONLY W's characters and
    NPCs, filtered by the entity world_id field (not by directory)."""
    store, run = _env(modules=(character_tools, npc_tools))
    w1_char, w1_npc = _seed_world_entities(store, run, "world-1", "one")
    _seed_world_entities(store, run, "world-2", "two")

    listed = _call(run, "character.list", {"world_id": "world-1"})
    ids = {entry["id"] for entry in listed["characters"]}
    assert ids == {w1_char, w1_npc}


def test_character_list_world_path_type_filter_still_applies():
    """Break-test: the type filter applies on the world path, combined with
    the world field filter (no entity from another world may appear)."""
    store, run = _env(modules=(character_tools, npc_tools))
    w1_char, w1_npc = _seed_world_entities(store, run, "world-1", "one")
    _seed_world_entities(store, run, "world-2", "two")

    npcs = _call(run, "character.list", {"world_id": "world-1", "type": "npc"})
    assert {entry["id"] for entry in npcs["characters"]} == {w1_npc}

    pcs = _call(run, "character.list", {"world_id": "world-1", "type": "player_character"})
    assert {entry["id"] for entry in pcs["characters"]} == {w1_char}


def test_character_list_session_index_skips_unresolvable_entry():
    """Break-test: a corrupt session index entry (id that resolves to no
    character sheet) is skipped defensively; the rest of the session's
    characters are listed -- and other sessions' characters never leak."""
    store, run = _env()
    _seed_session(store, "session-a", "world-1")
    _seed_session(store, "session-b", "world-2")
    aria = _call(run, "character.create", {"session_id": "session-a", "name": "Aria"})
    grog = _call(run, "character.create", {"session_id": "session-a", "name": "Grog"})
    bella = _call(run, "character.create", {"session_id": "session-b", "name": "Bella"})

    # Manually corrupt session A's index with two junk entries: a ghost id
    # (resolves to no sheet) and a malformed sheet (unparseable frontmatter).
    # Session B's character exists on disk but NOT in A's index, so it must
    # never appear (the index is the listing authority).
    os.makedirs(os.path.dirname(store.character_path("char-corrupt")), exist_ok=True)
    with open(store.character_path("char-corrupt"), "w", encoding="utf-8") as fh:
        fh.write("---\nname: [unclosed\n---\n")
    session = store.get_session("session-a")
    session["characters"] = [
        aria["character_id"],
        "char-ghost",
        "char-corrupt",
        grog["character_id"],
    ]
    store.save_session("session-a", session)

    listed = _call(run, "character.list", {"session_id": "session-a"})
    ids = {entry["id"] for entry in listed["characters"]}
    assert ids == {aria["character_id"], grog["character_id"]}
    assert bella["character_id"] not in ids


def test_character_get_missing_returns_CHARACTER_NOT_FOUND():
    _store, run = _env()
    result = _call(run, "character.get", {"character_id": "nope"})
    assert result["error"]["code"] == "CHARACTER_NOT_FOUND"


def test_character_update_noop_does_not_append_event():
    """Regression: a no-op update (non-schema key, or same value) must not
    append a character_updated event to the append-only event log."""
    store, run = _env()
    store.save_session(
        "session-1",
        {"id": "session-1", "world_id": "world-1", "characters": [], "events": [], "notes": ""},
    )
    created = _call(run, "character.create", {
        "session_id": "session-1",
        "name": "Bella",
        "data": {"class": "rogue", "hp_current": 8, "hp_max": 8, "ability_scores": {}},
    })
    character_id = created["character_id"]

    # A non-schema key is ignored: nothing changes, so no event should be appended.
    noop = _call(
        run, "character.update", {"character_id": character_id, "updates": {"bogus_key": 999}}
    )
    assert noop["updated_fields"] == []

    events = store.get_session("session-1")["events"]
    assert [event["type"] for event in events] == ["character_created"]

    # Updating a schema key to its current value is also a no-op.
    same = _call(
        run, "character.update", {"character_id": character_id, "updates": {"hp_current": 8}}
    )
    assert same["updated_fields"] == []

    events = store.get_session("session-1")["events"]
    assert [event["type"] for event in events] == ["character_created"]

