"""Deterministic tests for backend/room_session.py (no randomness, no engine).
The base unit is pure in-memory; the UNIT U3 EventStore-integration tests all
use explicit tmp_path roots (never the real data dir).

Composes the standalone session_state, turn_buffer and room_lock modules."""

import json

import pytest

from backend.event_store import JsonlEventStore
from backend.room_session import (
    RoomClosedError,
    RoomNotFoundError,
    RoomSessionManager,
)
from backend.session_state import Phase, PhaseError


def test_create_room_is_open():
    manager = RoomSessionManager()
    room = manager.create_room("room-1", "inv-1")
    assert manager.has_room("room-1") is True
    assert room.phase == Phase.OPEN


def test_create_room_is_idempotent():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1")
    again = manager.create_room("room-1", "inv-2")
    assert again is manager.create_room("room-1", "inv-1")


def test_add_chat_appends_and_flushes():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1")
    manager.add_chat("room-1", {"turn": 1, "text": "one"})
    manager.add_chat("room-1", {"turn": 2, "text": "two"})
    flushed = manager.flush_buffer("room-1")
    assert flushed == [{"turn": 1, "text": "one"}, {"turn": 2, "text": "two"}]
    # The buffer is now empty.
    assert manager.flush_buffer("room-1") == []


def test_add_chat_unknown_room_raises():
    manager = RoomSessionManager()
    with pytest.raises(RoomNotFoundError):
        manager.add_chat("nope", {"turn": 1})


def test_add_chat_closed_room_rejected():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1")
    manager.close_room("room-1")
    with pytest.raises(RoomClosedError):
        manager.add_chat("room-1", {"turn": 1})


def test_begin_turn_holds_and_thinks():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1")
    assert manager.begin_turn("room-1") is True
    assert manager.is_thinking("room-1") is True
    assert manager.is_locked("room-1") is True


def test_second_run_turn_rejected_while_busy():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1")
    assert manager.begin_turn("room-1") is True
    assert manager.begin_turn("room-1") is False


def test_end_turn_releases():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1")
    manager.begin_turn("room-1")
    manager.end_turn("room-1")
    assert manager.is_thinking("room-1") is False
    assert manager.is_locked("room-1") is False


def test_end_turn_when_idle_is_noop():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1")
    # No turn active: end_turn must not raise.
    manager.end_turn("room-1")
    manager.end_turn("room-1")


def test_queued_run_turn_resumes_after_release():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1")
    assert manager.begin_turn("room-1") is True
    manager.enqueue_run_turn("room-1", {"token": 1})
    manager.enqueue_run_turn("room-1", {"token": 2})
    # Still busy while a run_turn is queued, so begin_turn must return False.
    assert manager.begin_turn("room-1") is False
    manager.end_turn("room-1")
    # FIFO: oldest token first, then the second, then None.
    assert manager.pop_queued_run_turn("room-1") == {"token": 1}
    assert manager.pop_queued_run_turn("room-1") == {"token": 2}
    assert manager.pop_queued_run_turn("room-1") is None


def test_queued_run_turn_unknown_room_raises():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1")
    manager.begin_turn("room-1")
    with pytest.raises(RoomNotFoundError):
        manager.pop_queued_run_turn("nope")
    manager.end_turn("room-1")


def test_transition_phase_flow():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1")
    assert manager.transition_phase("room-1", Phase.ACTIVE).phase == Phase.ACTIVE
    assert manager.transition_phase("room-1", Phase.CLOSED).phase == Phase.CLOSED
    # A CLOSED room rejects run_turn dispatch.
    with pytest.raises(RoomClosedError):
        manager.begin_turn("room-1")


def test_close_room_releases_and_clears():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1")
    manager.begin_turn("room-1")
    manager.add_chat("room-1", {"turn": 1})
    manager.close_room("room-1")
    assert manager.is_locked("room-1") is False
    assert manager.is_thinking("room-1") is False
    assert manager.flush_buffer("room-1") == []


def test_membership_accessors():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1")
    # mark_pending registers an identity with None (pending).
    manager.mark_pending("room-1", "identity-1")
    assert manager.get_character("room-1", "identity-1") is None
    assert manager.pending_members("room-1") == ["identity-1"]
    # set_character resolves it.
    manager.set_character("room-1", "identity-1", "char-1")
    assert manager.get_character("room-1", "identity-1") == "char-1"
    assert manager.pending_members("room-1") == []


def test_membership_unknown_room_raises():
    manager = RoomSessionManager()
    with pytest.raises(RoomNotFoundError):
        manager.get_character("nope", "identity-1")


