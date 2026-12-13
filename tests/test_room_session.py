"""Deterministic tests for backend/room_session.py (no randomness, no engine).
The base unit is pure in-memory; the UNIT U3 EventStore-integration tests all
use explicit tmp_path roots (never the real data dir).

Composes the standalone session_state, turn_buffer and room_lock modules.

GAP-2: create_room now requires the birth kwargs (title, world_background,
rpg_system, owner_player_id, owner_display_name, owner_token, optional
engine_config) and add_player exists; every call site uses the module-level
deterministic helpers below (fixed birth args per the brief contract)."""

import hashlib
import json

import pytest

from backend.event_store import JsonlEventStore
from backend.room_session import (
    DuplicatePlayerNameError,
    RoomClosedError,
    RoomFullError,
    RoomNotFoundError,
    RoomSessionManager,
)
from backend.session_state import Phase, PhaseError

# ----------------------------------------------------------------------
# Deterministic birth/join fixtures (the migration contract).
# ----------------------------------------------------------------------

OWNER_PLAYER_ID = "player-000000000001"
OWNER_DISPLAY_NAME = "dm"
OWNER_TOKEN = "0123456789abcdef0123456789abcdef"  # 32 lowercase hex
OWNER_TOKEN_HASH = hashlib.sha256(OWNER_TOKEN.encode("utf-8")).hexdigest()


def _birth(**overrides):
    """Deterministic create_room birth kwargs (fixed per the brief)."""
    kwargs = {
        "title": "test room",
        "world_background": "",
        "rpg_system": "dnd",
        "owner_player_id": OWNER_PLAYER_ID,
        "owner_display_name": OWNER_DISPLAY_NAME,
        "owner_token": OWNER_TOKEN,
    }
    kwargs.update(overrides)
    return kwargs


def _birth_payload(room_id, invite_code, **overrides):
    """The full spec 5.2 room_created payload for hand-written fixtures."""
    payload = {
        "room_id": room_id,
        "invite_code": invite_code,
        "title": "test room",
        "world_background": "",
        "rpg_system": "dnd",
        "owner": {
            "player_id": OWNER_PLAYER_ID,
            "display_name": OWNER_DISPLAY_NAME,
            "token_hash": OWNER_TOKEN_HASH,
        },
        "dm_player_id": OWNER_PLAYER_ID,
    }
    payload.update(overrides)
    return payload


def _join_payload(player_id, display_name, token, **overrides):
    """The spec 5.3 player_joined payload for hand-written fixtures."""
    payload = {
        "player_id": player_id,
        "display_name": display_name,
        "token_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
        "is_dm": False,
    }
    payload.update(overrides)
    return payload


def _token(i):
    """Deterministic 32-lowercase-hex token for join fixtures."""
    return f"{i:032x}"


ENGINE_FIXTURE = {
    "llm": {
        "base_url": "https://llm.example/v1",
        "model_id": "m-1",
        "api_token": "sk-plain-test",
        "headers": {},
    },
    "system_prompt": None,
    "tool_schema": None,
}


def _room_snapshot(room):
    """Full birth-state snapshot for rebuild-determinism comparison."""
    return {
        "title": room.title,
        "world_background": room.world_background,
        "rpg_system": room.rpg_system,
        "owner_player_id": room.owner_player_id,
        "dm_player_id": room.dm_player_id,
        "players": [
            (p.player_id, p.display_name, p.token_hash, p.is_dm)
            for p in room.players
        ],
        "engine_config": _engine_snapshot(room.engine_config),
    }


def _engine_snapshot(engine):
    if engine is None:
        return None
    return {
        "base_url": engine.llm.base_url,
        "model_id": engine.llm.model_id,
        "api_token": engine.llm.api_token,
        "headers": dict(engine.llm.headers),
        "system_prompt": engine.system_prompt,
        "tool_schema": (
            list(engine.tool_schema) if engine.tool_schema is not None else None
        ),
    }


def test_create_room_is_open():
    manager = RoomSessionManager()
    room = manager.create_room("room-1", "inv-1", **_birth())
    assert manager.has_room("room-1") is True
    assert room.phase == Phase.OPEN


def test_create_room_is_idempotent():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1", **_birth())
    again = manager.create_room("room-1", "inv-2", **_birth())
    assert again is manager.create_room("room-1", "inv-1", **_birth())


