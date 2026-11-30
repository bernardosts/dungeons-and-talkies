"""Tests for UNIT C2 (session tools): session.create, session.get, session.update.

Uses the FastMCP call_tool pattern (async, content[0].text is JSON). The
_env helper provisions a Store + FastMCP and registers the tools once, then
reuses the same store/server across calls so create/get/update round-trips
share one persisted state. ``run`` is a synchronous wrapper around the
async ``_run`` call so tests can call it directly.
"""

import asyncio
import json
import tempfile

from mcp.server.fastmcp import FastMCP

from engine.core.store import Store
from engine.mcp.tools import session_tools


def _env(module=session_tools):
    """Return (store, server, run) with the tools registered and callable."""
    tmp = tempfile.mkdtemp()
    store = Store(tmp)
    server = FastMCP("test")
    module.register(server, store)

    async def _run(name, args):
        return json.loads((await server.call_tool(name, args))[0].text)

    def run(name, args):
        return asyncio.run(_run(name, args))

    return store, server, run


def _provision_world(store):
    """Create the world-1 the session tools tests provision."""
    store.save_world(
        "world-1", {"id": "world-1", "name": "W", "description": "D", "tags": []}
    )


def test_session_create_and_get_roundtrip():
    store, _, run = _env()
    _provision_world(store)

    created = run("session.create", {"world_id": "world-1"})
    sid = created["session_id"]

    assert sid.startswith("session-")
    assert created["status"] == "active"
    assert created["started_at"].endswith("Z")

    got = run("session.get", {"session_id": sid})
    assert got["session"]["id"] == sid
    assert got["session"]["roster"] == []

    # The session.json on disk has exactly one event: session_started.
    session = store.get_session(sid)
    assert [event["type"] for event in session["events"]] == ["session_started"]


def test_session_update_notes_appends_event():
    store, _, run = _env()
    _provision_world(store)

    run("session.create", {"world_id": "world-1"})
    sid = run("session.create", {"world_id": "world-1"})["session_id"]

    # notes change -> updated + a note_added event is appended.
    upd = run("session.update", {"session_id": sid, "updates": {"notes": "hi"}})
    assert upd["status"] == "updated"
    assert "notes" in upd["updated_fields"]

    session = store.get_session(sid)
    event_types = [event["type"] for event in session["events"]]
    assert "note_added" in event_types

    # notes unchanged -> only title is updated and NO new note_added event.
    upd2 = run("session.update", {"session_id": sid, "updates": {"title": "New"}})
    assert upd2["status"] == "updated"
    assert upd2["updated_fields"] == ["title"]

    session = store.get_session(sid)
    event_types_after = [event["type"] for event in session["events"]]
    assert event_types_after == event_types


def test_session_get_missing_returns_SESSION_NOT_FOUND():
    store, _, run = _env()
    _provision_world(store)

    result = run("session.get", {"session_id": "nope"})
    assert result["error"]["code"] == "SESSION_NOT_FOUND"


def test_session_update_same_notes_does_not_append_event():
    """Regression: resubmitting the SAME notes value must not add a
    note_added event (notes_changed is gated on actual change)."""
    store, _, run = _env()
    _provision_world(store)

    run("session.create", {"world_id": "world-1"})
    sid = run("session.create", {"world_id": "world-1"})["session_id"]

    # First update actually changes notes -> updated_fields == ["notes"] and
    # exactly one note_added event is appended.
    upd1 = run("session.update", {"session_id": sid, "updates": {"notes": "first"}})
    assert upd1["status"] == "updated"
    assert upd1["updated_fields"] == ["notes"]

    session1 = store.get_session(sid)
    note_events1 = [e for e in ([ev["type"] for ev in session1["events"]]) if e == "note_added"]
    assert note_events1 == ["note_added"]

    # Same notes value resubmitted -> no change, updated_fields == [], and
    # NO new note_added event (still exactly one total).
    upd2 = run("session.update", {"session_id": sid, "updates": {"notes": "first"}})
    assert upd2["status"] == "updated"
    assert upd2["updated_fields"] == []

    session2 = store.get_session(sid)
    note_events2 = [e for e in ([ev["type"] for ev in session2["events"]]) if e == "note_added"]
    assert note_events2 == ["note_added"]
