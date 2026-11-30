"""Tests for UNIT F1 (encounter tools): encounter.create, encounter.get, encounter.update.

Uses the FastMCP call_tool pattern (async, content[0].text is JSON) through a
single register + reusable call helper.
"""

import asyncio
import json
import os
import tempfile

from mcp.server.fastmcp import FastMCP

from engine.core.store import Store
from engine.mcp.tools import encounter_tools


def _setup():
    """Create an isolated Store + FastMCP + registered encounter tools.

    Returns ``(store, call)`` where ``call(name, args)`` is an async helper
    that calls the registered tool and returns the parsed JSON result.
    """
    tmp = tempfile.mkdtemp()
    store = Store(tmp)
    server = FastMCP("test")
    encounter_tools.register(server, store)

    async def _call(name, args):
        return json.loads((await server.call_tool(name, args))[0].text)

    def call(name, args):
        return asyncio.run(_call(name, args))

    return store, call


def _provision_session(store, session_id="session-1"):
    """Provision the minimal session an encounter.create expects."""
    store.save_session(
        session_id,
        {
            "id": session_id,
            "world_id": "world-1",
            "characters": [],
            "events": [],
            "notes": "",
            "status": "active",
            "current_encounter_id": None,
        },
    )


def test_encounter_create_get_roundtrip():
    store, call = _setup()
    _provision_session(store)

    result = call(
        "encounter.create",
        {
            "session_id": "session-1",
            "name": "Skirmish",
            "type": "combat",
            "location": "Crossroads",
        },
    )
    assert result["encounter_id"].startswith("encounter-")
    assert result["status"] == "active"
    assert result["name"] == "Skirmish"
    assert result["type"] == "combat"

    encounter_id = result["encounter_id"]

    # The encounter JSON file must exist on disk at the store's encounter path.
    encounter_path = store.encounter_path(encounter_id)
    encounter_dir = os.path.dirname(encounter_path)
    ext = os.path.splitext(encounter_path)[1]
    assert os.path.exists(os.path.join(encounter_dir, f"{encounter_id}{ext}"))

    # The encounter_started event must be in the session's event log.
    session = store.get_session("session-1")
    events = session["events"]
    assert any(
        event.get("type") == "encounter_started"
        and event.get("data", {}).get("encounter_id") == encounter_id
        for event in events
    )

    # session.current_encounter_id must point at the created encounter.
    assert store.get_session("session-1")["current_encounter_id"] == encounter_id

    # A get round-trip returns the encounter with an empty participant_state and
    # a null outcome.
    get_result = call("encounter.get", {"encounter_id": encounter_id})
    assert get_result["encounter"]["participant_state"] == {}
    assert get_result["encounter"]["outcome"] is None


def test_encounter_update_completes_appends_event():
    store, call = _setup()
    _provision_session(store)

    create = call(
        "encounter.create",
        {
            "session_id": "session-1",
            "name": "Skirmish",
            "type": "combat",
            "location": "Crossroads",
        },
    )
    encounter_id = create["encounter_id"]

    update = call(
        "encounter.update",
        {
            "encounter_id": encounter_id,
            "participant_updates": {"char-1": {"hp_current": 5}},
            "status": "completed",
        },
    )
    assert update["status"] == "completed"

    # Participant combat fields merged into participant_state.
    get_result = call("encounter.get", {"encounter_id": encounter_id})
    assert get_result["encounter"]["participant_state"]["char-1"]["hp_current"] == 5

    # The encounter must have ended (ended_at set) and an encounter_ended event
    # must be appended to the session.
    assert get_result["encounter"]["ended_at"] is not None
    session_events = store.get_session("session-1")["events"]
    assert any(
        event.get("type") == "encounter_ended"
        and event.get("data", {}).get("encounter_id") == encounter_id
        for event in session_events
    )


def test_encounter_get_missing_returns_ENCOUNTER_NOT_FOUND():
    _store, call = _setup()
    result = call("encounter.get", {"encounter_id": "nope"})
    assert result["error"]["code"] == "ENCOUNTER_NOT_FOUND"


def test_encounter_create_invalid_type():
    store, call = _setup()
    _provision_session(store)
    result = call(
        "encounter.create",
        {
            "session_id": "session-1",
            "name": "Skirmish",
            "type": "wizard",
            "location": "Crossroads",
        },
    )
    assert result["error"]["code"] == "INVALID_ENCOUNTER_TYPE"
