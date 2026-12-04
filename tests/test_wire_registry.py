"""Tests for the U3-3 connection registry (pure wire layer).

Deterministic tests: no randomness, no disk, no network. They cover registration,
lookup, binding, removal, role, and per-room gate state.
"""
from __future__ import annotations

import threading

from backend.wire import ConnectionRegistry, Role


def test_register_returns_connection_with_given_identity_and_role() -> None:
    registry = ConnectionRegistry()
    conn = registry.register("conn-1", identity="user-1", role=Role.PLAYER)

    assert conn.conn_id == "conn-1"
    assert conn.identity == "user-1"
    assert conn.role == Role.PLAYER
    assert conn.room_id is None
    assert conn.connected is True


def test_register_is_idempotent_returns_same_object_and_updates_fields() -> None:
    registry = ConnectionRegistry()
    first = registry.register("conn-2", identity="user-a", role=Role.PLAYER)

    same = registry.register("conn-2", identity="user-b", role=Role.DM)

    assert same is first
    assert same.identity == "user-b"
    assert same.role == Role.DM


def test_register_unknown_identity_still_creates_connection_with_none_room() -> None:
    registry = ConnectionRegistry()
    conn = registry.register("conn-3", identity="user-3", role=Role.DM)

    assert conn.room_id is None
    assert conn.identity == "user-3"


def test_lookup_by_identity_finds_registered_connection() -> None:
    registry = ConnectionRegistry()
    registry.register("conn-4", identity="user-4", role=Role.PLAYER)

    found = registry.lookup_by_identity("user-4")

    assert found is not None
    assert found.conn_id == "conn-4"
    assert found.role == Role.PLAYER


def test_lookup_by_identity_unknown_returns_none() -> None:
    registry = ConnectionRegistry()

    assert registry.lookup_by_identity("missing-user") is None


def test_bind_connection_then_lookup_by_room_returns_only_matching_connections() -> None:
    registry = ConnectionRegistry()
    registry.register("conn-5", identity="user-5", role=Role.PLAYER)
    registry.register("conn-6", identity="user-6", role=Role.PLAYER)
    registry.register("conn-7", identity="user-7", role=Role.PLAYER)

    registry.bind_connection("conn-5", room_id="room-1")
    registry.bind_connection("conn-6", room_id="room-1")
    registry.bind_connection("conn-7", room_id="room-2")

    found = registry.lookup_by_room("room-1")

    assert [conn.conn_id for conn in found] == ["conn-5", "conn-6"]
    assert [conn.conn_id for conn in registry.lookup_by_room("room-2")] == ["conn-7"]


def test_bind_connection_noop_for_unknown_conn_id() -> None:
    registry = ConnectionRegistry()
    registry.register("conn-8", identity="user-8", role=Role.PLAYER)

    registry.bind_connection("unknown-conn", room_id="room-x")

    assert registry.role("unknown-conn") is None
    assert [conn.conn_id for conn in registry.lookup_by_room("room-x")] == []
    assert [conn.conn_id for conn in registry.lookup_by_room("room-1")] == []


def test_lookup_by_room_returns_empty_list_for_unbound_room() -> None:
    registry = ConnectionRegistry()

    assert registry.lookup_by_room("room-empty") == []


def test_remove_deletes_connection_and_role_returns_none() -> None:
    registry = ConnectionRegistry()
    registry.register("conn-9", identity="user-9", role=Role.DM)

    registry.remove("conn-9")

    assert registry.lookup_by_identity("user-9") is None
    assert registry.role("conn-9") is None


def test_role_returns_correct_role_for_dm_and_player() -> None:
    registry = ConnectionRegistry()
    registry.register("conn-dm", identity="user-dm", role=Role.DM)
    registry.register("conn-p", identity="user-p", role=Role.PLAYER)

    assert registry.role("conn-dm") == Role.DM
    assert registry.role("conn-p") == Role.PLAYER


def test_role_returns_none_for_unknown_conn_id() -> None:
    registry = ConnectionRegistry()

    assert registry.role("missing-conn") is None


def test_gate_state_defaults_false_and_transitions() -> None:
    registry = ConnectionRegistry()

    assert registry.has_gate("room-1") is False

    registry.open_gate("room-1")
    assert registry.has_gate("room-1") is True

    registry.close_gate("room-1")
    assert registry.has_gate("room-1") is False


def test_gate_flags_are_per_room() -> None:
    registry = ConnectionRegistry()

    registry.open_gate("room-a")
    assert registry.has_gate("room-a") is True
    assert registry.has_gate("room-b") is False

    registry.open_gate("room-b")
    assert registry.has_gate("room-a") is True
    assert registry.has_gate("room-b") is True

    registry.close_gate("room-a")
    assert registry.has_gate("room-a") is False
    assert registry.has_gate("room-b") is True


