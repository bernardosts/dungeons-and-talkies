"""UNIT A4 - Event log tests (append-only, per session).

Proves append_event/read_events behavior on a Store-backed session: distinct
event ids, ordered events with the right shape, and updated_at refresh.
"""

from engine.core.events.log import append_event, read_events
from engine.core.store import Store


def _make_session_store(tmp_path, session: dict) -> Store:
    """Create a Store over tmp_path and persist the given session dict."""
    store = Store(str(tmp_path))
    store.save_session("s1", session)
    return store


def test_append_event_returns_id_starting_with_evt(tmp_path):
    store = _make_session_store(tmp_path, {"id": "s1", "events": [], "updated_at": "old"})

    event_id = append_event(store, "s1", "session_started", {"world_id": "w1"})

    assert event_id.startswith("evt-")


def test_append_event_produces_two_distinct_ids(tmp_path):
    store = _make_session_store(tmp_path, {"id": "s1", "events": [], "updated_at": "old"})

    first = append_event(store, "s1", "note_added", {"note_id": "n1"})
    second = append_event(store, "s1", "note_added", {"note_id": "n2"})

    assert first.startswith("evt-")
    assert second.startswith("evt-")
    assert first != second


def test_read_events_returns_two_events_in_order(tmp_path):
    store = _make_session_store(tmp_path, {"id": "s1", "events": [], "updated_at": "old"})

    append_event(store, "s1", "note_added", {"note_id": "n1"})
    append_event(store, "s1", "note_added", {"note_id": "n2"})

    events = read_events(store, "s1")

    assert len(events) == 2
    for event in events:
        assert set(event.keys()) >= {"id", "type", "timestamp", "data"}
        assert event["timestamp"].endswith("Z")
    # order is preserved: the two appends land in event order.
    assert events[0]["data"]["note_id"] == "n1"
    assert events[1]["data"]["note_id"] == "n2"


def test_session_updated_at_refreshed_with_z_timestamp(tmp_path):
    store = _make_session_store(tmp_path, {"id": "s1", "events": [], "updated_at": "old"})

    append_event(store, "s1", "session_started", {"world_id": "w1"})

    session = store.get_session("s1")
    assert session["updated_at"].endswith("Z")


def test_events_default_to_empty_list(tmp_path):
    store = _make_session_store(tmp_path, {"id": "s1", "updated_at": "old"})

    assert read_events(store, "s1") == []

    append_event(store, "s1", "session_started", {"world_id": "w1"})

    events = read_events(store, "s1")
    assert len(events) == 1
    assert events[0]["type"] == "session_started"
    assert events[0]["data"] == {"world_id": "w1"}
    assert events[0]["timestamp"].endswith("Z")
