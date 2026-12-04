"""Connection registry (U3-3 - pure wire layer).

Provides the public symbols for the U3-3 connection registry: :class:`Role`,
:class:`Connection`, and :class:`ConnectionRegistry`.

The registry maps live connections (``conn_id``) to rooms (``room_id``) and
identities (``identity``), tracks each connection's role (:class:`Role`), and
holds per-room gate state (open/closed) that the harness later backs with
graph interrupt state.

This module is pure: it performs no I/O and depends only on the standard
library. It knows nothing about the engine, the room/session machine, or any
game logic, and it does not depend on the U3-1 wire messages or the U3-2
event sequencing.
"""
from __future__ import annotations

import dataclasses
import threading
from enum import Enum


class Role(Enum):
    """Connection role.

    ``DM`` for a direct-message owner and ``PLAYER`` for an interactive
    participant. Values are stable strings used to store roles on connections.
    """

    DM = "dm"
    PLAYER = "player"


@dataclasses.dataclass
class Connection:
    """A single live connection record.

    ``room_id`` and ``identity`` are optional until the connection is bound to
    a room and given an identity; ``role`` and ``connected`` are set at
    registration. ``connected`` defaults to ``True`` and can be mutated by the
    caller (the registry itself does not own it).
    """

    conn_id: str
    room_id: str | None
    identity: str | None
    role: Role
    connected: bool = True


class ConnectionRegistry:
    """Registry of live connections, with per-room gate state.

    Connections are keyed by ``conn_id``; re-registering an unknown ``conn_id``
    creates a new connection, while re-registering a known ``conn_id`` returns
    the same object and updates its ``identity``/``role``. Gate flags are
    per-room and default to closed.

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

    def register(
        self, conn_id: str, identity: str | None, role: Role
    ) -> Connection:
        """Register a connection, idempotently by ``conn_id``.

        If ``conn_id`` is unknown, a new :class:`Connection` is created with
        the given ``identity``/``role`` and ``room_id=None``. Re-registering an
        existing ``conn_id`` returns the same object, updating its
        ``identity``/``role`` (and ``room_id`` stays as it was).
        """
        with self._lock:
            existing = self._connections.get(conn_id)
            if existing is not None:
                existing.identity = identity
                existing.role = role
                return existing
            conn = Connection(
                conn_id=conn_id, room_id=None, identity=identity, role=role
            )
            self._connections[conn_id] = conn
            return conn

    def get(self, conn_id: str) -> Connection | None:
        """Return the connection record for ``conn_id`` without mutating anything."""
        with self._lock:
            return self._connections.get(conn_id)

    def bind_connection(self, conn_id: str, room_id: str) -> None:
        """Attach an existing connection to ``room_id``.

        No-op when ``conn_id`` is unknown (no connection is created).
        """
        with self._lock:
            conn = self._connections.get(conn_id)
            if conn is not None:
                conn.room_id = room_id

    def unbind_connection(self, conn_id: str) -> bool:
        """Clear the room binding of ``conn_id`` without deleting the record.

        Returns True when a binding was cleared, False when the conn_id is
        unknown or already unbound (idempotent, no raise). The connection stays
        in the registry so later ``register``/inbound frames resolve to the same
        object; delivery to the room simply stops.
        """
        with self._lock:
            conn = self._connections.get(conn_id)
            if conn is None or conn.room_id is None:
                return False
            conn.room_id = None
            return True

    def lookup_by_room(self, room_id: str) -> list[Connection]:
        """Return all connections whose ``room_id`` matches ``room_id``.

        A fresh list is returned so the caller may mutate it freely.
        Connections with no ``room_id`` (not yet bound) never appear for a
        non-None ``room_id``.
        """
        with self._lock:
            return [
                conn
                for conn in self._connections.values()
                if conn.room_id == room_id
            ]

    def lookup_by_identity(self, identity: str | None) -> Connection | None:
        """Return the connection registered with the given ``identity``.

        Returns ``None`` when no connection is registered with that identity.
        """
        with self._lock:
            for conn in self._connections.values():
                if conn.identity == identity:
                    return conn
            return None

    def remove(self, conn_id: str) -> None:
        """Delete the connection with ``conn_id`` from the registry."""
        with self._lock:
            self._connections.pop(conn_id, None)

    def role(self, conn_id: str) -> Role | None:
        """Return the connection's :class:`Role`, or ``None`` if unknown."""
        with self._lock:
            conn = self._connections.get(conn_id)
            if conn is None:
                return None
            return conn.role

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
