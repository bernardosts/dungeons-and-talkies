"""Deterministic tests for backend/wire/messages.py (U3-1 foundation).

No randomness, no disk, no network, no engine. All assertions are exact.
"""

import json

import pytest

from backend.wire import (
    ALL_TYPES,
    WIRE_CLIENT_TYPES,
    WIRE_SERVER_TYPES,
    Approval,
    Cancel,
    Chat,
    DmToolCall,
    Error,
    Event,
    History,
    Narration,
    PendingApproval,
    Resume,
    RoomCreate,
    RoomJoin,
    RoomLeave,
    RoomStatus,
    RunTurn,
    Steer,
    UnknownMessageType,
    WireValidationError,
    from_json,
)

# SessionStart (U4) is not yet re-exported from the backend.wire package
# (the package __init__ is out of U4's touch scope), so it is imported from
# the defining module directly. RoomClose (B6-U2), HarnessState (H1) and the
# GAP-2 unit-5 Auth/AuthOk classes are imported the same way (the package
# __init__ is out of this unit's scope).
from backend.wire.messages import (
    Auth,
    AuthOk,
    CharacterCreate,
    CharacterSelect,
    HarnessState,
    RoomClose,
    SessionStart,
)

# The 23 message types: 15 client + 8 server.
TYPES = [
    ("room.create", RoomCreate),
    ("room.join", RoomJoin),
    ("auth", Auth),
    ("resume", Resume),
    ("chat", Chat),
    ("steer", Steer),
    ("run_turn", RunTurn),
    ("cancel", Cancel),
    ("dm_tool_call", DmToolCall),
    ("approval", Approval),
    ("room.leave", RoomLeave),
    ("room.close", RoomClose),
    ("session_start", SessionStart),
    ("character_select", CharacterSelect),
    ("character_create", CharacterCreate),
    ("narration", Narration),
    ("event", Event),
    ("room_status", RoomStatus),
    ("auth_ok", AuthOk),
    ("harness_state", HarnessState),
    ("pending_approval", PendingApproval),
    ("error", Error),
    ("history", History),
]

# Representative per-type payload fields (room_id is always supplied by the
# callers below via the raw dicts).
TYPE_FIELDS = {
    "room.create": {"name": "r1", "title": "r1"},
    "room.join": {"name": "r1", "invite_code": "inv", "room_id": "r1"},
    "auth": {"room_id": "r1", "token": "tok"},
    "chat": {"text": "hi", "room_id": "r1"},
    "steer": {"text": "hi", "room_id": "r1"},
    "run_turn": {"room_id": "r1"},
    "cancel": {"room_id": "r1"},
    "dm_tool_call": {"tool": "dice.roll", "args": {"a": 1}, "room_id": "r1"},
    "approval": {
        "approval_id": "a1",
        "decision": "approve",
        "edits": {"e": 1},
        "room_id": "r1",
    },
    "room.leave": {"room_id": "r1"},
    "room.close": {"room_id": "r1"},
    "session_start": {"room_id": "r1", "title": "Hook"},
    "character_select": {"character_id": "char-1", "room_id": "r1"},
    "character_create": {
        "name": "Thorin",
        "room_id": "r1",
        "template": "fighter",
        "data": {"hp": 10},
    },
    "resume": {"seq": 42, "room_id": "r1"},
    "narration": {"text": "hi"},
    "event": {"seq": 1, "kind": "state", "payload": {"x": 1}},
    "room_status": {"status": "open"},
    "auth_ok": {"room_id": "r1", "player_id": "p1", "is_dm": True},
    "harness_state": {"state": "started", "turn_seq": 3},
    "pending_approval": {"approval_id": "a1", "tool": "dice.roll", "summary": "roll"},
    "error": {"message": "boom"},
    "history": {"narration": ["n1"], "roster": {"a": 1}, "encounter": {"b": 1}},
}


def test_round_trip_for_all_types():
    """from_json(msg.to_json()) == msg for every one of the 23 types."""
    for type_, cls in TYPES:
        msg = cls(**TYPE_FIELDS[type_])
        assert from_json(msg.to_json()) == msg


