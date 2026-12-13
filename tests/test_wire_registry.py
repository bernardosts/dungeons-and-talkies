"""Tests for the connection registry (token identity, pure wire layer).

Deterministic tests: no randomness, no disk, no network. They cover record
shape, register/authenticate/deauthenticate lifecycle, lookup, removal,
purity, and per-room gate state.

DEVIATION FROM BRIEF (stated, not silent): the brief mandates
``from backend.wire.session_registry import ...``, but that FAILS before
SU-2: importing ANY backend.wire.* submodule runs backend/wire/__init__.py,
whose :13 imports .dispatch, and dispatch.py:33 imports Role from
session_registry (a unit-4 file). So the module is loaded directly from its
file path via importlib, bypassing the package __init__ entirely. This also
matches C-I-9: the registry is tested as a standalone pure module.
"""
from __future__ import annotations

import dataclasses
import importlib.util
import inspect
import sys
import threading
from pathlib import Path

_MODULE_PATH = (
    Path(__file__).resolve().parents[1] / "backend" / "wire" / "session_registry.py"
)


def _load_registry_module():
    spec = importlib.util.spec_from_file_location(
        "session_registry_under_test", _MODULE_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses._is_type looks up sys.modules[cls.__module__]; register the
    # module under its own name BEFORE exec so that lookup succeeds.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_module = _load_registry_module()
Connection = _module.Connection
ConnectionRegistry = _module.ConnectionRegistry


# --- C-I-1 (API half): record shape, no role/identity anywhere. ---


def test_record_shape_register_yields_unauthenticated_record() -> None:
    """C-I-1 registry half: register() creates a record whose only fields are
    conn_id/room_id/player_id, with room_id/player_id None (unauthenticated).
    No role/identity parameter exists on the public surface."""
    registry = ConnectionRegistry()

    register_sig = inspect.signature(ConnectionRegistry.register)
    authenticate_sig = inspect.signature(ConnectionRegistry.authenticate)
    assert list(register_sig.parameters) == ["self", "conn_id"]
    assert list(authenticate_sig.parameters) == [
        "self",
        "conn_id",
        "room_id",
        "player_id",
    ]

    conn = registry.register("conn-1")
    assert conn.conn_id == "conn-1"
    assert conn.room_id is None
    assert conn.player_id is None


# --- C-I-11 (registry half): no secrets, exact field set. ---


def test_no_secrets_dataclass_fields_are_exactly_three() -> None:
    """C-I-11 registry half: the dataclass carries exactly
    {conn_id, room_id, player_id}; no token-like field exists."""
    field_names = {f.name for f in dataclasses.fields(Connection)}

    assert field_names == {"conn_id", "room_id", "player_id"}
    assert not any("token" in name for name in field_names)


# --- C-I-3 registry half + register idempotence. ---


def test_register_idempotent_returns_same_object_untouched() -> None:
    """Re-registering a known conn_id returns the SAME object with NO field
    mutation (the old overwrite behavior is gone)."""
    registry = ConnectionRegistry()
    first = registry.register("conn-2")
    assert registry.authenticate("conn-2", "room-1", "player-a") is True

    second = registry.register("conn-2")

    assert second is first
    assert second.room_id == "room-1"
    assert second.player_id == "player-a"


def test_authenticate_binds_atomically_and_appears_in_lookup_by_room() -> None:
    """C-I-3 registry half: after a successful auth the conn is in
    lookup_by_room(room_id); both fields are set by the single call."""
    registry = ConnectionRegistry()
    registry.register("conn-3")

    assert registry.authenticate("conn-3", "room-1", "player-3") is True

    # No public single-field setter exists: room_id is never bound without
    # authenticating (bind_connection/unbind_connection are gone).
    assert not hasattr(registry, "bind_connection")
    assert not hasattr(registry, "unbind_connection")
    assert not hasattr(registry, "lookup_by_identity")
    assert not hasattr(registry, "role")

    conn = registry.get("conn-3")
    assert conn is not None
    assert conn.room_id == "room-1"
    assert conn.player_id == "player-3"
    assert [c.conn_id for c in registry.lookup_by_room("room-1")] == ["conn-3"]


def test_authenticate_unknown_conn_returns_false_and_creates_nothing() -> None:
    """authenticate() on an unknown conn_id returns False and mutates nothing
    (no record is created)."""
    registry = ConnectionRegistry()

    assert registry.authenticate("missing-conn", "room-1", "player-9") is False

    assert registry.get("missing-conn") is None
    assert registry.lookup_by_room("room-1") == []


def test_authenticate_twice_returns_false_and_mutates_nothing() -> None:
    """C-I-6: re-auth on an authenticated conn returns False and leaves every
    field untouched (a second auth cannot rebind the conn elsewhere)."""
    registry = ConnectionRegistry()
    registry.register("conn-6")
    assert registry.authenticate("conn-6", "room-1", "player-6") is True
    before = registry.get("conn-6")

    assert registry.authenticate("conn-6", "room-2", "player-other") is False

    assert before.room_id == "room-1"
    assert before.player_id == "player-6"
    assert [c.conn_id for c in registry.lookup_by_room("room-1")] == ["conn-6"]
    assert registry.lookup_by_room("room-2") == []


def test_unauthenticated_conns_never_appear_in_lookup_by_room() -> None:
    """C-I-2 registry half: unauthenticated conns are excluded from
    lookup_by_room for every non-None room_id."""
    registry = ConnectionRegistry()
    for i in range(3):
        registry.register(f"conn-{i}")

    assert registry.lookup_by_room("room-1") == []
    assert registry.lookup_by_room("room-2") == []


# --- C-I-5 registry half: deauthenticate. ---


def test_deauthenticate_clears_both_fields_and_keeps_record() -> None:
    """C-I-5 registry half: deauthenticate() clears room_id AND player_id
    together, keeps the record (get is not None), and drops the conn from
    lookup_by_room."""
    registry = ConnectionRegistry()
    first = registry.register("conn-d")
    registry.authenticate("conn-d", "room-1", "player-d")

    registry.deauthenticate("conn-d")

    assert first.room_id is None
    assert first.player_id is None
    assert registry.get("conn-d") is first  # record kept
    assert registry.lookup_by_room("room-1") == []


def test_deauthenticate_unknown_conn_is_silent_noop() -> None:
    """C-I-5 registry half / 7.3 tolerance: deauthenticate() on an unknown
    (or already-removed) conn_id is a silent no-op returning None; nothing is
    created."""
    registry = ConnectionRegistry()

    assert registry.deauthenticate("missing-conn") is None
    assert registry.get("missing-conn") is None

    registry.remove("missing-conn")  # removing an already-absent conn is fine
    assert registry.deauthenticate("missing-conn") is None


def test_deauthenticate_unauthenticated_conn_is_idempotent() -> None:
    """deauthenticate() on a present-but-unauthenticated conn sets both fields
    to None (idempotent) and keeps the record."""
    registry = ConnectionRegistry()
    conn = registry.register("conn-i")

    assert registry.deauthenticate("conn-i") is None

    assert conn.room_id is None
    assert conn.player_id is None
    assert registry.get("conn-i") is conn
    # The conn can authenticate again after deauth.
    assert registry.authenticate("conn-i", "room-1", "player-i") is True


def test_removed_conn_id_deauthenticate_is_silent() -> None:
    """Teardown race: a deauthenticate arriving after remove() is a no-op."""
    registry = ConnectionRegistry()
    registry.register("conn-r")
    registry.authenticate("conn-r", "room-1", "player-r")

    registry.remove("conn-r")
    assert registry.deauthenticate("conn-r") is None
    assert registry.get("conn-r") is None


# --- C-I-5 registry half: remove. ---


def test_remove_deletes_record_and_reregister_yields_fresh_unauthenticated() -> None:
    """C-I-5 registry half: remove() deletes; get() returns None; a later
    register of the same conn_id yields a fresh unauthenticated record."""
    registry = ConnectionRegistry()
    first = registry.register("conn-9")
    registry.authenticate("conn-9", "room-1", "player-9")

    registry.remove("conn-9")

    assert registry.get("conn-9") is None
    assert registry.lookup_by_room("room-1") == []
    fresh = registry.register("conn-9")
    assert fresh is not first
    assert fresh.room_id is None
    assert fresh.player_id is None


def test_remove_unknown_conn_id_is_silent() -> None:
    """remove() on an unknown conn_id does not raise."""
    registry = ConnectionRegistry()

    assert registry.remove("missing-conn") is None


# --- C-I-4: zombie rule, allow both. ---


def test_zombie_rule_two_conns_same_player_both_bound() -> None:
    """C-I-4: two conns authenticated for the SAME player_id in the same room
    are BOTH in lookup_by_room / lookup_by_player; neither evicts the other."""
    registry = ConnectionRegistry()
    registry.register("conn-a")
    registry.register("conn-b")

    assert registry.authenticate("conn-a", "room-1", "player-z") is True
    assert registry.authenticate("conn-b", "room-1", "player-z") is True

    assert [c.conn_id for c in registry.lookup_by_room("room-1")] == [
        "conn-a",
        "conn-b",
    ]
    assert [c.conn_id for c in registry.lookup_by_player("room-1", "player-z")] == [
        "conn-a",
        "conn-b",
    ]
    # Neither disturbed: both still carry the same binding.
    assert registry.get("conn-a").player_id == "player-z"
    assert registry.get("conn-b").player_id == "player-z"


def test_deauthenticate_one_zombie_conn_does_not_disturb_the_other() -> None:
    """C-I-4: deauth on one of two same-player conns leaves the other bound."""
    registry = ConnectionRegistry()
    registry.register("conn-a")
    registry.register("conn-b")
    registry.authenticate("conn-a", "room-1", "player-z")
    registry.authenticate("conn-b", "room-1", "player-z")

    registry.deauthenticate("conn-a")

    assert [c.conn_id for c in registry.lookup_by_room("room-1")] == ["conn-b"]
    assert registry.get("conn-a").room_id is None


# --- lookup_by_player basics. ---


def test_lookup_by_player_filters_by_room_and_player() -> None:
    """lookup_by_player returns only conns matching BOTH room_id and
    player_id; unknown keys yield an empty list."""
    registry = ConnectionRegistry()
    registry.register("c1")
    registry.register("c2")
    registry.register("c3")
    registry.authenticate("c1", "room-1", "player-1")
    registry.authenticate("c2", "room-2", "player-1")
    registry.authenticate("c3", "room-1", "player-2")

    assert [c.conn_id for c in registry.lookup_by_player("room-1", "player-1")] == ["c1"]
    assert [c.conn_id for c in registry.lookup_by_player("room-2", "player-1")] == ["c2"]
    assert registry.lookup_by_player("room-1", "player-9") == []
    assert registry.lookup_by_player("room-9", "player-1") == []


def test_lookup_by_room_returns_fresh_isolated_list() -> None:
    """Two lookups return distinct list objects; mutating one does not affect
    the registry or the other lookup result."""
    registry = ConnectionRegistry()
    registry.register("c1")
    registry.authenticate("c1", "room-x", "player-1")

    a = registry.lookup_by_room("room-x")
    b = registry.lookup_by_room("room-x")
    assert a is not b  # fresh list each call
    assert len(a) == 1

    a.append(registry.register("c2"))
    assert len(a) == 2
    assert len(b) == 1  # b unaffected by mutation of a
    assert len(registry.lookup_by_room("room-x")) == 1  # registry unaffected


# --- C-I-9: registry purity. ---


def test_module_purity_imports_stdlib_only() -> None:
    """C-I-9: session_registry imports no backend.* / room / session /
    wire-message module; the declared top-level imports are exactly the
    future import plus stdlib dataclasses and threading."""
    with open(_module.__file__, encoding="utf-8") as source_file:
        source = source_file.read()
    imports = [
        line
        for line in source.splitlines()
        if line.startswith(("import ", "from "))
    ]
    assert imports == [
        "from __future__ import annotations",
        "import dataclasses",
        "import threading",
    ]


# --- get / concurrency. ---


def test_get_returns_record_without_mutating() -> None:
    """get() is a pure accessor: unknown -> None, known -> the same object,
    and no record is created or modified by the lookup."""
    registry = ConnectionRegistry()
    assert registry.get("conn-get") is None

    conn = registry.register("conn-get")

    assert registry.get("conn-get") is conn
    assert registry.get("conn-get") is conn
    # Unknown lookups create no placeholder record (a later register still
    # creates fresh).
    assert registry.get("nope") is None
    fresh = registry.register("nope")
    assert fresh is not conn
    assert fresh.conn_id == "nope"


def test_concurrent_access_does_not_raise_and_stays_consistent() -> None:
    """Concurrent register/authenticate/deauthenticate/lookup/remove must not
    raise (e.g. a ``RuntimeError`` from mutating a dict during iteration) and
    must leave the registry in a consistent state."""
    registry = ConnectionRegistry()
    errors: list[Exception] = []
    barrier = threading.Barrier(8)

    def worker(start: int) -> None:
        try:
            barrier.wait()
            for i in range(start, start + 500):
                cid = f"c-{start}-{i}"
                registry.register(cid)
                registry.authenticate(cid, "room-x", f"player-{i}")
                registry.lookup_by_room("room-x")
                registry.lookup_by_player("room-x", f"player-{i}")
                registry.deauthenticate(cid)
                registry.remove(cid)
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


# --- Gate methods: unchanged behavior (carried over). ---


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


def test_close_gate_on_never_opened_room_is_safe() -> None:
    """Closing a gate that was never opened leaves has_gate False and does not
    raise or create a spurious entry."""
    registry = ConnectionRegistry()
    registry.close_gate("ghost")
    assert registry.has_gate("ghost") is False
