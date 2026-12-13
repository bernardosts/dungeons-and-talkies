"""Tests for SU-1 (frontend/cli/identity.py): the TokenStore in-memory identity store.

Pure-data unit tests -- no socket, no app, no wire. They pin the exact public contract the
downstream SU-2/SU-3 modules (reconnect.py / commands.py) depend on: set/read round-trip, the
empty state, clear(), the never-reveal redaction guarantee, is_dm role tracking, overwrite
semantics, and the room_id/player_id/invite_code fields.

ASCII only. Modern type syntax. No emoji/arrows/box-drawing anywhere.
"""

from __future__ import annotations

from frontend.cli.identity import TokenStore

# A recognizable secret token for the NEVER-REVEAL test; it must never leak into any output.
_SECRET_TOKEN = "SUPERSECRET-TOKEN-XYZ"


def test_set_get_round_trip() -> None:
    """(1) set() stores an identity; every property returns the stored value."""
    store = TokenStore()
    store.set("tok-1", "room-1", True, "player-1", "INVITE-1")
    assert store.token == "tok-1"
    assert store.room_id == "room-1"
    assert store.is_dm is True
    assert store.player_id == "player-1"
    assert store.invite_code == "INVITE-1"
    assert store.has_token is True


def test_fresh_store_is_empty() -> None:
    """(2) A fresh TokenStore: every property is None, has_token is False, repr is the empty
    marker."""
    store = TokenStore()
    assert store.token is None
    assert store.room_id is None
    assert store.is_dm is None
    assert store.player_id is None
    assert store.invite_code is None
    assert store.has_token is False
    assert repr(store) == "TokenStore(<empty>)"


def test_clear_resets_all_fields() -> None:
    """(3) After set() then clear(): all properties are None and has_token is False."""
    store = TokenStore()
    store.set("tok-1", "room-1", True, "player-1", "INVITE-1")
    store.clear()
    assert store.token is None
    assert store.room_id is None
    assert store.is_dm is None
    assert store.player_id is None
    assert store.invite_code is None
    assert store.has_token is False
    assert repr(store) == "TokenStore(<empty>)"


def test_never_reveals_token_in_repr_or_str() -> None:
    """(4) NEVER-REVEAL (critical): the token value must NOT appear in repr(store) or str(store);
    the redaction marker must be present instead."""
    store = TokenStore()
    store.set(_SECRET_TOKEN, "room-1", True, "player-1", "INVITE-1")
    rendered = repr(store)
    as_str = str(store)
    assert _SECRET_TOKEN not in rendered
    assert _SECRET_TOKEN not in as_str
    assert "<redacted>" in rendered
    assert "<redacted>" in as_str


def test_is_dm_role_reflects_role() -> None:
    """(5) is_dm True and False both round-trip; has_token stays True."""
    store = TokenStore()
    store.set("tok-dm", "room-1", True, "player-1", "INVITE-1")
    assert store.is_dm is True
    assert store.has_token is True
    store.set("tok-player", "room-1", False, "player-2", "INVITE-1")
    assert store.is_dm is False
    assert store.has_token is True


def test_overwrite_second_set_wins() -> None:
    """(6) Overwrite semantics: set() twice with different tokens -- the second value wins
    (documents the safe fallback; the wire issues a token exactly once, so normal flow calls
    set() once per process)."""
    store = TokenStore()
    store.set("tok-first", "room-1", True, "player-1", "INVITE-1")
    store.set("tok-second", "room-1", False, "player-2", "INVITE-2")
    assert store.token == "tok-second"
    assert store.room_id == "room-1"
    assert store.is_dm is False
    assert store.player_id == "player-2"
    assert store.invite_code == "INVITE-2"
    assert store.has_token is True


def test_room_player_invite_round_trip() -> None:
    """(7) room_id / player_id / invite_code round-trip through set() and the read-only
    properties."""
    store = TokenStore()
    store.set("tok-1", "room-xyz", True, "player-xyz", "INVITE-XYZ")
    assert store.room_id == "room-xyz"
    assert store.player_id == "player-xyz"
    assert store.invite_code == "INVITE-XYZ"