def test_to_json_emits_type_and_room_id():
    """Every to_json() output parses to a dict containing type and room_id."""
    for type_, cls in TYPES:
        msg = cls(**TYPE_FIELDS[type_])
        data = json.loads(msg.to_json())
        assert data["type"] == cls._TYPE
        assert "room_id" in data


def test_narration_omits_and_includes_speaker():
    data = json.loads(Narration(text="x").to_json())
    assert data["type"] == "narration"
    assert "speaker" not in data
    assert data["room_id"] is None
    data_with_speaker = json.loads(Narration(text="x", speaker="DM").to_json())
    assert data_with_speaker["speaker"] == "DM"


def test_approval_omits_and_includes_edits():
    data = json.loads(
        Approval(approval_id="a1", decision="approve", room_id="r1").to_json()
    )
    assert "edits" not in data
    data_with_edits = json.loads(
        Approval(
            approval_id="a1", decision="approve", room_id="r1", edits={"e": 1}
        ).to_json()
    )
    assert data_with_edits["edits"] == {"e": 1}


def test_from_json_maps_each_type_to_correct_dataclass():
    """Each known type string maps to its dataclass (19 assertions)."""
    for type_, cls in TYPES:
        raw = {"type": type_, "room_id": "r1", **TYPE_FIELDS[type_]}
        # room.create is the bootstrap message and must NOT carry a room_id.
        if type_ == "room.create":
            raw.pop("room_id")
        result = from_json(json.dumps(raw))
        assert isinstance(result, cls)


def test_from_json_bogus_type_raises_wire_validation_error():
    with pytest.raises(WireValidationError):
        from_json('{"type":"bogus","room_id":"r1"}')


def test_from_json_missing_type_raises():
    with pytest.raises(WireValidationError):
        from_json('{"room_id":"r1"}')


def test_from_json_missing_room_id_raises():
    with pytest.raises(WireValidationError):
        from_json('{"type":"chat"}')


def test_from_json_room_id_not_a_string_raises():
    with pytest.raises(WireValidationError):
        from_json('{"type":"chat","room_id":123}')


def test_from_json_empty_room_id_raises():
    with pytest.raises(WireValidationError):
        from_json('{"type":"chat","room_id":""}')


def test_from_json_room_create_with_null_room_id_succeeds():
    msg = from_json('{"type":"room.create","room_id":null,"name":"X","title":"T"}')
    assert isinstance(msg, RoomCreate)


def test_from_json_invalid_decision_raises():
    with pytest.raises(WireValidationError):
        from_json(
            '{"type":"approval","room_id":"r1","approval_id":"a1","decision":"maybe"}'
        )


def test_deterministic_room_create_string():
    expected = '{"name":"X","room_id":null,"type":"room.create"}'
    assert RoomCreate(name="X").to_json() == expected


def test_all_types_cover_and_disjoint():
    assert ALL_TYPES == WIRE_CLIENT_TYPES | WIRE_SERVER_TYPES
    assert len(WIRE_CLIENT_TYPES) == 15
    assert len(WIRE_SERVER_TYPES) == 8
    assert len(ALL_TYPES) == 23
    assert WIRE_CLIENT_TYPES.isdisjoint(WIRE_SERVER_TYPES)


def test_wire_client_types_matches_dispatch_client_keys():
    """WIRE_CLIENT_TYPES must equal the client keys of _DISPATCH.

    Regression lock: session_start was fully implemented (dataclass, _DISPATCH,
    routing, host_bridge handler) but missing from the WIRE_CLIENT_TYPES
    registry. The registry is now pinned to the parsing path itself, so any
    new _DISPATCH entry absent from a type set fails here.
    """
    from backend.wire.messages import _DISPATCH

    assert WIRE_CLIENT_TYPES == frozenset(_DISPATCH) - WIRE_SERVER_TYPES
    assert "session_start" in WIRE_CLIENT_TYPES


