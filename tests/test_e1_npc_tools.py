"""Tests for UNIT E1 (NPC tools): npc.create, npc.get, npc.update.

Uses the FastMCP call_tool pattern (async, content[0].text is JSON) through
the _env helper, registering the module once per env and reusing the Store.
"""

import asyncio
import glob
import json
import os
import tempfile

from mcp.server.fastmcp import FastMCP

from engine.core.persistence.markdown import read_markdown
from engine.core.store import Store
from engine.mcp.tools import npc_tools


def _env(module=npc_tools):
    """Create an isolated Store + FastMCP + registered tool module."""
    tmp = tempfile.mkdtemp()
    store = Store(tmp)
    server = FastMCP("test")
    module.register(server, store)

    async def _run(name, args):
        return json.loads((await server.call_tool(name, args))[0].text)

    return store, _run


def _make_world(store, world_id="world-1"):
    store.save_world(world_id, {"id": world_id, "name": "W", "description": "D", "tags": []})


def _make_session_with_started(store, session_id="session-1"):
    store.save_session(
        session_id,
        {
            "id": session_id,
            "world_id": "world-1",
            "characters": [],
            "events": [
                {
                    "id": "evt-x",
                    "type": "session_started",
                    "timestamp": "2025-01-01T00:00:00Z",
                    "data": {"world_id": "world-1", "title": None},
                }
            ],
            "notes": "",
            "status": "active",
        },
    )


# 1. npc.create without a session_id appends no event (no session context).
def test_npc_create_without_session_no_event():
    store, _run = _env()
    _make_world(store)

    res = asyncio.run(
        _run(
            "npc.create",
            {"world_id": "world-1", "name": "Grimlock", "data": {"role": "guard"}},
        )
    )

    assert res["npc_id"].startswith("npc-")
    assert res["status"] == "created"

    npc_id = res["npc_id"]
    path = os.path.join(store.root, "npcs", f"{npc_id}.md")
    assert glob.glob(os.path.join(store.root, "npcs", f"{npc_id}.md"))
    frontmatter, _body = read_markdown(path)
    assert frontmatter["id"] == npc_id
    assert frontmatter["name"] == "Grimlock"
    assert frontmatter["type"] == "npc"


# 2. npc.create with a session_id appends npc_created to that session.
def test_npc_create_with_session_appends_event():
    store, _run = _env()
    _make_world(store)
    _make_session_with_started(store)

    res = asyncio.run(
        _run(
            "npc.create",
            {"world_id": "world-1", "session_id": "session-1", "name": "Grimlock"},
        )
    )

    assert res["npc_id"].startswith("npc-")

    session = store.get_session("session-1")
    event_types = [event["type"] for event in session["events"]]
    assert "npc_created" in event_types
    created = next(e for e in session["events"] if e["type"] == "npc_created")
    assert created["data"]["npc_id"] == res["npc_id"]
    assert created["data"]["name"] == "Grimlock"


# 7. npc.create with a session_id that does not exist fails with
#    SESSION_NOT_FOUND and must not leave any NPC file on disk.
def test_npc_create_unknown_session_does_not_persist():
    store, _run = _env()
    _make_world(store)

    res = asyncio.run(
        _run(
            "npc.create",
            {"world_id": "world-1", "session_id": "ghost", "name": "Z"},
        )
    )

    assert res["error"]["code"] == "SESSION_NOT_FOUND"

    npc_files = glob.glob(os.path.join(store.root, "npcs", "*"))
    assert npc_files == []


# 3. npc.get on a missing NPC returns NPC_NOT_FOUND.
def test_npc_get_missing_returns_NPC_NOT_FOUND():
    _store, _run = _env()

    res = asyncio.run(_run("npc.get", {"npc_id": "nope"}))

    assert res["error"]["code"] == "NPC_NOT_FOUND"


# 4. npc.update with a session_id appends npc_updated to the session.
def test_npc_update_appends_event_when_session_set():
    store, _run = _env()
    _make_world(store)
    _make_session_with_started(store)

    res = asyncio.run(
        _run("npc.create", {"world_id": "world-1", "session_id": "session-1", "name": "Grimlock"})
    )
    npc_id = res["npc_id"]

    res = asyncio.run(_run("npc.update", {"npc_id": npc_id, "updates": {"hp_current": 3}}))

    assert res["status"] == "updated"
    assert "hp_current" in res["updated_fields"]

    session = store.get_session("session-1")
    event_types = [event["type"] for event in session["events"]]
    assert "npc_updated" in event_types
    updated = next(e for e in session["events"] if e["type"] == "npc_updated")
    assert updated["data"]["npc_id"] == npc_id
    assert updated["data"]["updated_fields"] == ["hp_current"]


# 5. A no-op update (non-schema key) records no fields and appends no event.
def test_npc_update_noop_emits_no_event():
    store, _run = _env()
    _make_world(store)
    _make_session_with_started(store)

    res = asyncio.run(
        _run("npc.create", {"world_id": "world-1", "session_id": "session-1", "name": "Grimlock"})
    )
    npc_id = res["npc_id"]

    res = asyncio.run(_run("npc.update", {"npc_id": npc_id, "updates": {"bogus_key": 1}}))

    assert res["updated_fields"] == []

    session = store.get_session("session-1")
    event_types = [event["type"] for event in session["events"]]
    # Only the pre-existing session_started plus the npc_created event: the
    # no-op update must not append npc_updated.
    assert event_types == ["session_started", "npc_created"]


# 6. npc.get returns the NPC entity; missing -> NPC_NOT_FOUND (extra coverage).
def test_npc_get_roundtrip_returns_npc():
    store, _run = _env()
    _make_world(store)
    _make_session_with_started(store)

    res = asyncio.run(
        _run("npc.create", {"world_id": "world-1", "session_id": "session-1", "name": "Grimlock"})
    )
    npc_id = res["npc_id"]

    res = asyncio.run(_run("npc.get", {"npc_id": npc_id}))
    assert res["npc"]["id"] == npc_id

    res = asyncio.run(_run("npc.get", {"npc_id": "nope"}))
    assert res["error"]["code"] == "NPC_NOT_FOUND"
