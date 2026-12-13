"""Connection registry (token identity, pure wire layer).

Provides the public symbols for the connection registry: :class:`Connection`
and :class:`ConnectionRegistry`.

Token-identity contract:

- ``conn_id`` is a client-chosen stream label with NO authority: it only
  names a live stream. Two streams may carry the same ``player_id`` (the
  zombie rule allows both).
- ``player_id`` is an opaque string to the registry; the registry never
  resolves it. Authority derivation happens in the consumer.
- ``room_id`` and ``player_id`` are ``None`` until ``authenticate()`` sets
  them together. ``player_id is None`` means UNAUTHENTICATED; there is no
  third state and no transition back except record deletion (teardown).
- All negative paths are return values, never exceptions:
  ``authenticate()`` returns False for unknown/already-authenticated conns;
  ``deauthenticate()`` is a silent no-op on unknown/removed conn_ids.

The registry also holds per-room gate state (open/closed) that the harness
later backs with graph interrupt state.

This module is pure: it performs no I/O and depends only on the standard
library. It knows nothing about the engine, the room/session machine, or any
game logic, and it does not depend on the wire messages or the event
sequencing modules.
"""
from __future__ import annotations

import dataclasses
import threading


@dataclasses.dataclass
class Connection:
    """A single live connection record.

    ``room_id`` and ``player_id`` are ``None`` until the connection is
    authenticated; ``authenticate()`` is the only writer that sets them,
    and it sets them together.
    """

    conn_id: str
    room_id: str | None
    player_id: str | None


class ConnectionRegistry:
    """Registry of live connections, with per-room gate state.

    Connections are keyed by ``conn_id``; re-registering an unknown
    ``conn_id`` creates a new UNAUTHENTICATED record, while re-registering a
    known ``conn_id`` returns the same object untouched (no field overwrite).
    Gate flags are per-room and default to closed.

    All methods are guarded by a re-entrant lock, so a registry may be shared
    across threads (e.g. a WS server's connection pool) without a
    ``RuntimeError`` from mutating a dict during iteration.

    This module performs no I/O and depends only on the standard library; it
    knows nothing about the engine, the room/session machine, or any game
    logic.
    """

    def __init__(self) -> None:
        # Re-entrant lock guards every read/mutation of _connections and
        # _gates. No guarded method calls another guarded method, so a plain
        # Lock would suffice; RLock is kept for safe future refactoring.
        self._lock = threading.RLock()
        # Mapping of conn_id -> Connection. Connections are stored in insertion
        # order so lookups preserve registration order.
        self._connections: dict[str, Connection] = {}
        # Mapping of room_id -> bool (gate state). Rooms are only created when
        # a gate is opened; closed flags are only written for rooms that exist.
        self._gates: dict[str, bool] = {}

    def register(self, conn_id: str) -> Connection:
        """Register a connection, idempotently by ``conn_id``.

        Unknown ``conn_id``: creates a new UNAUTHENTICATED record
        (``room_id=None``, ``player_id=None``) and stores it in insertion
        order. Known ``conn_id``: returns the existing record UNTOUCHED --
        no field is overwritten.
        """
        with self._lock:
            existing = self._connections.get(conn_id)
            if existing is not None:
                return existing
            conn = Connection(conn_id=conn_id, room_id=None, player_id=None)
            self._connections[conn_id] = conn
            return conn

    def authenticate(self, conn_id: str, room_id: str, player_id: str) -> bool:
        """Bind ``conn_id`` to ``(room_id, player_id)`` atomically.

        Under the lock, sets ``room_id`` AND ``player_id`` together and
        returns True. Returns False with NO mutation when the conn is
        unknown OR already authenticated (``player_id is not None``).
        Never raises.
        """
        with self._lock:
            conn = self._connections.get(conn_id)
            if conn is None or conn.player_id is not None:
                return False
            conn.room_id = room_id
            conn.player_id = player_id
            return True

    def deauthenticate(self, conn_id: str) -> None:
        """Unbind ``conn_id``, keeping the record.

        Under the lock, sets ``room_id=None`` AND ``player_id=None``
        together; the record is KEPT. SILENT NO-OP on unknown/already-removed
        conn_id -- no error, no exception (the SSE teardown race makes a late
        deauthenticate possible; nothing to do is not a failure). Returns
        None; idempotent on already-unauthenticated conns.
        """
        with self._lock:
            conn = self._connections.get(conn_id)
            if conn is not None:
                conn.room_id = None
                conn.player_id = None

    def get(self, conn_id: str) -> Connection | None:
        """Return the connection record for ``conn_id`` without mutating anything."""
        with self._lock:
            return self._connections.get(conn_id)

    def lookup_by_room(self, room_id: str) -> list[Connection]:
        """Return all connections whose ``room_id`` matches ``room_id``.

        A fresh list is returned so the caller may mutate it freely.
        Unauthenticated connections (``room_id`` None) never appear for a
        non-None ``room_id``.
        """
        with self._lock:
            return [
                conn
                for conn in self._connections.values()
                if conn.room_id == room_id
            ]

    def lookup_by_player(self, room_id: str, player_id: str) -> list[Connection]:
        """Return all connections matching both ``room_id`` and ``player_id``.

        A fresh list is returned. Declared for tests/diagnostics only; no
        production caller needs it.
        """
        with self._lock:
            return [
                conn
                for conn in self._connections.values()
                if conn.room_id == room_id and conn.player_id == player_id
            ]

    def remove(self, conn_id: str) -> None:
        """Delete the connection with ``conn_id`` from the registry."""
        with self._lock:
            self._connections.pop(conn_id, None)

    def open_gate(self, room_id: str) -> None:
        """Open the gate for ``room_id`` (per-room; other rooms unaffected)."""
        with self._lock:
            self._gates[room_id] = True

    def close_gate(self, room_id: str) -> None:
        """Close the gate for ``room_id`` (per-room).

        Only closes a gate that has already been opened; a room that never had
        its gate opened remains unopened.
        """
        with self._lock:
            if room_id in self._gates:
                self._gates[room_id] = False

    def has_gate(self, room_id: str) -> bool:
        """Return whether ``room_id`` currently has an open gate.

        Defaults to ``False`` for any room that has never had its gate opened.
        """
        with self._lock:
            return self._gates.get(room_id, False) is True