def test_session_start_round_trip_through_dispatch_path():
    """Serialize a SessionStart -> _DISPATCH resolves it -> from_json yields the
    same dataclass. Proves session_start is a recognized client type on the
    same parse path every wire test uses."""
    from backend.wire.messages import _DISPATCH

    assert _DISPATCH["session_start"] is SessionStart
    frame = SessionStart(room_id="r1", title="Hook").to_json()
    msg = from_json(frame)
    assert isinstance(msg, SessionStart)
    assert msg == SessionStart(room_id="r1", title="Hook")


# HarnessState (H1): live-only server lifecycle frame, same class of fact as
# room_status (live-only, never persisted, room_id null on the wire).

HARNESS_STATES = (
    "started",
    "queued",
    "gate_resolved",
    "complete",
    "failed",
    "canceled",
    "reaped",
)


def test_harness_state_round_trip_through_dispatch_path():
    """Serialize a HarnessState -> _DISPATCH resolves it -> from_json yields
    the same dataclass. Proves harness_state is a recognized server type on
    the same parse path every wire test uses."""
    from backend.wire.messages import _DISPATCH

    assert _DISPATCH["harness_state"] is HarnessState
    assert "harness_state" in WIRE_SERVER_TYPES
    frame = HarnessState(state="started", turn_seq=7).to_json()
    data = json.loads(frame)
    assert data["type"] == "harness_state"
    assert data["state"] == "started"
    assert data["turn_seq"] == 7
    assert data["room_id"] is None
    msg = from_json(frame)
    assert isinstance(msg, HarnessState)
    assert msg == HarnessState(state="started", turn_seq=7)


def test_harness_state_round_trips_for_every_state():
    """Serialize -> parse -> equal for every documented state value."""
    for state in HARNESS_STATES:
        msg = HarnessState(state=state, turn_seq=1)
        assert from_json(msg.to_json()) == msg


def test_harness_state_accepts_undocumented_state_value():
    """Consistency with RoomStatus: the state set is documented, not enforced
    on parse (RoomStatus.status membership is likewise unenforced)."""
    msg = from_json('{"type":"harness_state","state":"future","turn_seq":1}')
    assert isinstance(msg, HarnessState)
    assert msg.state == "future"


def test_unknown_message_type_is_unknown_message_type():
    """UnknownMessageType subclasses WireValidationError."""
    assert issubclass(UnknownMessageType, WireValidationError)


# Required payload-field validation (hardening over the minimal envelope
# validation): a missing or null mandatory field is rejected rather than
# silently producing a degenerate message.


def test_missing_required_payload_fields_raise():
    cases = [
        '{"type":"room.create","room_id":null}',
        '{"type":"room.create","room_id":null,"name":null}',
        '{"type":"chat","room_id":"r1"}',
        '{"type":"chat","room_id":"r1","text":null}',
        '{"type":"steer","room_id":"r1"}',
        '{"type":"room.join","room_id":"r1","name":"n"}',
        '{"type":"room.join","room_id":"r1","invite_code":"i"}',
        '{"type":"dm_tool_call","room_id":"r1","tool":"dice.roll"}',
        '{"type":"dm_tool_call","room_id":"r1","tool":"dice.roll","args":null}',
        '{"type":"dm_tool_call","room_id":"r1","tool":"dice.roll","args":[1,2]}',
        '{"type":"event","seq":1,"kind":"state"}',
        '{"type":"event","kind":"state","payload":{}}',
        '{"type":"room_status"}',
        '{"type":"harness_state"}',
        '{"type":"harness_state","state":"started"}',
        '{"type":"harness_state","turn_seq":3}',
        '{"type":"pending_approval","tool":"t"}',
        '{"type":"error"}',
        '{"type":"history","roster":{},"encounter":{}}',
    ]
    for raw in cases:
        with pytest.raises(WireValidationError):
            from_json(raw)


def test_valid_required_payload_fields_pass():
    # Every type with all mandatory fields present round-trips cleanly.
    for type_, cls in TYPES:
        msg = cls(**TYPE_FIELDS[type_])
        assert from_json(msg.to_json()) == msg


def test_from_json_room_join_without_room_id_succeeds():
    """Design 2: room.join carries only name + invite_code; room_id is absent."""
    msg = from_json('{"type":"room.join","name":"n","invite_code":"i"}')
    assert isinstance(msg, RoomJoin)
    assert msg.name == "n"
    assert msg.invite_code == "i"
    assert msg.room_id is None


