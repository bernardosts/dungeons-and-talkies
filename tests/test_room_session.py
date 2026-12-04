"""Deterministic tests for backend/room_session.py (no randomness, no disk,
no engine). Composes the standalone session_state, turn_buffer and room_lock
modules."""

import pytest

from backend.room_session import (
    RoomClosedError,
    RoomNotFoundError,
    RoomSessionManager,
)
from backend.session_state import Phase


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
