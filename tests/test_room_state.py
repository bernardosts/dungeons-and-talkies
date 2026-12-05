"""Deterministic tests for backend/session_state.py.

No randomness, no disk, no engine.
"""

import pytest

from backend.session_state import Phase, PhaseError, RoomSession


def test_initial_phase_is_open():
    session = RoomSession(room_id="room-1", invite_code="inv-1")
    assert session.phase == Phase.OPEN


def test_start_session_opens_active():
    session = RoomSession(room_id="room-1", invite_code="inv-1")
    session.bind_world("world-1")
    session.start_session("sess-1")
    assert session.phase == Phase.ACTIVE
    assert session.world_id == "world-1"
    assert session.session_id == "sess-1"


def test_double_start_rejected():
    session = RoomSession(room_id="room-1", invite_code="inv-1")
    session.bind_world("world-1")
    session.start_session("sess-1")
    with pytest.raises(PhaseError):
        session.start_session("sess-2")


def test_close_from_active():
    session = RoomSession(room_id="room-1", invite_code="inv-1")
    session.bind_world("world-1")
    session.start_session("sess-1")
    session.close()
    assert session.phase == Phase.CLOSED


def test_close_from_open_rejected():
    session = RoomSession(room_id="room-1", invite_code="inv-1")
    with pytest.raises(PhaseError):
        session.close()


def test_no_open_to_closed_skip():
    session = RoomSession(room_id="room-1", invite_code="inv-1")
    with pytest.raises(PhaseError):
        session.transition(Phase.CLOSED)


def test_no_rollback():
    session = RoomSession(room_id="room-1", invite_code="inv-1")
    session.bind_world("world-1")
    session.start_session("sess-1")
    with pytest.raises(PhaseError):
        session.transition(Phase.OPEN)
    session.close()
    with pytest.raises(PhaseError):
        session.transition(Phase.ACTIVE)


def test_membership_pending_then_character():
    session = RoomSession(room_id="room-1", invite_code="inv-1")
    session.set_membership("identity-1", None)
    assert session.get_character("identity-1") is None
    assert session.is_pending("identity-1") is True
    session.set_membership("identity-1", "char-1")
    assert session.get_character("identity-1") == "char-1"
    assert session.is_pending("identity-1") is False


def test_is_pending_unregistered_is_false():
    # An identity that was never registered is NOT pending.
    session = RoomSession(room_id="room-1", invite_code="inv-1")
    assert session.is_pending("never-registered") is False


def test_members_returns_copy():
    session = RoomSession(room_id="room-1", invite_code="inv-1")
    session.set_membership("identity-1", "char-1")
    session.set_membership("identity-2", None)
    members = session.members()
    # The copy returns a snapshot of the internal map.
    assert members["identity-1"] == "char-1"
    assert members["identity-2"] is None
    members["identity-1"] = "mutated"
    # Internal state is unchanged by mutating the returned copy.
    assert session.membership["identity-1"] == "char-1"
    assert session.membership["identity-2"] is None


def test_transition_helper_valid_and_invalid():
    session = RoomSession(room_id="room-1", invite_code="inv-1")
    session.transition(Phase.ACTIVE)
    assert session.phase == Phase.ACTIVE
    with pytest.raises(PhaseError):
        session.transition(Phase.ACTIVE)


def test_bind_world_while_open():
    session = RoomSession(room_id="room-1", invite_code="inv-1")
    session.bind_world("world-1")
    assert session.world_id == "world-1"
    assert session.phase == Phase.OPEN
    assert session.session_id is None


def test_bind_world_after_active_raises():
    session = RoomSession(room_id="room-1", invite_code="inv-1")
    session.bind_world("world-1")
    session.start_session("sess-1")
    with pytest.raises(PhaseError):
        session.bind_world("world-2")


def test_bind_world_twice_raises():
    session = RoomSession(room_id="room-1", invite_code="inv-1")
    session.bind_world("world-1")
    with pytest.raises(PhaseError):
        session.bind_world("world-2")


def test_start_session_without_world_raises():
    session = RoomSession(room_id="room-1", invite_code="inv-1")
    with pytest.raises(PhaseError):
        session.start_session("sess-1")
    assert session.phase == Phase.OPEN
    assert session.session_id is None


def test_start_session_closed_raises():
    session = RoomSession(room_id="room-1", invite_code="inv-1")
    session.bind_world("world-1")
    session.start_session("sess-1")
    session.close()
    with pytest.raises(PhaseError):
        session.start_session("sess-1")


def test_start_session_check_order_phase_first():
    # A CLOSED room with NO bound world must fail on the phase check, not the
    # world-bound check (guards the order of the two PhaseError branches).
    session = RoomSession(room_id="room-1", invite_code="inv-1")
    session.phase = Phase.CLOSED  # unreachable via public API on purpose: CLOSED always
    # implies a bound world, so this is the only state where both guards could fire.
    with pytest.raises(PhaseError, match="phase"):
        session.start_session("sess-2")


def test_start_session_preserves_world():
    session = RoomSession(room_id="room-1", invite_code="inv-1")
    session.bind_world("world-1")
    session.start_session("sess-1")
    assert session.world_id == "world-1"
    assert session.session_id == "sess-1"
    assert session.phase == Phase.ACTIVE
