"""Room session state for the harness.

This module is standalone: it defines the per-room room session state and
the phase-transition rules. It does not import the game server or any other
package.
"""

import enum
import hashlib
import hmac
import re
from dataclasses import dataclass, field

# The only RPG system supported in v1 (spec 3.3). Enforcement at write and
# fold time lives in the manager; this constant is the single source both
# enforcement points import.
RPG_SYSTEMS = frozenset({"dnd"})

# A player token is exactly 32 lowercase hex characters (spec 2.2, I-3).
_TOKEN_SHAPE_RE = re.compile(r"[0-9a-f]{32}")


def is_valid_token_shape(value: object) -> bool:
    """True iff value is a str of exactly 32 lowercase hex characters.

    Single source for verify_token, manager arg validation, and
    find_player_by_token. False for None, non-str, and malformed values.
    """
    return isinstance(value, str) and _TOKEN_SHAPE_RE.fullmatch(value) is not None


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


class Player:
    """A durable player record (spec 2.1).

    Fields: player_id, display_name, token_hash (sha256 hexdigest of the
    player token; the plaintext token is never stored), is_dm.
    character_id is a DERIVED view of the owning room's membership dict
    (room.membership.get(display_name)); it is never a stored field. The
    room assigns a back-reference (``player.room``) when it holds the Player.
    """

    def __init__(
        self,
        player_id: str,
        display_name: str,
        token_hash: str,
        is_dm: bool,
    ) -> None:
        self.player_id = player_id
        self.display_name = display_name
        self.token_hash = token_hash
        self.is_dm = is_dm
        self.room: RoomSession | None = None

    @property
    def character_id(self) -> str | None:
        """Derived character_id via the owning room's membership back-reference.

        Reads the membership dict LIVE (spec 2.1, 2.3, H6). Returns None when
        no room holds this player or the display_name is not a membership key.
        """
        if self.room is None:
            return None
        return self.room.membership.get(self.display_name)

    def verify_token(self, token: str | None) -> bool:
        """Constant-time check of a candidate token against this player's hash.

        sha256(token) hexdigest vs self.token_hash via hmac.compare_digest.
        False for None/empty/malformed tokens. Pure: no side effects,
        independent of room phase (spec 2.5, I-6, H4).
        """
        if not is_valid_token_shape(token):
            return False
        candidate = hashlib.sha256(token.encode("utf-8")).hexdigest()  # type: ignore[arg-type]
        return hmac.compare_digest(candidate, self.token_hash)


@dataclass
class LLMConfig:
    """The llm sub-record of EngineConfig (spec 3.1, 3.4)."""

    base_url: str
    model_id: str
    api_token: str
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class EngineConfig:
    """Per-room engine configuration (spec 3.1). Values are DATA in this
    unit only: no consumption, no provider validation, no routing.

    system_prompt/tool_schema keep the None-vs-absent distinction; fold
    round-trip determinism is enforced by the manager fold (spec 7.6, I-12).
    """

    llm: LLMConfig
    system_prompt: str | None = None
    tool_schema: list[str] | None = None


class RoomSession:
    """A single room session with a membership map.

    State fields: room_id, invite_code, phase=Phase.OPEN, world_id=None,
    session_id=None, membership={} (identity -> Optional[character_id]),
    title, world_background, rpg_system, owner_player_id, dm_player_id,
    players (position 0 = owner/DM), engine_config.

    The constructor is permissive (spec T-2 default): "required at birth"
    is enforced at create_room validation (spec 3.5) and fold (spec 5.4),
    not here, so existing direct constructions stay green.
    """

    def __init__(
        self,
        room_id: str,
        invite_code: str,
        *,
        title: str = "",
        world_background: str = "",
        rpg_system: str = "dnd",
        owner_player_id: str = "",
        dm_player_id: str = "",
        players: list[Player] | None = None,
        engine_config: EngineConfig | None = None,
    ) -> None:
        self.room_id = room_id
        self.invite_code = invite_code
        self.phase = Phase.OPEN
        self.world_id: str | None = None
        self.session_id: str | None = None
        self.membership: dict[str, str | None] = {}
        self.title = title
        self.world_background = world_background
        self.rpg_system = rpg_system
        self.owner_player_id = owner_player_id
        self.dm_player_id = dm_player_id
        self.players: list[Player] = list(players) if players is not None else []
        self.engine_config = engine_config
        for player in self.players:
            player.room = self

    def find_player_by_token(self, token: str | None) -> Player | None:
        """Constant-time full scan of players for a token match (spec 2.5, I-6).

        NO early exit: every player is checked even after a match, and the
        scan iterates over a snapshot so a mid-scan mutation of players is
        not observed. None/empty/malformed input returns None. Pure: no
        mutation, no phase effect.
        """
        if not is_valid_token_shape(token):
            return None
        found: Player | None = None
        for player in list(self.players):
            if player.verify_token(token):
                found = player
        return found

    def find_player(self, player_id: str) -> Player | None:
        """Return the player with this player_id, or None."""
        for player in self.players:
            if player.player_id == player_id:
                return player
        return None

    def dm_player(self) -> Player | None:
        """Return the DM player (players[0] in v1; dm_player_id ==
        owner_player_id invariant per I-2), or None if no players."""
        return self.players[0] if self.players else None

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
