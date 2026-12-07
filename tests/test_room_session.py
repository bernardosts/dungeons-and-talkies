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


def test_pending_steer_set_take_last_wins_and_clears():
    """B5-U1 slot semantics: last write wins; take() is read-and-clear (a SECOND
    take returns None, so the next run seeds dm_instruction empty again)."""
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1")
    manager.set_pending_steer("room-1", "first")
    manager.set_pending_steer("room-1", "second")
    assert manager.take_pending_steer("room-1") == "second"
    assert manager.take_pending_steer("room-1") is None


def test_pending_steer_is_per_room():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1")
    manager.create_room("room-2", "inv-2")
    manager.set_pending_steer("room-1", "only room one")
    assert manager.take_pending_steer("room-2") is None
    assert manager.take_pending_steer("room-1") == "only room one"


def test_pending_steer_unknown_room_raises():
    """Same error vocabulary as the rest of the class: unknown room -> RoomNotFoundError."""
    manager = RoomSessionManager()
    with pytest.raises(RoomNotFoundError):
        manager.set_pending_steer("nope", "x")
    with pytest.raises(RoomNotFoundError):
        manager.take_pending_steer("nope")


def test_pending_steer_closed_room_rejected():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1")
    manager.close_room("room-1")
    with pytest.raises(RoomClosedError):
        manager.set_pending_steer("room-1", "x")


def test_close_room_clears_pending_steer():
    """A closed room can never run another turn; close drops the pending steer."""
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1")
    manager.set_pending_steer("room-1", "x")
    manager.close_room("room-1")
    # take() still works on a CLOSED room (room exists) but yields nothing.
    assert manager.take_pending_steer("room-1") is None


def test_pending_steer_is_not_persisted(tmp_path):
    """The slot is ephemeral: no event kind is appended for it, so a rebuild from
    the store replays nothing and the fold does not survive a restart."""
    store = JsonlEventStore(tmp_path)
    manager = RoomSessionManager(store)
    manager.create_room("room-1", "inv-1")
    manager.set_pending_steer("room-1", "secret")
    assert manager.take_pending_steer("room-1") == "secret"
    rebuilt = RoomSessionManager(store)
    assert rebuilt.take_pending_steer("room-1") is None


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


# ----------------------------------------------------------------------
# B3-U2: seq source of truth. record_event / last_seq_for (store mode and
# the no-store in-memory fallback), the wire-only fold arms, cross-room
# independence, and restart durability of the seq lookups.
# ----------------------------------------------------------------------


