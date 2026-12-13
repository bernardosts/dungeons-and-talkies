"""TokenStore: the in-memory single-identity store for the richer CLI (SU-1, GAP-2 unit 6).

Stdlib only -- this module needs NO imports at all (pure data). It must NEVER import backend/ or
engine/; it is the CLI-side identity store for the running richer-CLI process.

Behaviour notes (pinned by the SU-1 brief, docs/mvp/frontend-cli.md sections A and D):

- The token (owner_token on room_created, player_token on room_joined) is issued by the wire
  EXACTLY ONCE and is NEVER re-sent (spec section D; frontend-api.md "no v1 recovery"). It is
  stored once on receipt and read on every auth during reconnect.
- The token is NEVER printed: __repr__ (and therefore str()) redacts it. No full-token echo in
  repr, str, status output, logs, or error messages.
- v1 persistence is IN-MEMORY ONLY: the identity lives and dies with the CLI process. A dropped
  stream inside a running CLI reconnects from memory; RESTARTING the CLI loses the identity and
  requires a new room.create (DM) or a fresh join (player) -- consistent with "no v1 recovery".
  Disk persistence is DEFERRED (spec section D, Out-of-scope list).

ASCII only. Modern type syntax. No emoji/arrows/box-drawing anywhere.
"""

from __future__ import annotations

__all__ = ["TokenStore"]


class TokenStore:
    """Single-identity store for the running CLI process.

    Holds the ONE identity issued to this client -- received once from a room_created (DM) or
    room_joined (player) payload -- and read on every auth during reconnect. The empty state is:
    token/room_id/player_id/invite_code = None and is_dm = None.
    """

    def __init__(self) -> None:
        self._token: str | None = None
        self._room_id: str | None = None
        self._is_dm: bool | None = None
        self._player_id: str | None = None
        self._invite_code: str | None = None

    # ------------------------------------------------------------------ public API

    def set(
        self,
        token: str,
        room_id: str,
        is_dm: bool,
        player_id: str,
        invite_code: str,
    ) -> None:
        """Store the identity received from a room_created / room_joined payload.

        Overwrite-if-already-set is the safe fallback: the wire issues a token exactly once and
        never re-sends it, so in normal flow set() is called once per process; a second call
        simply replaces the stored identity (documented, tested, never an error).
        """
        self._token = token
        self._room_id = room_id
        self._is_dm = is_dm
        self._player_id = player_id
        self._invite_code = invite_code

    @property
    def token(self) -> str | None:
        """The issued token, or None when unset. Never print the full value (spec section D)."""
        return self._token

    @property
    def room_id(self) -> str | None:
        """The room this identity belongs to, or None when unset."""
        return self._room_id

    @property
    def is_dm(self) -> bool | None:
        """True for the DM role, False for a player, None when unset."""
        return self._is_dm

    @property
    def player_id(self) -> str | None:
        """The player id of this identity, or None when unset."""
        return self._player_id

    @property
    def invite_code(self) -> str | None:
        """The room invite code, or None when unset."""
        return self._invite_code

    @property
    def has_token(self) -> bool:
        """True iff a token is stored (token is not None)."""
        return self._token is not None

    def clear(self) -> None:
        """Reset ALL fields to the empty state (token/room_id/player_id/invite_code = None,
        is_dm = None). Used on reconnect-retry exhaustion and on /quit."""
        self._token = None
        self._room_id = None
        self._is_dm = None
        self._player_id = None
        self._invite_code = None

    def __repr__(self) -> str:
        """Redacting representation: the token value NEVER appears here (the token is the secret;
        room_id/is_dm/player_id are not). str() falls back to this method. Empty store renders
        as "TokenStore(<empty>)"; a set store renders as
        "TokenStore(room_id=..., is_dm=..., player_id=..., token=<redacted>)".
        """
        if self._token is None:
            return "TokenStore(<empty>)"
        return (
            f"TokenStore(room_id={self._room_id}, is_dm={self._is_dm}, "
            f"player_id={self._player_id}, token=<redacted>)"
        )