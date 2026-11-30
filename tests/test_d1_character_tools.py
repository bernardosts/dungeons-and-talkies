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
from engine.mcp.tools import character_tools


def _env(module=character_tools):
    """Build an isolated Store + FastMCP with the tools registered once.

    Returns (store, run) where run(name, args) calls the tool through
    FastMCP (async), parses the JSON result block, and returns the dict.
    """
    tmp = tempfile.mkdtemp()
    store = Store(tmp)
    server = FastMCP("test")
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

