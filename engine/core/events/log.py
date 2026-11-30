"""Event log primitives for session JSON persistence (UNIT A4).

Append immutable events to a session's ``events[]`` list and read them back.
Event ids and timestamps are generated here. This module is generic over the
Store and does not import envelope or tool code.
"""

import uuid
from datetime import UTC, datetime

from engine.core.store import Store


def _utc_timestamp() -> str:
    """Return the current UTC time as an ISO8601 string ending in ``Z``."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def append_event(store: Store, session_id: str, type: str, data: dict) -> str:
    """Append one immutable event to the session's ``events[]``.

    Loads the session, appends ``{id, type, timestamp, data}`` to
    ``session["events"]`` (defaulting to a list), refreshes ``updated_at``
    when present, saves the session, and returns the generated event id.

    Missing sessions surface as ``SESSION_NOT_FOUND`` / ``DntError`` from
    ``store.get_session`` and propagate to the caller.
    """
    session = store.get_session(session_id)

    timestamp = _utc_timestamp()

    if "events" not in session or not isinstance(session["events"], list):
        session["events"] = []

    event_id = f"evt-{uuid.uuid4().hex[:12]}"
    event = {
        "id": event_id,
        "type": type,
        "timestamp": timestamp,
        "data": data,
    }
    session["events"].append(event)

    if "updated_at" in session:
        session["updated_at"] = timestamp

    store.save_session(session_id, session)

    return event_id


def read_events(store: Store, session_id: str) -> list:
    """Return the session's event log (empty list if the key is absent)."""
    session = store.get_session(session_id)
    return session.get("events", [])