def test_add_chat_appends_and_flushes():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1", **_birth())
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
    manager.create_room("room-1", "inv-1", **_birth())
    manager.close_room("room-1")
    with pytest.raises(RoomClosedError):
        manager.add_chat("room-1", {"turn": 1})


def test_pending_steer_set_take_last_wins_and_clears():
    """B5-U1 slot semantics: last write wins; take() is read-and-clear (a SECOND
    take returns None, so the next run seeds dm_instruction empty again)."""
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1", **_birth())
    manager.set_pending_steer("room-1", "first")
    manager.set_pending_steer("room-1", "second")
    assert manager.take_pending_steer("room-1") == "second"
    assert manager.take_pending_steer("room-1") is None


def test_pending_steer_is_per_room():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1", **_birth())
    manager.create_room("room-2", "inv-2", **_birth())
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
    manager.create_room("room-1", "inv-1", **_birth())
    manager.close_room("room-1")
    with pytest.raises(RoomClosedError):
        manager.set_pending_steer("room-1", "x")


def test_close_room_clears_pending_steer():
    """A closed room can never run another turn; close drops the pending steer."""
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1", **_birth())
    manager.set_pending_steer("room-1", "x")
    manager.close_room("room-1")
    # take() still works on a CLOSED room (room exists) but yields nothing.
    assert manager.take_pending_steer("room-1") is None


def test_pending_steer_is_not_persisted(tmp_path):
    """The slot is ephemeral: no event kind is appended for it, so a rebuild from
    the store replays nothing and the fold does not survive a restart."""
    store = JsonlEventStore(tmp_path)
    manager = RoomSessionManager(store)
    manager.create_room("room-1", "inv-1", **_birth())
    manager.set_pending_steer("room-1", "secret")
    assert manager.take_pending_steer("room-1") == "secret"
    rebuilt = RoomSessionManager(store)
    assert rebuilt.take_pending_steer("room-1") is None


def test_begin_turn_holds_and_thinks():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1", **_birth())
    assert manager.begin_turn("room-1") is True
    assert manager.is_thinking("room-1") is True
    assert manager.is_locked("room-1") is True


def test_second_run_turn_rejected_while_busy():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1", **_birth())
    assert manager.begin_turn("room-1") is True
    assert manager.begin_turn("room-1") is False


def test_end_turn_releases():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1", **_birth())
    manager.begin_turn("room-1")
    manager.end_turn("room-1")
    assert manager.is_thinking("room-1") is False
    assert manager.is_locked("room-1") is False


def test_end_turn_when_idle_is_noop():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1", **_birth())
    # No turn active: end_turn must not raise.
    manager.end_turn("room-1")
    manager.end_turn("room-1")


def test_queued_run_turn_resumes_after_release():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1", **_birth())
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
    manager.create_room("room-1", "inv-1", **_birth())
    manager.begin_turn("room-1")
    with pytest.raises(RoomNotFoundError):
        manager.pop_queued_run_turn("nope")
    manager.end_turn("room-1")


def test_transition_phase_flow():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1", **_birth())
    assert manager.transition_phase("room-1", Phase.ACTIVE).phase == Phase.ACTIVE
    assert manager.transition_phase("room-1", Phase.CLOSED).phase == Phase.CLOSED
    # A CLOSED room rejects run_turn dispatch.
    with pytest.raises(RoomClosedError):
        manager.begin_turn("room-1")


def test_close_room_releases_and_clears():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1", **_birth())
    manager.begin_turn("room-1")
    manager.add_chat("room-1", {"turn": 1})
    manager.close_room("room-1")
    assert manager.is_locked("room-1") is False
    assert manager.is_thinking("room-1") is False
    assert manager.flush_buffer("room-1") == []


def test_membership_accessors():
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1", **_birth())
    # mark_pending registers an identity with None (pending).
    manager.mark_pending("room-1", "identity-1")
    assert manager.get_character("room-1", "identity-1") is None
    assert manager.pending_members("room-1") == [OWNER_DISPLAY_NAME, "identity-1"]
    # set_character resolves it.
    manager.set_character("room-1", "identity-1", "char-1")
    assert manager.get_character("room-1", "identity-1") == "char-1"
    assert manager.pending_members("room-1") == [OWNER_DISPLAY_NAME]


def test_membership_unknown_room_raises():
    manager = RoomSessionManager()
    with pytest.raises(RoomNotFoundError):
        manager.get_character("nope", "identity-1")