def test_find_by_invite_code_hit():
    manager = RoomSessionManager()
    manager.create_room("room-a", "code-1")
    assert manager.find_by_invite_code("code-1") is manager.get_room("room-a")


def test_find_by_invite_code_miss():
    manager = RoomSessionManager()
    manager.create_room("room-a", "code-1")
    assert manager.find_by_invite_code("nope") is None


def test_find_by_invite_code_empty_manager():
    manager = RoomSessionManager()
    assert manager.find_by_invite_code("code-1") is None


def test_find_by_invite_code_first_match_wins_on_collision():
    manager = RoomSessionManager()
    first = manager.create_room("room-1", "dup-code")
    manager.create_room("room-2", "dup-code")
    assert manager.find_by_invite_code("dup-code") is first


# ----------------------------------------------------------------------
# UNIT U3: EventStore integration (docs/mvp/session-kickoff.md, D3 + U3)
# All tests below use tmp_path roots only -- never the real data dir.
# ----------------------------------------------------------------------


def _make_manager(tmp_path):
    """Build a (manager, store) pair over a fresh tmp_path root."""
    store = JsonlEventStore(tmp_path)
    return RoomSessionManager(store), store


def _events(store, room_id):
    """Replay the room log as a list of (kind, payload) pairs, in seq order."""
    return [(event.kind, event.payload) for event in store.replay(room_id)]