def test_record_event_returns_store_seq_and_lands_in_replay(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1")  # room_created = seq 1
    seq = manager.record_event("room-1", "turn_complete", {"turn": 1})
    assert seq == 2  # the store assigned it
    replayed = list(store.replay("room-1"))
    assert replayed[-1].seq == 2
    assert replayed[-1].kind == "turn_complete"
    assert replayed[-1].payload == {"turn": 1}
    # Repeated kinds each get their own seq (latest wins for lookups).
    assert manager.record_event("room-1", "turn_complete", {"turn": 2}) == 3


def test_record_event_unknown_room_raises(tmp_path):
    manager, store = _make_manager(tmp_path)
    with pytest.raises(RoomNotFoundError):
        manager.record_event("nope", "turn_complete", {})
    assert store.list_rooms() == []


def test_record_event_closed_room_raises(tmp_path):
    manager, _store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1")
    manager.close_room("room-1")
    with pytest.raises(RoomClosedError):
        manager.record_event("room-1", "turn_complete", {})


def test_last_seq_for_returns_latest_seq_of_kind(tmp_path):
    manager, _store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1")
    manager.bind_world("room-1", "w1")
    manager.start_session("room-1", "s1")
    assert manager.last_seq_for("room-1", "room_created") == 1
    assert manager.last_seq_for("room-1", "session_started") == 3
    manager.record_event("room-1", "turn_complete", {"turn": 1})
    assert manager.last_seq_for("room-1", "turn_complete") == 4
    manager.record_event("room-1", "turn_complete", {"turn": 2})
    assert manager.last_seq_for("room-1", "turn_complete") == 5  # latest wins


def test_last_seq_for_absent_kind_raises(tmp_path):
    manager, _store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1")
    with pytest.raises(ValueError):
        manager.last_seq_for("room-1", "session_started")


def test_last_seq_for_unknown_room_raises(tmp_path):
    manager, _store = _make_manager(tmp_path)
    with pytest.raises(RoomNotFoundError):
        manager.last_seq_for("nope", "room_created")


def test_fold_arms_wire_only_kinds_rebuild_clean(tmp_path):
    """A log containing the wire-only kinds (room_joined, room_left, turn_complete,
    dm_tool_result) folds without ValueError and leaves state unchanged: the room
    exists exactly as room_created/world_bound would have left it."""
    root = tmp_path
    _write_line(root, "room-x", 1, "room_created", {"room_id": "room-x", "invite_code": "code-x"})
    _write_line(root, "room-x", 2, "turn_complete", {"turn": 1})
    _write_line(root, "room-x", 3, "room_joined", {"room_id": "room-x"})
    _write_line(root, "room-x", 4, "room_left", {"room_id": "room-x"})
    _write_line(root, "room-x", 5, "dm_tool_result", {"tool": "character.create", "result": {"ok": True}})
    store = JsonlEventStore(root)
    manager = RoomSessionManager(store)  # must not raise
    room = manager.get_room("room-x")
    assert room.phase == Phase.OPEN  # none of the wire-only arms mutate state
    assert room.invite_code == "code-x"
    assert room.members() == {}
    assert room.world_id is None
    assert room.session_id is None


def test_cross_room_seq_spaces_are_independent(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-a", "inv-a")
    manager.create_room("room-b", "inv-b")
    manager.record_event("room-a", "turn_complete", {"turn": 1})
    assert manager.last_seq_for("room-a", "room_created") == 1
    assert manager.last_seq_for("room-b", "room_created") == 1  # each room numbers from 1
    assert [e.seq for e in store.replay("room-a")] == [1, 2]
    assert [e.seq for e in store.replay("room-b")] == [1]


def test_no_store_mode_numbers_seqs_in_memory_without_writing(tmp_path, monkeypatch):
    """Without a store the manager still assigns per-room seqs (first event = 1, every room
    event consumes one) in memory; last_seq_for answers from the in-memory log and nothing
    is written to disk."""
    monkeypatch.chdir(tmp_path)
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1")  # 1
    manager.add_chat("room-1", {"turn": 1})  # 2 (chat_appended)
    seq = manager.record_event("room-1", "turn_complete", {"turn": 1})  # 3
    assert seq == 3
    assert manager.last_seq_for("room-1", "room_created") == 1
    assert manager.last_seq_for("room-1", "turn_complete") == 3
    with pytest.raises(RoomNotFoundError):
        manager.record_event("nope", "turn_complete", {})
    with pytest.raises(ValueError):
        manager.last_seq_for("room-1", "session_started")
    with pytest.raises(RoomNotFoundError):
        manager.last_seq_for("nope", "room_created")
    assert list(tmp_path.iterdir()) == []  # still zero files


def test_restart_last_seq_for_survives_rebuild(tmp_path):
    store = JsonlEventStore(tmp_path)
    first = RoomSessionManager(store)
    first.create_room("room-1", "inv-1")
    first.bind_world("room-1", "w1")
    first.start_session("room-1", "s1")
    first.record_event("room-1", "dm_tool_result", {"tool": "x", "result": {}})

    second_store = JsonlEventStore(tmp_path)
    second = RoomSessionManager(second_store)  # rebuild from the log alone
    assert second.last_seq_for("room-1", "room_created") == 1
    assert second.last_seq_for("room-1", "session_started") == 3
    assert second.last_seq_for("room-1", "dm_tool_result") == 4
    # The rebuilt manager keeps recording into the same seq space.
    assert second.record_event("room-1", "turn_complete", {}) == 5


# ----------------------------------------------------------------------
# B4-U1: the "narration" fold arm (persisted by the HostBridge.emit
# narration branch, outside the _EMIT_PERSISTABLE_KINDS guard) -- a durable
# log containing narration must rebuild clean, with order/seqs intact.
# ----------------------------------------------------------------------


def test_fold_arm_narration_rebuilds_clean(tmp_path):
    """A log containing "narration" events folds without ValueError (the no-op arm)
    and leaves state unchanged: the room exists exactly as room_created would have
    left it."""
    root = tmp_path
    _write_line(root, "room-n", 1, "room_created", {"room_id": "room-n", "invite_code": "code-n"})
    _write_line(root, "room-n", 2, "narration", {"text": "the torch flickers", "speaker": None})
    _write_line(root, "room-n", 3, "narration", {"text": "you see a door", "speaker": None})
    store = JsonlEventStore(root)
    manager = RoomSessionManager(store)  # must not raise
    room = manager.get_room("room-n")
    assert room.phase == Phase.OPEN  # the narration arm mutates no state
    assert room.invite_code == "code-n"
    assert room.members() == {}


def test_narration_fold_mixed_kinds_order_and_seqs_intact(tmp_path):
    """Narration folds cleanly interleaved with state kinds; a rebuild over the same
    log reproduces the same seq space, world binding and chat buffer."""
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-m", "inv-m")  # seq 1
    manager.bind_world("room-m", "w-m")  # seq 2
    manager.record_event("room-m", "narration", {"text": "one", "speaker": None})  # seq 3
    manager.add_chat("room-m", {"role": "player", "text": "hi"})  # seq 4 (chat_appended)
    manager.record_event("room-m", "narration", {"text": "two", "speaker": None})  # seq 5
    manager.record_event("room-m", "turn_complete", {"turn": 1})  # seq 6
    before = [(e.seq, e.kind) for e in store.replay("room-m")]

    rebuilt = RoomSessionManager(JsonlEventStore(tmp_path))  # rebuild from the log alone
    after = [(e.seq, e.kind) for e in JsonlEventStore(tmp_path).replay("room-m")]
    assert after == before
    assert rebuilt.get_room("room-m").world_id == "w-m"
    assert rebuilt.flush_buffer("room-m") == [{"role": "player", "text": "hi"}]


def test_narration_rebuild_regression_store_replay_unchanged(tmp_path):
    """Rebuild regression (arm + persist land together): a manager over a store whose
    log is all narration rebuilds clean, and the store replay -- seqs, kinds, payloads
    verbatim -- is byte-for-byte the same before and after the rebuild."""
    manager, _store = _make_manager(tmp_path)
    manager.create_room("room-r", "inv-r")
    for i in range(3):
        manager.record_event("room-r", "narration", {"text": f"line {i}", "speaker": None})

    def snapshot(root):
        s = JsonlEventStore(root)
        return [(e.seq, e.kind, e.payload) for e in s.replay("room-r")]

    before = snapshot(tmp_path)
    RoomSessionManager(JsonlEventStore(tmp_path))  # rebuild: must not raise
    assert snapshot(tmp_path) == before
    assert [k for (_, k, _) in before] == [
        "room_created", "narration", "narration", "narration",
    ]


def test_membership_changed_via_record_event_folds_on_rebuild(tmp_path):
    """B7-U2 (ruling 2 fold-arm reuse proof): a membership_changed line persisted
    through the GENERIC record_event seam (the same seam HostBridge.emit uses for
    allowlisted kinds -- the production membership fan-out does NOT append a second
    line, but the D1 allow-list entry makes this seam legal for the kind) folds back
    into membership on rebuild through the EXISTING fold arm -- no duplicate arm, no
    ValueError, membership reconstructed exactly."""
    manager, _store = _make_manager(tmp_path)
    manager.create_room("room-mc", "inv-mc")
    manager.record_event(
        "room-mc", "membership_changed", {"identity": "P1", "character_id": None}
    )
    manager.record_event(
        "room-mc", "membership_changed", {"identity": "P1", "character_id": "char-1"}
    )

    rebuilt = RoomSessionManager(JsonlEventStore(tmp_path))  # restart over the same root
    room = rebuilt.get_room("room-mc")
    assert room.members() == {"P1": "char-1"}  # last line wins, fold order = seq order
    assert rebuilt.get_character("room-mc", "P1") == "char-1"
    assert rebuilt.pending_members("room-mc") == []