def test_find_by_invite_code_hit():
    manager = RoomSessionManager()
    manager.create_room("room-a", "code-1", **_birth())
    assert manager.find_by_invite_code("code-1") is manager.get_room("room-a")


def test_find_by_invite_code_miss():
    manager = RoomSessionManager()
    manager.create_room("room-a", "code-1", **_birth())
    assert manager.find_by_invite_code("nope") is None


def test_find_by_invite_code_empty_manager():
    manager = RoomSessionManager()
    assert manager.find_by_invite_code("code-1") is None


def test_find_by_invite_code_first_match_wins_on_collision():
    manager = RoomSessionManager()
    first = manager.create_room("room-1", "dup-code", **_birth())
    manager.create_room("room-2", "dup-code", **_birth())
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
    manager.create_room("room-1", "inv-1", **_birth())
    assert _events(store, "room-1") == [
        (
            "room_created",
            _birth_payload("room-1", "inv-1"),
        )
    ]


def test_create_room_idempotent_appends_nothing(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1", **_birth())
    manager.create_room("room-1", "inv-2", **_birth())
    assert len(_events(store, "room-1")) == 1


def test_create_room_idempotent_different_birth_args(tmp_path):
    """A second create_room with DIFFERENT birth args appends nothing and
    returns the existing session (never re-issues, spec 3.5)."""
    manager, store = _make_manager(tmp_path)
    first = manager.create_room("room-1", "inv-1", **_birth())
    again = manager.create_room(
        "room-1",
        "inv-9",
        **_birth(
            title="other title",
            owner_display_name="other dm",
            owner_token=_token(9),
        ),
    )
    assert again is first
    events = _events(store, "room-1")
    assert len(events) == 1
    assert events[0][1]["title"] == "test room"
    assert events[0][1]["invite_code"] == "inv-1"


@pytest.mark.parametrize(
    "overrides",
    [
        {"title": ""},
        {"title": 123},
        {"world_background": None},
        {"rpg_system": "pbta"},
        {"owner_token": "ZZ"},
        {"owner_token": "0123456789ABCDEF0123456789ABCDEF"},
        {"owner_player_id": "player-ZZZZZZZZZZZZ"},
        {"owner_display_name": ""},
        {"engine_config": {"llm": {"base_url": "", "model_id": "m", "api_token": "t"}}},
    ],
)
def test_create_room_bad_arg_shapes_raise_and_leave_log_untouched(tmp_path, overrides):
    """Every shape violation is a ValueError BEFORE any append: the log stays
    untouched and no room is registered (spec 3.5 validation ordering)."""
    manager, store = _make_manager(tmp_path)
    with pytest.raises(ValueError):
        manager.create_room("room-1", "inv-1", **_birth(**overrides))
    assert manager.has_room("room-1") is False
    assert store.list_rooms() == []


def test_bind_world_appends_world_bound(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1", **_birth())
    manager.bind_world("room-1", "w1")
    assert _events(store, "room-1")[-1] == ("world_bound", {"world_id": "w1"})


def test_start_session_appends_session_started(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1", **_birth())
    manager.bind_world("room-1", "w1")
    manager.start_session("room-1", "s1")
    assert _events(store, "room-1")[-1] == (
        "session_started",
        {"session_id": "s1", "world_id": "w1", "phase": "ACTIVE"},
    )


def test_transition_phase_appends_phase_transition(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1", **_birth())
    manager.transition_phase("room-1", Phase.ACTIVE)
    assert _events(store, "room-1")[-1] == ("phase_transition", {"phase": "ACTIVE"})


def test_close_room_appends_room_closed(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1", **_birth())
    manager.close_room("room-1")
    assert _events(store, "room-1")[-1] == ("room_closed", {})


def test_set_character_and_mark_pending_append_membership_changed(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1", **_birth())
    manager.mark_pending("room-1", "identity-1")
    manager.set_character("room-1", "identity-1", "char-1")
    assert _events(store, "room-1")[-2:] == [
        ("membership_changed", {"identity": "identity-1", "character_id": None}),
        ("membership_changed", {"identity": "identity-1", "character_id": "char-1"}),
    ]


def test_add_chat_appends_chat_appended(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1", **_birth())
    manager.add_chat("room-1", {"turn": 1, "text": "one"})
    assert _events(store, "room-1")[-1] == (
        "chat_appended",
        {"turn_request": {"turn": 1, "text": "one"}},
    )


def test_record_steer_appends_steer_verbatim(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1", **_birth())
    steer = {"text": "go left", "tone": "gritty"}
    manager.record_steer("room-1", steer)
    assert _events(store, "room-1")[-1] == ("steer", steer)


def test_record_steer_closed_room_rejected(tmp_path):
    manager, _store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1", **_birth())
    manager.close_room("room-1")
    with pytest.raises(RoomClosedError):
        manager.record_steer("room-1", {"text": "x"})


def test_record_steer_unknown_room_raises(tmp_path):
    manager, _store = _make_manager(tmp_path)
    with pytest.raises(RoomNotFoundError):
        manager.record_steer("nope", {"text": "x"})


def test_read_only_methods_append_no_events(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1", **_birth())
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
    first.create_room("room-1", "inv-1", **_birth())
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
        "birth": _room_snapshot(before),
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
    # GAP-2 (spec 7.6/I-12): birth state round-trips deterministically.
    assert _room_snapshot(room) == snapshot["birth"]


def test_rebuild_determinism_birth_only(tmp_path):
    """Fixture 1: birth-only room; write-then-fold reproduces every birth
    field including engine_config None (spec 7.6/I-12)."""
    store = JsonlEventStore(tmp_path)
    first = RoomSessionManager(store)
    first.create_room("room-1", "inv-1", **_birth())
    before = _room_snapshot(first.get_room("room-1"))
    rebuilt = RoomSessionManager(JsonlEventStore(tmp_path))
    assert _room_snapshot(rebuilt.get_room("room-1")) == before


def test_rebuild_determinism_birth_plus_joins(tmp_path):
    """Fixture 2: birth + joins; player order, ids, names, hashes and is_dm
    flags round-trip exactly."""
    store = JsonlEventStore(tmp_path)
    first = RoomSessionManager(store)
    first.create_room("room-1", "inv-1", **_birth())
    first.add_player(
        "room-1",
        player_id="player-000000000002",
        display_name="thalia",
        player_token=_token(2),
    )
    first.add_player(
        "room-1",
        player_id="player-000000000003",
        display_name="boromir",
        player_token=_token(3),
    )
    before = _room_snapshot(first.get_room("room-1"))
    rebuilt = RoomSessionManager(JsonlEventStore(tmp_path))
    assert _room_snapshot(rebuilt.get_room("room-1")) == before


def test_rebuild_determinism_with_engine_config(tmp_path):
    """Fixture 3: room WITH engine_config; sub-fields (including None-vs-
    absent values) round-trip exactly."""
    engine = {
        "llm": {
            "base_url": "https://llm.example/v1",
            "model_id": "m-1",
            "api_token": "sk-plain-test",
            "headers": {"X-Test": "1"},
        },
        "system_prompt": "be terse",
        "tool_schema": ["tool-a"],
    }
    store = JsonlEventStore(tmp_path)
    first = RoomSessionManager(store)
    first.create_room("room-1", "inv-1", **_birth(engine_config=engine))
    before = _room_snapshot(first.get_room("room-1"))
    # Anchor the first snapshot to the SUPPLIED input so a read path that
    # silently drops a sub-field cannot pass by degrading both sides equally.
    assert before["engine_config"]["headers"] == {"X-Test": "1"}
    assert before["engine_config"]["system_prompt"] == "be terse"
    assert before["engine_config"]["tool_schema"] == ["tool-a"]
    rebuilt = RoomSessionManager(JsonlEventStore(tmp_path))
    assert _room_snapshot(rebuilt.get_room("room-1")) == before


def test_rebuild_determinism_without_engine_config_key(tmp_path):
    """Fixture 4: hand-written log WITHOUT the engine_config key; fold treats
    absent as None (T-6) and matches a manager created with engine_config=None."""
    root = tmp_path
    _write_line(root, "room-x", 1, "room_created", _birth_payload("room-x", "code-x"))
    store = JsonlEventStore(root)
    manager = RoomSessionManager(store)
    room = manager.get_room("room-x")
    assert room.engine_config is None
    assert _room_snapshot(room) == _room_snapshot(
        RoomSessionManager().create_room("room-x", "code-x", **_birth())
    )


def test_fold_order_follows_seq_despite_file_order(tmp_path):
    """Hand-write the room file with lines OUT of seq order; the store's
    replay sorts by seq, so the fold must reflect seq order (room_created
    first, then the mutations), not file order."""
    root = tmp_path
    # File order is seq 3, seq 2, seq 1 on purpose.
    _write_line(root, "room-x", 3, "chat_appended", {"turn_request": {"turn": 9}})
    _write_line(root, "room-x", 2, "phase_transition", {"phase": "ACTIVE"})
    _write_line(root, "room-x", 1, "room_created", _birth_payload("room-x", "code-x"))
    store = JsonlEventStore(root)
    manager = RoomSessionManager(store)
    # Folded in seq order: the room exists before the later events hit it.
    room = manager.get_room("room-x")
    assert room.phase == Phase.ACTIVE
    assert manager._buffers["room-x"].peek() == [{"turn": 9}]


def test_unknown_kind_fails_loud(tmp_path):
    root = tmp_path
    _write_line(root, "room-x", 1, "room_created", _birth_payload("room-x", "code-x"))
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
    manager.create_room("room-1", "inv-1", **_birth())
    manager.bind_world("room-1", "w1")
    with pytest.raises(PhaseError):
        manager.bind_world("room-1", "w2")
    events = _events(store, "room-1")
    assert [kind for kind, _ in events] == ["room_created", "world_bound"]


def test_start_session_without_world_persists_nothing(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1", **_birth())
    with pytest.raises(PhaseError):
        manager.start_session("room-1", "s1")
    assert [kind for kind, _ in _events(store, "room-1")] == ["room_created"]


def test_default_constructor_creates_no_files(monkeypatch, tmp_path):
    """No event_store: pure in-memory. Nothing may be written anywhere."""
    monkeypatch.chdir(tmp_path)
    manager = RoomSessionManager()
    manager.create_room("room-1", "inv-1", **_birth())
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
    manager.create_room("room-1", "inv-1", **_birth())  # room_created = seq 1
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
    manager.create_room("room-1", "inv-1", **_birth())
    manager.close_room("room-1")
    with pytest.raises(RoomClosedError):
        manager.record_event("room-1", "turn_complete", {})


def test_last_seq_for_returns_latest_seq_of_kind(tmp_path):
    manager, _store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1", **_birth())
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
    manager.create_room("room-1", "inv-1", **_birth())
    with pytest.raises(ValueError):
        manager.last_seq_for("room-1", "session_started")


def test_last_seq_for_unknown_room_raises(tmp_path):
    manager, _store = _make_manager(tmp_path)
    with pytest.raises(RoomNotFoundError):
        manager.last_seq_for("nope", "room_created")


def test_fold_arms_wire_only_kinds_rebuild_clean(tmp_path):
    """A log containing the wire-only kinds (room_joined, room_left, turn_complete,
    dm_tool_result) folds without ValueError and leaves state unchanged: the room
    exists exactly as room_created would have left it (owner membership included)."""
    root = tmp_path
    _write_line(root, "room-x", 1, "room_created", _birth_payload("room-x", "code-x"))
    _write_line(root, "room-x", 2, "turn_complete", {"turn": 1})
    _write_line(root, "room-x", 3, "room_joined", {"room_id": "room-x"})
    _write_line(root, "room-x", 4, "room_left", {"room_id": "room-x"})
    _write_line(root, "room-x", 5, "dm_tool_result", {"tool": "character.create", "result": {"ok": True}})
    store = JsonlEventStore(root)
    manager = RoomSessionManager(store)  # must not raise
    room = manager.get_room("room-x")
    assert room.phase == Phase.OPEN  # none of the wire-only arms mutate state
    assert room.invite_code == "code-x"
    assert room.members() == {OWNER_DISPLAY_NAME: None}  # owner entry from birth
    assert room.world_id is None
    assert room.session_id is None


def test_cross_room_seq_spaces_are_independent(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-a", "inv-a", **_birth())
    manager.create_room("room-b", "inv-b", **_birth())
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
    manager.create_room("room-1", "inv-1", **_birth())  # 1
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
    first.create_room("room-1", "inv-1", **_birth())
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
    _write_line(root, "room-n", 1, "room_created", _birth_payload("room-n", "code-n"))
    _write_line(root, "room-n", 2, "narration", {"text": "the torch flickers", "speaker": None})
    _write_line(root, "room-n", 3, "narration", {"text": "you see a door", "speaker": None})
    store = JsonlEventStore(root)
    manager = RoomSessionManager(store)  # must not raise
    room = manager.get_room("room-n")
    assert room.phase == Phase.OPEN  # the narration arm mutates no state
    assert room.invite_code == "code-n"
    assert room.members() == {OWNER_DISPLAY_NAME: None}


def test_narration_fold_mixed_kinds_order_and_seqs_intact(tmp_path):
    """Narration folds cleanly interleaved with state kinds; a rebuild over the same
    log reproduces the same seq space, world binding and chat buffer."""
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-m", "inv-m", **_birth())  # seq 1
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
    manager.create_room("room-r", "inv-r", **_birth())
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
    manager.create_room("room-mc", "inv-mc", **_birth())
    manager.record_event(
        "room-mc", "membership_changed", {"identity": "P1", "character_id": None}
    )
    manager.record_event(
        "room-mc", "membership_changed", {"identity": "P1", "character_id": "char-1"}
    )

    rebuilt = RoomSessionManager(JsonlEventStore(tmp_path))  # restart over the same root
    room = rebuilt.get_room("room-mc")
    assert room.members() == {OWNER_DISPLAY_NAME: None, "P1": "char-1"}  # last line wins
    assert rebuilt.get_character("room-mc", "P1") == "char-1"
    assert rebuilt.pending_members("room-mc") == [OWNER_DISPLAY_NAME]


# ----------------------------------------------------------------------
# GAP-2 SU-2: add_player, corrupt-log loud failures, cap (I-1), plaintext
# token invariants (I-4, I-5), owner-ref immutability (I-2), idempotency.
# ----------------------------------------------------------------------


def test_add_player_appends_player_joined_and_returns_player(tmp_path):
    manager, store = _make_manager(tmp_path)
    room = manager.create_room("room-1", "inv-1", **_birth())
    player = manager.add_player(
        "room-1",
        player_id="player-000000000002",
        display_name="thalia",
        player_token=_token(2),
    )
    assert player.player_id == "player-000000000002"
    assert player.display_name == "thalia"
    assert player.is_dm is False
    assert player.token_hash == hashlib.sha256(_token(2).encode("utf-8")).hexdigest()
    assert player.room is room  # back-reference assigned
    assert room.players[-1] is player
    assert room.members() == {OWNER_DISPLAY_NAME: None, "thalia": None}
    assert _events(store, "room-1")[-1] == (
        "player_joined",
        {
            "player_id": "player-000000000002",
            "display_name": "thalia",
            "token_hash": player.token_hash,
            "is_dm": False,
        },
    )


def test_add_player_unknown_room_raises(tmp_path):
    manager, _store = _make_manager(tmp_path)
    with pytest.raises(RoomNotFoundError):
        manager.add_player(
            "nope",
            player_id="player-000000000002",
            display_name="thalia",
            player_token=_token(2),
        )


def test_add_player_closed_room_raises(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1", **_birth())
    manager.close_room("room-1")
    before = _events(store, "room-1")
    with pytest.raises(RoomClosedError):
        manager.add_player(
            "room-1",
            player_id="player-000000000002",
            display_name="thalia",
            player_token=_token(2),
        )
    assert _events(store, "room-1") == before  # log untouched


@pytest.mark.parametrize(
    "overrides",
    [
        {"player_id": "player-XYZ"},
        {"player_id": "player-00000000000Z"},
        {"display_name": ""},
        {"display_name": 5},
        {"player_token": "nope"},
        {"player_token": "ABCDEF0123456789ABCDEF0123456789"},
    ],
)
def test_add_player_bad_arg_shapes_leave_log_untouched(tmp_path, overrides):
    """Arg-shape ValueErrors fire BEFORE any mutation/append: the log keeps
    exactly room_created and players stays at 1."""
    kwargs = {
        "player_id": "player-000000000002",
        "display_name": "thalia",
        "player_token": _token(2),
    }
    kwargs.update(overrides)
    manager, store = _make_manager(tmp_path)
    room = manager.create_room("room-1", "inv-1", **_birth())
    with pytest.raises(ValueError):
        manager.add_player("room-1", **kwargs)
    assert len(room.players) == 1
    assert [kind for kind, _ in _events(store, "room-1")] == ["room_created"]


def test_add_player_cap_i1(tmp_path):
    """I-1: owner + 4 joins OK; the 5th join raises RoomFullError and mutates
    nothing (log unchanged, players stays at 5)."""
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1", **_birth())
    for i in range(2, 6):
        manager.add_player(
            "room-1",
            player_id=f"player-{i:012d}",
            display_name=f"p{i}",
            player_token=_token(i),
        )
    room = manager.get_room("room-1")
    assert len(room.players) == 5
    events_before = _events(store, "room-1")
    with pytest.raises(RoomFullError):
        manager.add_player(
            "room-1",
            player_id="player-000000000006",
            display_name="p6",
            player_token=_token(6),
        )
    assert len(room.players) == 5
    assert _events(store, "room-1") == events_before


def test_add_player_duplicate_player_id(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1", **_birth())
    manager.add_player(
        "room-1",
        player_id="player-000000000002",
        display_name="thalia",
        player_token=_token(2),
    )
    events_before = _events(store, "room-1")
    with pytest.raises(ValueError):
        manager.add_player(
            "room-1",
            player_id="player-000000000002",
            display_name="boromir",
            player_token=_token(3),
        )
    assert _events(store, "room-1") == events_before


def test_add_player_duplicate_display_name(tmp_path):
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1", **_birth())
    manager.add_player(
        "room-1",
        player_id="player-000000000002",
        display_name="thalia",
        player_token=_token(2),
    )
    events_before = _events(store, "room-1")
    with pytest.raises(DuplicatePlayerNameError):
        manager.add_player(
            "room-1",
            player_id="player-000000000003",
            display_name="thalia",
            player_token=_token(3),
        )
    assert _events(store, "room-1") == events_before


def test_plaintext_tokens_never_persisted_i4(tmp_path):
    """I-4: no event payload in the room log contains a plaintext owner or
    player token; the log carries only sha256 hexdigests."""
    manager, store = _make_manager(tmp_path)
    manager.create_room("room-1", "inv-1", **_birth())
    manager.add_player(
        "room-1",
        player_id="player-000000000002",
        display_name="thalia",
        player_token=_token(2),
    )
    raw = json.dumps([payload for _, payload in _events(store, "room-1")])
    assert OWNER_TOKEN not in raw
    assert _token(2) not in raw
    assert OWNER_TOKEN_HASH in raw
    assert hashlib.sha256(_token(2).encode("utf-8")).hexdigest() in raw


def test_api_token_only_plaintext_exception_i5(tmp_path):
    """I-5: engine_config.llm.api_token is the ONLY plaintext secret in the
    log; the owner token plaintext does not appear."""
    engine = {
        "llm": {
            "base_url": "https://llm.example/v1",
            "model_id": "m-1",
            "api_token": "sk-or-v1-PLAINTEXT",
            "headers": {},
        },
        "system_prompt": None,
        "tool_schema": None,
    }
    manager, store = _make_manager(tmp_path)
    manager.create_room(
        "room-1", "inv-1", **_birth(engine_config=engine)
    )
    events = _events(store, "room-1")
    raw = json.dumps([payload for _, payload in events])
    assert "sk-or-v1-PLAINTEXT" in raw  # sanctioned exception (A3)
    assert OWNER_TOKEN not in raw
    assert events[0][1]["engine_config"]["llm"]["api_token"] == "sk-or-v1-PLAINTEXT"


def test_mutators_never_change_owner_refs_i2(tmp_path):
    """I-2: owner_player_id == dm_player_id == players[0].player_id and no
    public mutator alters either reference or any is_dm flag."""
    manager, _store = _make_manager(tmp_path)
    room = manager.create_room("room-1", "inv-1", **_birth())
    manager.add_player(
        "room-1",
        player_id="player-000000000002",
        display_name="thalia",
        player_token=_token(2),
    )

    def refs():
        return (
            room.owner_player_id,
            room.dm_player_id,
            [p.is_dm for p in room.players],
        )

    before = refs()
    assert before == (
        OWNER_PLAYER_ID,
        OWNER_PLAYER_ID,
        [True, False],
    )
    manager.bind_world("room-1", "w1")
    manager.transition_phase("room-1", Phase.ACTIVE)
    manager.add_chat("room-1", {"turn": 1})
    manager.mark_pending("room-1", "identity-1")
    manager.set_character("room-1", "identity-1", "char-1")
    manager.set_pending_steer("room-1", "x")
    manager.record_event("room-1", "turn_complete", {"turn": 1})
    manager.close_room("room-1")
    assert refs() == before


def test_fold_room_created_missing_keys_names_all_missing(tmp_path):
    """I-10/A6: a hand-written room_created missing required keys fails loud,
    enumerating ALL missing keys (no .get defaults, no empty-string fallbacks)."""
    root = tmp_path
    payload = _birth_payload("room-x", "code-x")
    del payload["title"]
    del payload["dm_player_id"]
    _write_line(root, "room-x", 1, "room_created", payload)
    store = JsonlEventStore(root)
    with pytest.raises(ValueError) as excinfo:
        RoomSessionManager(store)
    message = str(excinfo.value)
    assert "title" in message
    assert "dm_player_id" in message


def test_fold_room_created_bad_rpg_system_fails_loud(tmp_path):
    root = tmp_path
    _write_line(
        root, "room-x", 1, "room_created", _birth_payload("room-x", "code-x", rpg_system="pbta")
    )
    store = JsonlEventStore(root)
    with pytest.raises(ValueError, match="rpg_system"):
        RoomSessionManager(store)


def test_fold_room_created_dm_owner_mismatch_fails_loud(tmp_path):
    root = tmp_path
    _write_line(
        root,
        "room-x",
        1,
        "room_created",
        _birth_payload("room-x", "code-x", dm_player_id="player-000000000009"),
    )
    store = JsonlEventStore(root)
    with pytest.raises(ValueError, match="dm_player_id"):
        RoomSessionManager(store)


def test_fold_room_created_bad_token_hash_fails_loud(tmp_path):
    root = tmp_path
    owner = {
        "player_id": OWNER_PLAYER_ID,
        "display_name": OWNER_DISPLAY_NAME,
        "token_hash": "not-a-sha256",
    }
    _write_line(root, "room-x", 1, "room_created", _birth_payload("room-x", "code-x", owner=owner))
    store = JsonlEventStore(root)
    with pytest.raises(ValueError, match="token_hash"):
        RoomSessionManager(store)


def test_fold_player_joined_second_dm_fails_loud(tmp_path):
    root = tmp_path
    _write_line(root, "room-x", 1, "room_created", _birth_payload("room-x", "code-x"))
    _write_line(
        root,
        "room-x",
        2,
        "player_joined",
        _join_payload("player-000000000002", "thalia", _token(2), is_dm=True),
    )
    store = JsonlEventStore(root)
    with pytest.raises(ValueError, match="is_dm"):
        RoomSessionManager(store)


def test_fold_player_joined_duplicate_display_name_fails_loud(tmp_path):
    root = tmp_path
    _write_line(root, "room-x", 1, "room_created", _birth_payload("room-x", "code-x"))
    _write_line(
        root, "room-x", 2, "player_joined", _join_payload("player-000000000002", "dm", _token(2))
    )
    store = JsonlEventStore(root)
    with pytest.raises(ValueError, match="display_name"):
        RoomSessionManager(store)


def test_fold_player_joined_duplicate_player_id_fails_loud(tmp_path):
    root = tmp_path
    _write_line(root, "room-x", 1, "room_created", _birth_payload("room-x", "code-x"))
    _write_line(
        root,
        "room-x",
        2,
        "player_joined",
        _join_payload(OWNER_PLAYER_ID, "thalia", _token(2)),
    )
    store = JsonlEventStore(root)
    with pytest.raises(ValueError, match="player_id"):
        RoomSessionManager(store)


def test_fold_player_joined_missing_key_fails_loud(tmp_path):
    root = tmp_path
    _write_line(root, "room-x", 1, "room_created", _birth_payload("room-x", "code-x"))
    payload = _join_payload("player-000000000002", "thalia", _token(2))
    del payload["is_dm"]
    _write_line(root, "room-x", 2, "player_joined", payload)
    store = JsonlEventStore(root)
    with pytest.raises(ValueError, match="is_dm"):
        RoomSessionManager(store)


def test_fold_player_joined_rebuilds_membership_and_order(tmp_path):
    """A valid hand-written join log folds into players + membership in seq
    order (join order beyond position 0)."""
    root = tmp_path
    _write_line(root, "room-x", 1, "room_created", _birth_payload("room-x", "code-x"))
    _write_line(
        root, "room-x", 2, "player_joined", _join_payload("player-000000000002", "thalia", _token(2))
    )
    _write_line(
        root, "room-x", 3, "player_joined", _join_payload("player-000000000003", "boromir", _token(3))
    )
    store = JsonlEventStore(root)
    manager = RoomSessionManager(store)
    room = manager.get_room("room-x")
    assert [p.display_name for p in room.players] == [
        OWNER_DISPLAY_NAME,
        "thalia",
        "boromir",
    ]
    assert room.members() == {OWNER_DISPLAY_NAME: None, "thalia": None, "boromir": None}
    assert room.players[1].character_id is None  # derived view reads membership