def test_from_json_room_join_with_null_room_id_succeeds():
    """room.join with an explicit null room_id parses to room_id=None."""
    msg = from_json('{"type":"room.join","room_id":null,"name":"n","invite_code":"i"}')
    assert isinstance(msg, RoomJoin)
    assert msg.room_id is None


def test_room_join_without_room_id_round_trips():
    """RoomJoin with no room_id round-trips and emits room_id:null."""
    msg = RoomJoin(name="n", invite_code="i")
    data = json.loads(msg.to_json())
    assert data["type"] == "room.join"
    assert data["room_id"] is None
    assert from_json(msg.to_json()) == msg


def test_from_json_room_join_with_empty_room_id_raises():
    """A present-but-empty room_id on room.join is rejected."""
    with pytest.raises(WireValidationError):
        from_json('{"type":"room.join","room_id":"","name":"n","invite_code":"i"}')


def test_resume_requires_room_id_and_seq():
    """resume needs both a non-empty room_id (envelope) and an integer seq."""
    with pytest.raises(WireValidationError):
        from_json('{"type":"resume","room_id":"r1"}')
    with pytest.raises(WireValidationError):
        from_json('{"type":"resume","seq":1}')


def test_resume_rejects_non_integer_seq():
    """A non-integer (or boolean) seq on resume is rejected."""
    with pytest.raises(WireValidationError):
        from_json('{"type":"resume","room_id":"r1","seq":"x"}')
    with pytest.raises(WireValidationError):
        from_json('{"type":"resume","room_id":"r1","seq":true}')


def test_resume_round_trip():
    """resume with a seq round-trips and emits seq + room_id."""
    msg = Resume(room_id="r1", seq=42)
    data = json.loads(msg.to_json())
    assert data["type"] == "resume"
    assert data["seq"] == 42
    assert data["room_id"] == "r1"
    assert from_json(msg.to_json()) == msg


# SessionStart (U4): required non-null room_id, optional string title.


def test_session_start_minimal_round_trip():
    """The minimal frame parses to SessionStart(room_id, title=None); the
    round-trip preserves both fields and omits title when None."""
    msg = from_json('{"type":"session_start","room_id":"r1"}')
    assert isinstance(msg, SessionStart)
    assert msg == SessionStart(room_id="r1", title=None)
    data = json.loads(msg.to_json())
    assert data["type"] == "session_start"
    assert data["room_id"] == "r1"
    assert "title" not in data
    assert from_json(msg.to_json()) == msg


def test_session_start_with_title_preserved_and_round_trips():
    msg = from_json('{"type":"session_start","room_id":"r1","title":"Hook"}')
    assert isinstance(msg, SessionStart)
    assert msg.title == "Hook"
    data = json.loads(msg.to_json())
    assert data["title"] == "Hook"
    assert from_json(msg.to_json()) == msg


def test_session_start_to_json_is_deterministic():
    expected = '{"room_id":"r1","title":"Hook","type":"session_start"}'
    assert SessionStart(room_id="r1", title="Hook").to_json() == expected


def test_session_start_missing_room_id_raises():
    with pytest.raises(WireValidationError):
        from_json('{"type":"session_start"}')


def test_room_close_minimal_round_trip():
    """B6-U2: room.close carries only the room_id envelope (no payload fields)."""
    msg = from_json('{"type":"room.close","room_id":"r1"}')
    assert isinstance(msg, RoomClose)
    assert msg.room_id == "r1"
    assert msg.to_json() == '{"room_id":"r1","type":"room.close"}'


def test_room_close_missing_room_id_raises():
    with pytest.raises(WireValidationError):
        from_json('{"type":"room.close"}')


def test_room_close_null_room_id_raises():
    with pytest.raises(WireValidationError):
        from_json('{"type":"room.close","room_id":null}')


def test_session_start_null_room_id_raises():
    with pytest.raises(WireValidationError):
        from_json('{"type":"session_start","room_id":null}')


# Unit 9a: character_select / character_create -- required non-null fields,
# optional template/data omitted from to_json when None.


