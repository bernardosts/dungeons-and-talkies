"""Deterministic tests for backend/session_state.py.

No randomness, no disk, no engine.
"""

import hashlib

import pytest

from backend.session_state import (
    RPG_SYSTEMS,
    EngineConfig,
    LLMConfig,
    Phase,
    PhaseError,
    Player,
    RoomSession,
    is_valid_token_shape,
)


def _make_room_with_players(*specs: tuple[str, str, str, bool]) -> RoomSession:
    """Build a room holding the given (player_id, display_name, token, is_dm)."""
    room = RoomSession(room_id="room-1", invite_code="inv-1")
    for player_id, display_name, token, is_dm in specs:
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        room.players.append(Player(player_id, display_name, token_hash, is_dm))
        room.players[-1].room = room
    return room


TOKEN_A = "a" * 32
TOKEN_B = "b" * 32
TOKEN_C = "c" * 32


def test_rpg_systems_constant():
    assert RPG_SYSTEMS == {"dnd"}


def test_player_field_storage():
    token_hash = hashlib.sha256(TOKEN_A.encode("utf-8")).hexdigest()
    player = Player("player-1", "Alice", token_hash, True)
    assert player.player_id == "player-1"
    assert player.display_name == "Alice"
    assert player.token_hash == token_hash
    assert player.is_dm is True


def test_verify_token_true_wrong_none_empty_malformed():
    token_hash = hashlib.sha256(TOKEN_A.encode("utf-8")).hexdigest()
    player = Player("player-1", "Alice", token_hash, True)
    assert player.verify_token(TOKEN_A) is True
    assert player.verify_token(TOKEN_B) is False
    assert player.verify_token(None) is False
    assert player.verify_token("") is False
    assert player.verify_token("not-a-token") is False
    assert player.verify_token("A" * 32) is False  # uppercase hex
    assert player.verify_token("a" * 31) is False  # too short
    assert player.verify_token("a" * 33) is False  # too long


def test_verify_token_is_pure():
    # I-6: verification has no side effects and no phase dependence.
    room = _make_room_with_players(("player-1", "Alice", TOKEN_A, True))
    player = room.players[0]
    room.bind_world("world-1")
    room.start_session("sess-1")
    before = (room.players[0].token_hash, room.phase, dict(room.membership))
    assert player.verify_token(TOKEN_A) is True
    assert player.verify_token(TOKEN_B) is False
    assert (room.players[0].token_hash, room.phase, dict(room.membership)) == before


def test_is_valid_token_shape():
    assert is_valid_token_shape(TOKEN_A) is True
    assert is_valid_token_shape("0123456789abcdef" * 2) is True
    assert is_valid_token_shape(None) is False
    assert is_valid_token_shape(123) is False
    assert is_valid_token_shape("") is False
    assert is_valid_token_shape("A" * 32) is False
    assert is_valid_token_shape("g" * 32) is False
    assert is_valid_token_shape("a" * 31) is False
    assert is_valid_token_shape("a" * 33) is False


def test_character_id_is_derived_from_membership():
    room = _make_room_with_players(("player-1", "Alice", TOKEN_A, True))
    player = room.players[0]
    assert player.character_id is None  # membership entry pending/absent
    room.set_membership("Alice", "char-1")
    assert player.character_id == "char-1"
    room.set_membership("Alice", "char-2")
    assert player.character_id == "char-2"  # reads the dict live


def test_character_id_follows_display_name_rename():
    room = _make_room_with_players(("player-1", "Alice", TOKEN_A, True))
    player = room.players[0]
    room.set_membership("Alice", "char-1")
    player.display_name = "Bob"
    assert player.character_id is None  # old key no longer matches
    room.set_membership("Bob", "char-1")
    assert player.character_id == "char-1"  # follows the new name


def test_character_id_without_room_is_none():
    player = Player("player-1", "Alice", hashlib.sha256(TOKEN_A.encode()).hexdigest(), False)
    assert player.character_id is None


def test_find_player_by_token_matches_at_first_middle_last():
    # No early exit: matching at any index yields the same correct result.
    room = _make_room_with_players(
        ("player-1", "Alice", TOKEN_A, True),
        ("player-2", "Bob", TOKEN_B, False),
        ("player-3", "Carol", TOKEN_C, False),
    )
    first = room.find_player_by_token(TOKEN_A)
    middle = room.find_player_by_token(TOKEN_B)
    last = room.find_player_by_token(TOKEN_C)
    assert first is room.players[0]
    assert middle is room.players[1]
    assert last is room.players[2]


def test_find_player_by_token_wrong_malformed_empty_returns_none():
    room = _make_room_with_players(("player-1", "Alice", TOKEN_A, True))
    assert room.find_player_by_token(TOKEN_B) is None
    assert room.find_player_by_token(None) is None
    assert room.find_player_by_token("") is None
    assert room.find_player_by_token("zzz") is None
    assert room.find_player_by_token("A" * 32) is None


def test_find_player_by_token_does_not_mutate():
    room = _make_room_with_players(
        ("player-1", "Alice", TOKEN_A, True),
        ("player-2", "Bob", TOKEN_B, False),
    )
    before = [(p.player_id, p.display_name, p.token_hash, p.is_dm) for p in room.players]
    assert room.find_player_by_token(TOKEN_B) is not None
    assert [(p.player_id, p.display_name, p.token_hash, p.is_dm) for p in room.players] == before
    assert len(room.players) == 2


def test_find_player_and_dm_player():
    room = _make_room_with_players(
        ("player-1", "Alice", TOKEN_A, True),
        ("player-2", "Bob", TOKEN_B, False),
    )
    assert room.find_player("player-2") is room.players[1]
    assert room.find_player("nobody") is None
    assert room.dm_player() is room.players[0]
    assert room.dm_player().is_dm is True


def test_dm_player_empty_room_returns_none():
    room = RoomSession(room_id="room-1", invite_code="inv-1")
    assert room.dm_player() is None
    assert room.find_player_by_token(TOKEN_A) is None


def test_room_session_permissive_defaults():
    room = RoomSession(room_id="room-1", invite_code="inv-1")
    assert room.title == ""
    assert room.world_background == ""
    assert room.rpg_system == "dnd"
    assert room.owner_player_id == ""
    assert room.dm_player_id == ""
    assert room.players == []
    assert room.engine_config is None


def test_engine_config_dataclass_defaults():
    config = EngineConfig(llm=LLMConfig(base_url="http://x", model_id="m", api_token="t"))
    assert config.llm.headers == {}
    assert config.system_prompt is None
    assert config.tool_schema is None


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
