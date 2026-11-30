"""Turn request buffer for a single room.

This module is standalone: it owns an in-memory, FIFO, ephemeral buffer of
turn_request records for one room. It defines no game logic, imports no
engine package and no other backend module. The per-room registry of buffers
is owned by a later unit; this is the single-room buffer.
"""

from __future__ import annotations


class TurnBuffer:
    """A per-room FIFO buffer of turn_request records.

    State field: ``_entries`` (a list of ``dict``), starting empty.
    """

    def __init__(self) -> None:
        self._entries: list[dict] = []

    def append(self, turn_request: dict) -> None:
        """Append one turn_request dict, preserving FIFO order."""
        self._entries.append(turn_request)

    def flush(self) -> list[dict]:
        """Return a COPY of all entries in FIFO order, THEN clear the buffer.

        Empty buffer returns [] (never raises).
        """
        entries = list(self._entries)
        self._entries = []
        return entries

    def peek(self) -> list[dict]:
        """Return a COPY of the current entries WITHOUT clearing (read-only view)."""
        return list(self._entries)

    def __len__(self) -> int:
        """Number of entries currently buffered."""
        return len(self._entries)

    def is_empty(self) -> bool:
        """True when nothing is buffered."""
        return len(self._entries) == 0

    def clear(self) -> None:
        """Empty the buffer. No-op if already empty (never raises)."""
        self._entries = []