def test_character_select_minimal_round_trip():
    msg = from_json('{"type":"character_select","character_id":"char-1","room_id":"r1"}')
    assert isinstance(msg, CharacterSelect)
    assert msg == CharacterSelect(character_id="char-1", room_id="r1")
    assert msg.to_json() == '{"character_id":"char-1","room_id":"r1","type":"character_select"}'


def test_character_select_missing_character_id_raises():
    with pytest.raises(WireValidationError):
        from_json('{"type":"character_select","room_id":"r1"}')


def test_character_create_minimal_round_trip_omits_optional_fields():
    msg = from_json('{"type":"character_create","name":"Thorin","room_id":"r1"}')
    assert isinstance(msg, CharacterCreate)
    assert msg == CharacterCreate(name="Thorin", room_id="r1", template=None, data=None)
    data = json.loads(msg.to_json())
    assert "template" not in data
    assert "data" not in data
    assert from_json(msg.to_json()) == msg


def test_character_create_with_optional_fields_preserved():
    msg = from_json(
        '{"type":"character_create","name":"Thorin","room_id":"r1",'
        '"template":"fighter","data":{"hp":10}}'
    )
    assert isinstance(msg, CharacterCreate)
    assert msg.template == "fighter"
    assert msg.data == {"hp": 10}
    assert from_json(msg.to_json()) == msg


def test_character_create_missing_name_raises():
    with pytest.raises(WireValidationError):
        from_json('{"type":"character_create","room_id":"r1"}')


def test_character_create_bad_optional_field_types_raise():
    with pytest.raises(WireValidationError):
        from_json('{"type":"character_create","name":"x","room_id":"r1","template":5}')
    with pytest.raises(WireValidationError):
        from_json('{"type":"character_create","name":"x","room_id":"r1","data":"hp"}')


def test_character_select_non_string_character_id_raises():
    """Unit 9a D4: character_id must be a str (session_start.title convention)."""
    for value in ("123", "{}", "[]", "true"):
        raw = '{"type":"character_select","character_id":' + value + ',"room_id":"r1"}'
        with pytest.raises(WireValidationError):
            from_json(raw)


def test_character_create_non_string_name_raises():
    """Unit 9a D4: name must be a str (session_start.title convention)."""
    for value in ("123", "{}", "[]", "true"):
        raw = '{"type":"character_create","name":' + value + ',"room_id":"r1"}'
        with pytest.raises(WireValidationError):
            from_json(raw)


def test_session_start_non_string_title_raises():
    for title in ('123', "{}", "[]", "true"):
        raw = '{"type":"session_start","room_id":"r1","title":' + title + '}'
        with pytest.raises(WireValidationError):
            from_json(raw)


def test_session_start_null_title_parses_to_none():
    """Convention: an explicit null title is treated as absent -> None."""
    msg = from_json('{"type":"session_start","room_id":"r1","title":null}')
    assert isinstance(msg, SessionStart)
    assert msg.title is None


# GAP-2 unit 5 (8.1): RoomCreate room-definition fields; world_background,
# rpg_system and engine_config are optional, but title is REQUIRED on the wire
# (R-6 enforced: from_json rejects a missing/null title -- asserted below).


def test_room_create_with_8_1_fields_round_trips():
    """All 8.1 fields present: they survive the round-trip and are emitted."""
    raw = (
        '{"type":"room.create","name":"Owner","title":"My Room",'
        '"world_background":"bg","rpg_system":"dnd",'
        '"engine_config":{"a":1}}'
    )
    msg = from_json(raw)
    assert isinstance(msg, RoomCreate)
    assert msg.name == "Owner"
    assert msg.title == "My Room"
    assert msg.world_background == "bg"
    assert msg.rpg_system == "dnd"
    assert msg.engine_config == {"a": 1}
    assert from_json(msg.to_json()) == msg
    data = json.loads(msg.to_json())
    assert data["room_id"] is None
    assert data["title"] == "My Room"
    assert data["world_background"] == "bg"
    assert data["rpg_system"] == "dnd"
    assert data["engine_config"] == {"a": 1}


