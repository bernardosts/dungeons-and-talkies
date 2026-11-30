"""Per-room, single-holder lock for the Dungeons & Talkies harness backend.

Domain-neutral: the module knows nothing about rooms, characters, or game
logic. It only enforces a single-invocation guarantee per room id, and
provides a non-blocking core plus a bounded-blocking wrapper for the real
dispatcher.
"""

import threading
import time


class RoomLock:
    """Track one holder per room_id and enforce the single-invocation rule.

    All access to the internal state goes through ``_guard`` so the
    state stays consistent across threads.
    """

    def __init__(self) -> None:
        self._holders: dict[str, str] = {}
        self._guard = threading.Lock()

    def try_acquire(self, room_id: str, holder: str = "") -> bool:
        """If room_id is free, record holder (default = room_id) and return True.

        If already held, return False. Never blocks.
        """
        with self._guard:
            if room_id in self._holders:
                return False
            self._holders[room_id] = holder or room_id
            return True

    def acquire(
        self,
        room_id: str,
        holder: str = "",
        timeout: float | None = None,
    ) -> bool:
        """Blocking acquire: wait (bounded by timeout seconds; None = wait
        forever) until the room is free, then hold it. Return True on acquire,
        False on timeout. Thin wrapper over try_acquire with short sleeps.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if self.try_acquire(room_id, holder):
                return True
            if deadline is not None and time.monotonic() >= deadline:
                return False
            time.sleep(0.05)

    def release(self, room_id: str) -> None:
        """Free the room if held. Idempotent: no-op (no raise) if not held."""
        with self._guard:
            self._holders.pop(room_id, None)

    def is_acquired(self, room_id: str) -> bool:
        """True if room_id is currently held by a holder."""
        with self._guard:
            return room_id in self._holders

    def holder(self, room_id: str) -> str | None:
        """Return the holder label, or None if the room is free."""
        with self._guard:
            return self._holders.get(room_id)

    def rooms(self) -> set[str]:
        """Return the set of currently locked room_ids (a copy)."""
        with self._guard:
            return set(self._holders.keys())

    def release_all(self) -> None:
        """Free every room (teardown helper)."""
        with self._guard:
            self._holders.clear()