def _write_line(store_root, room_id, seq, kind, payload):
    """Hand-write one schema-valid JSONL line into the room file."""
    record = {
        "seq": seq,
        "ts": "20250101T000000",
        "room_id": room_id,
        "kind": kind,
        "payload": payload,
    }
    with open(store_root / f"{room_id}.jsonl", "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=True))
        handle.write("\n")


def test_create_room_appends_room_created(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1")
    assert _events(store, "room-1") == [
        ("room_created", {"room_id": "room-1", "invite_code": "inv-1"})
    ]


def test_create_room_idempotent_appends_nothing(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1")
    manager.create_room("room-1", "inv-2")
    assert len(_events(store, "room-1")) == 1


def test_bind_world_appends_world_bound(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1")
    manager.bind_world("room-1", "w1")
    assert _events(store, "room-1")[-1] == ("world_bound", {"world_id": "w1"})


def test_start_session_appends_session_started(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1")
    manager.bind_world("room-1", "w1")
    manager.start_session("room-1", "s1")
    assert _events(store, "room-1")[-1] == (
        "session_started",
        {"session_id": "s1", "world_id": "w1", "phase": "ACTIVE"},
    )


def test_transition_phase_appends_phase_transition(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1")
    manager.transition_phase("room-1", Phase.ACTIVE)
    assert _events(store, "room-1")[-1] == ("phase_transition", {"phase": "ACTIVE"})


def test_close_room_appends_room_closed(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1")
    manager.close_room("room-1")
    assert _events(store, "room-1")[-1] == ("room_closed", {})


def test_set_character_and_mark_pending_append_membership_changed(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1")
    manager.mark_pending("room-1", "identity-1")
    manager.set_character("room-1", "identity-1", "char-1")
    assert _events(store, "room-1")[-2:] == [
        ("membership_changed", {"identity": "identity-1", "character_id": None}),
        ("membership_changed", {"identity": "identity-1", "character_id": "char-1"}),
    ]


def test_add_chat_appends_chat_appended(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1")
    manager.add_chat("room-1", {"turn": 1, "text": "one"})
    assert _events(store, "room-1")[-1] == (
        "chat_appended",
        {"turn_request": {"turn": 1, "text": "one"}},
    )


def test_record_steer_appends_steer_verbatim(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1")
    steer = {"text": "go left", "tone": "gritty"}
    manager.record_steer("room-1", steer)
    assert _events(store, "room-1")[-1] == ("steer", steer)


def test_record_steer_closed_room_rejected(tmp_path):
    manager, _store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1")
    manager.close_room("room-1")
    with pytest.raises(RoomClosedError):
        manager.record_steer("room-1", {"text": "x"})


def test_record_steer_unknown_room_raises(tmp_path):
    manager, _store = _make_manager(tmp_path)
    with pytest.raises(RoomNotFoundError):
        manager.record_steer("nope", {"text": "x"})


def test_read_only_methods_append_no_events(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1")
    manager.add_chat("room-1", {"turn": 1})
    manager.begin_turn("room-1")
    # Every read/lock-bookkeeping method must not append.
    manager.get_room("room-1")
    assert manager.has_room("room-1") is True
    assert manager.is_thinking("room-1") is True
    assert manager.is_locked("room-1") is True
    manager.find_by_invite_code("inv-1")
    manager.enqueue_run_turn("room-1", {"token": 1})
    manager.pop_queued_run_turn("room-1")
    manager.flush_buffer("room-1")
    manager.end_turn("room-1")
    # room_created + chat_appended only: no read appended anything.
    assert [kind for kind, _ in _events(store, "room-1")] == [
        "room_created",
        "chat_appended",
    ]


def test_rebuild_after_restart_equals_pre_restart_state(tmp_path):
    store = JsonlEventStore(tmp_path)
    first = RoomSessionManager(store)
    first.create_room("room-1", "inv-1")
    first.bind_world("room-1", "w1")
    first.start_session("room-1", "s1")
    first.mark_pending("room-1", "identity-1")
    first.set_character("room-1", "identity-1", "char-1")
    first.add_chat("room-1", {"turn": 1})
    first.add_chat("room-1", {"turn": 2})

    before = first.get_room("room-1")
    snapshot = {
        "phase": before.phase,
        "world_id": before.world_id,
        "session_id": before.session_id,
        "invite_code": before.invite_code,
        "membership": before.members(),
        "buffer": first._buffers["room-1"].peek(),
    }

    # Restart: a second store instance and manager over the SAME root.
    second_store = JsonlEventStore(tmp_path)
    second = RoomSessionManager(second_store)
    assert second.has_room("room-1") is True
    room = second.get_room("room-1")
    assert room.phase == snapshot["phase"]
    assert room.world_id == snapshot["world_id"]
    assert room.session_id == snapshot["session_id"]
    assert room.invite_code == snapshot["invite_code"]
    assert room.members() == snapshot["membership"]
    assert second._buffers["room-1"].peek() == snapshot["buffer"]


def test_fold_order_follows_seq_despite_file_order(tmp_path):
    """Hand-write the room file with lines OUT of seq order; the store's
    replay sorts by seq, so the fold must reflect seq order (room_created
    first, then the mutations), not file order."""
    root = tmp_path
    # File order is seq 3, seq 2, seq 1 on purpose.
    _write_line(root, "room-x", 3, "chat_appended", {"turn_request": {"turn": 9}})
    _write_line(root, "room-x", 2, "phase_transition", {"phase": "ACTIVE"})
    _write_line(root, "room-x", 1, "room_created", {"room_id": "room-x", "invite_code": "code-x"})
    store = JsonlEventStore(root)
    manager = RoomSessionManager(store)
    # Folded in seq order: the room exists before the later events hit it.
    room = manager.get_room("room-x")
    assert room.phase == Phase.ACTIVE
    assert manager._buffers["room-x"].peek() == [{"turn": 9}]


def test_unknown_kind_fails_loud(tmp_path):
    root = tmp_path
    _write_line(root, "room-x", 1, "room_created", {"room_id": "room-x", "invite_code": "code-x"})
    _write_line(root, "room-x", 2, "some_unknown_kind", {})
    store = JsonlEventStore(root)
    with pytest.raises(ValueError, match="room-x"):
        RoomSessionManager(store)


def test_non_room_created_for_unknown_room_fails_loud(tmp_path):
    root = tmp_path
    _write_line(root, "ghost", 1, "world_bound", {"world_id": "w1"})
    store = JsonlEventStore(root)
    with pytest.raises(ValueError, match="ghost"):
        RoomSessionManager(store)


def test_failed_bind_world_persists_nothing(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1")
    manager.bind_world("room-1", "w1")
    with pytest.raises(PhaseError):
        manager.bind_world("room-1", "w2")
    events = _events(store, "room-1")
    assert [kind for kind, _ in events] == ["room_created", "world_bound"]


def test_start_session_without_world_persists_nothing(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1")
    with pytest.raises(PhaseError):
        manager.start_session("room-1", "s1")
    assert [kind for kind, _ in _events(store, "room-1")] == ["room_created"]


def test_default_constructor_creates_no_files(monkeypatch, tmp_path):
    """No event_store: pure in-memory. Nothing may be written anywhere."""
    monkeypatch.chdir(tmp_path)
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1")
    manager.bind_world("room-1", "w1")
    manager.start_session("room-1", "s1")
    manager.add_chat("room-1", {"turn": 1})
    manager.record_steer("room-1", {"text": "x"})
    # The cwd (tmp_path) must still be completely empty.
    assert list(tmp_path.iterdir()) == []