def test_room_create_without_8_1_fields_omits_them():
    """Absent (or null) optional fields are omitted from to_json; a null/absent
    wire title is now REJECTED at parse (R-6 enforced), while the 8.1 fields
    are still omitted when None on direct construction."""
    msg = RoomCreate(name="X")
    data = json.loads(msg.to_json())
    assert data == {"name": "X", "room_id": None, "type": "room.create"}
    for field in ("title", "world_background", "rpg_system", "engine_config"):
        assert field not in data
    # A null (or absent) wire title is rejected -- R-6 parse-time enforcement.
    with pytest.raises(WireValidationError):
        from_json('{"type":"room.create","name":"X","title":null}')
    with pytest.raises(WireValidationError):
        from_json('{"type":"room.create","name":"X"}')


def test_room_create_8_1_field_type_mismatches_raise():
    """Optional fields are type-checked when present; title presence IS
    enforced at parse (R-6), the rest stay optional."""
    for raw in (
        '{"type":"room.create","name":"X","title":123}',
        '{"type":"room.create","name":"X","world_background":[]}',
        '{"type":"room.create","name":"X","rpg_system":true}',
        '{"type":"room.create","name":"X","engine_config":[1]}',
    ):
        with pytest.raises(WireValidationError):
            from_json(raw)


# GAP-2 unit 5 (8.2): inbound Auth + canonical outbound AuthOk.


def test_auth_round_trip_through_dispatch_path():
    """Serialize an Auth -> _DISPATCH resolves it -> from_json yields the same
    dataclass (auth is a recognized client type on the parse path)."""
    from backend.wire.messages import _DISPATCH

    assert _DISPATCH["auth"] is Auth
    assert "auth" in WIRE_CLIENT_TYPES
    frame = Auth(room_id="r1", token="tok").to_json()
    data = json.loads(frame)
    assert data == {"type": "auth", "room_id": "r1", "token": "tok"}
    msg = from_json(frame)
    assert isinstance(msg, Auth)
    assert msg == Auth(room_id="r1", token="tok")


def test_auth_requires_room_id_and_token():
    """room_id is validated by the envelope rule (non-empty string); token is
    a required payload field."""
    with pytest.raises(WireValidationError):
        from_json('{"type":"auth"}')
    with pytest.raises(WireValidationError):
        from_json('{"type":"auth","room_id":""}')
    with pytest.raises(WireValidationError):
        from_json('{"type":"auth","room_id":"r1"}')
    with pytest.raises(WireValidationError):
        from_json('{"type":"auth","room_id":"r1","token":null}')


def test_auth_ok_serializes_exact_rule_d2_shape():
    """AuthOk emits EXACTLY {type, room_id, player_id, is_dm} -- the shape
    host_bridge._on_auth emits (RULE D2; SU-D imports this class). is_dm is
    a bool and is always emitted (False included; only None is omitted)."""
    assert AuthOk(room_id="r1", player_id="p1", is_dm=True).to_json() == (
        '{"is_dm":true,"player_id":"p1","room_id":"r1","type":"auth_ok"}'
    )
    data = json.loads(AuthOk(room_id="r1", player_id="p1", is_dm=False).to_json())
    assert data == {
        "type": "auth_ok",
        "room_id": "r1",
        "player_id": "p1",
        "is_dm": False,
    }


def test_auth_ok_round_trip_and_dispatch():
    """auth_ok is a recognized server type on the parse path and round-trips."""
    from backend.wire.messages import _DISPATCH

    assert _DISPATCH["auth_ok"] is AuthOk
    assert "auth_ok" in WIRE_SERVER_TYPES
    msg = AuthOk(room_id="r1", player_id="p1", is_dm=False)
    assert from_json(msg.to_json()) == msg


def test_auth_ok_missing_payload_fields_raise():
    with pytest.raises(WireValidationError):
        from_json('{"type":"auth_ok","room_id":"r1"}')
    with pytest.raises(WireValidationError):
        from_json('{"type":"auth_ok","room_id":"r1","player_id":"p1"}')
    with pytest.raises(WireValidationError):
        from_json('{"type":"auth_ok","room_id":"r1","player_id":"p1","is_dm":"yes"}')
