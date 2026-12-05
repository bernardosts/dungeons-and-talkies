"""Room session state for the harness.

This module is standalone: it defines the per-room room session state and
the phase-transition rules. It does not import the game server or any other
package.
"""

import enum


class Phase(enum.Enum):
    """Lifecycle phase of a room session."""

    OPEN = "OPEN"
    ACTIVE = "ACTIVE"
    CLOSED = "CLOSED"


class PhaseError(Exception):
    """Raised on an illegal phase transition."""

# Internal transition table: only these (from, to) pairs are legal.
_VALID_TRANSITIONS = frozenset(
    {(Phase.OPEN, Phase.ACTIVE), (Phase.ACTIVE, Phase.CLOSED)}
)


class RoomSession:
    """A single room session with a membership map.

    State fields: room_id, invite_code, phase=Phase.OPEN, world_id=None,
    session_id=None, membership={} (identity -> Optional[character_id]).
    """

    def __init__(self, room_id: str, invite_code: str) -> None:
        self.room_id = room_id
        self.invite_code = invite_code
        self.phase = Phase.OPEN
        self.world_id: str | None = None
        self.session_id: str | None = None
        self.membership: dict[str, str | None] = {}

    def bind_world(self, world_id: str) -> None:
        """Bind the world_id for this room while phase is OPEN (before any session exists).

        Binding happens once at room creation; the phase is not changed by this.
        Raises PhaseError if the phase is not OPEN or the world_id is already bound.
        """
        if self.phase != Phase.OPEN:
            raise PhaseError(
                f"cannot bind world_id for room {self.room_id}: phase {self.phase}"
            )
        if self.world_id is not None:
            raise PhaseError(
                f"cannot bind world_id for room {self.room_id}: already bound"
            )
        self.world_id = world_id

    def start_session(self, session_id: str) -> None:
        """OPEN -> ACTIVE; set session_id only (the world is already bound via bind_world).

        Raises PhaseError if the phase is not OPEN or no world is bound. world_id is left untouched.
        """
        if self.phase != Phase.OPEN:
            raise PhaseError(
                f"cannot start session from phase {self.phase}"
            )
        if self.world_id is None:
            raise PhaseError(
                f"cannot start session: no world bound in room {self.room_id}"
            )
        self.session_id = session_id
        self.phase = Phase.ACTIVE

    def close(self) -> None:
        """ACTIVE -> CLOSED. Raise PhaseError otherwise (no OPEN->CLOSED, no CLOSED->anything)."""
        if self.phase != Phase.ACTIVE:
            raise PhaseError(
                f"cannot close session from phase {self.phase}"
            )
        self.phase = Phase.CLOSED

    def transition(self, phase: Phase) -> None:
        """Guarded generic transition using the internal transition table.

        Valid transitions: OPEN->ACTIVE, ACTIVE->CLOSED. Everything else
        raises PhaseError (including ACTIVE->OPEN, CLOSED->ACTIVE,
        OPEN->CLOSED, CLOSED->CLOSED, same->same).
        """
        if (self.phase, phase) not in _VALID_TRANSITIONS:
            raise PhaseError(
                f"illegal transition {self.phase} -> {phase}"
            )
        self.phase = phase

    def is_active(self) -> bool:
        return self.phase == Phase.ACTIVE

    def is_open(self) -> bool:
        return self.phase == Phase.OPEN

    def is_closed(self) -> bool:
        return self.phase == Phase.CLOSED

    def set_membership(self, identity: str, character_id: str | None) -> None:
        """Register identity -> character_id (or None to mark pending)."""
        self.membership[identity] = character_id

    def get_character(self, identity: str) -> str | None:
        return self.membership.get(identity)

    def is_pending(self, identity: str) -> bool:
        """True only if identity is registered and its character_id is None (pending).
        False otherwise, including when the identity was never registered."""
        return identity in self.membership and self.membership[identity] is None

    def members(self) -> dict[str, str | None]:
        """Return a COPY of the membership map so external mutation cannot leak in."""
        return dict(self.membership)