def test_register_after_bind_preserves_room_id() -> None:
    """Re-registering a bound connection keeps its room_id and updates fields.

    Guards a regression that recreates/resets the Connection on re-register
    and silently drops the room binding.
    """
    registry = ConnectionRegistry()
    first = registry.register("c1", "alice", Role.PLAYER)
    registry.bind_connection("c1", "room-x")
    assert first.room_id == "room-x"

    second = registry.register("c1", "alice2", Role.DM)
    assert second is first  # same object
    assert second.identity == "alice2"  # identity updated
    assert second.role == Role.DM  # role updated
    assert second.room_id == "room-x"  # room_id preserved


def test_lookup_by_room_returns_fresh_isolated_list() -> None:
    """Two lookups return distinct list objects; mutating one does not affect
    the registry or the other lookup result."""
    registry = ConnectionRegistry()
    registry.register("c1", "alice", Role.PLAYER)
    registry.bind_connection("c1", "room-x")

    a = registry.lookup_by_room("room-x")
    b = registry.lookup_by_room("room-x")
    assert a is not b  # fresh list each call
    assert len(a) == 1

    a.append(registry.register("c2", "bob", Role.PLAYER))
    assert len(a) == 2
    assert len(b) == 1  # b unaffected by mutation of a
    assert len(registry.lookup_by_room("room-x")) == 1  # registry unaffected


def test_close_gate_on_never_opened_room_is_safe() -> None:
    """Closing a gate that was never opened leaves has_gate False and does not
    raise or create a spurious entry."""
    registry = ConnectionRegistry()
    registry.close_gate("ghost")
    assert registry.has_gate("ghost") is False


def test_concurrent_access_does_not_raise_and_stays_consistent() -> None:
    """Concurrent register/remove/lookup must not raise (e.g. a
    ``RuntimeError`` from mutating a dict during iteration) and must leave the
    registry in a consistent state."""
    registry = ConnectionRegistry()
    errors: list[Exception] = []
    barrier = threading.Barrier(8)

    def worker(start: int) -> None:
        try:
            barrier.wait()
            for i in range(start, start + 500):
                registry.register(f"c-{start}-{i}", f"id-{i}", Role.PLAYER)
                registry.bind_connection(f"c-{start}-{i}", "room-x")
                registry.role(f"c-{start}-{i}")
                registry.lookup_by_room("room-x")
                registry.lookup_by_identity(f"id-{i}")
                registry.remove(f"c-{start}-{i}")
        except Exception as exc:  # noqa: BLE001 - collect worker errors to assert on
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, errors
    # All 8 * 500 registrations were removed by their own worker.
    assert len(registry.lookup_by_room("room-x")) == 0


def test_unbind_connection_clears_room_binding() -> None:
    """unbind_connection clears room_id and drops the conn from lookup_by_room,
    returning True when a binding was actually cleared."""
    registry = ConnectionRegistry()
    registry.register("c1", "alice", Role.PLAYER)
    registry.bind_connection("c1", "room-x")

    cleared = registry.unbind_connection("c1")

    assert cleared is True
    assert registry.role("c1") is not None
    conn = registry.lookup_by_identity("alice")
    assert conn is not None and conn.room_id is None
    assert registry.lookup_by_room("room-x") == []


def test_unbind_unknown_conn_returns_false() -> None:
    """Unbinding an unknown conn_id is idempotent: returns False, no raise."""
    registry = ConnectionRegistry()

    assert registry.unbind_connection("missing-conn") is False


def test_unbind_twice_returns_false() -> None:
    """The second unbind of an already-unbound conn returns False (no binding to clear)."""
    registry = ConnectionRegistry()
    registry.register("c1", "alice", Role.PLAYER)
    registry.bind_connection("c1", "room-x")

    assert registry.unbind_connection("c1") is True
    assert registry.unbind_connection("c1") is False


def test_unbind_keeps_identity_and_role() -> None:
    """Unbind only clears room_id: identity, role, and the record itself survive."""
    registry = ConnectionRegistry()
    first = registry.register("c1", "alice", Role.DM)
    registry.bind_connection("c1", "room-x")

    registry.unbind_connection("c1")

    assert registry.role("c1") == Role.DM
    same = registry.lookup_by_identity("alice")
    assert same is first
    assert same.room_id is None


def test_get_returns_record_without_mutating() -> None:
    """(HB3-9 test 10) get() is a pure accessor: unknown -> None, known -> the same object,
    and no record is created or modified by the lookup."""
    registry = ConnectionRegistry()
    assert registry.get("conn-get") is None

    conn = registry.register("conn-get", identity="u1", role=Role.PLAYER)

    assert registry.get("conn-get") is conn
    assert registry.get("conn-get") is conn
    # Unknown lookups create no placeholder record (a later register still creates fresh).
    assert registry.get("nope") is None
    assert registry.role("nope") is None
    fresh = registry.register("nope", identity=None, role=Role.PLAYER)
    assert fresh is not conn
    assert fresh.conn_id == "nope"
