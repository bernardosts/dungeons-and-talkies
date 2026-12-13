"""ReconnectController: fresh-conn + auth + resume reconnect for the richer CLI (SU-3).

Implements docs/mvp/frontend-cli.md section C (RECONNECT / RESUME / AUTH FLOW) on top of the
dumb-pipe WireClient (frontend/cli/client.py) and the TokenStore (frontend/cli/identity.py).

Stdlib ONLY (os, time, typing). This module must NEVER import backend/ or engine/. The token is
NEVER printed or logged anywhere (spec section D); only room_id is loggable.

DEVIATION (documented, correctness-motivated; mirrors the SU-2 precedent): spec C step 5 says
reconnect() "consumes the replay". This module does NOT consume the replay inside reconnect().
REASON: the resume response has NO terminal marker (frontend-api.md 3.3 -- "every durable event
... followed by the conditional run-state snapshot"; an idle room's snapshot is empty). The only
way reconnect() could know the replay ended is a queue-drain timeout, which would CUT OFF replay
early if the server is slow = EVENT LOSS (the exact failure spec C.1 warns against: "reconnect
without an anchor loses events"). Instead: reconnect() sends resume and returns; the REPL frame
loop (SU-5) reads replay + live frames uniformly from controller.client and advances the anchor
via note_seq. Functionally the replay IS consumed, rendered, and the anchor IS advanced -- the
spec's intent is preserved; only the physical consumer moves from reconnect() to the REPL loop.
There is deliberately NO drain-timeout replay loop here.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable

from frontend.cli.client import (
    StreamEndedError,
    TransportError,
    WireClient,
    WireClientError,
)
from frontend.cli.identity import TokenStore

__all__ = ["ReconnectController"]


class _AuthFailed(Exception):
    """Private: an error frame arrived while awaiting auth_ok. Identity is unrecoverable
    (frontend-api.md 3.13: "authentication failed" / "unknown room: ..." / "connection already
    authenticated"); reconnect() drops the token and does NOT retry."""


class ReconnectController:
    """Owns the reconnect lifecycle: fresh conn_id per attempt, auth re-proof, resume send,
    and the last-seen seq anchor (spec C.1).

    Public attributes read by the REPL / commands.py:

    - client: the CURRENT (newest) WireClient after a successful reconnect; None before the
      first reconnect and after a failure drop.
    - last_seq: the seq anchor (C.1); starts at 0, max-wins, updated only by note_seq().
    - is_dm: refreshed from auth_ok on each successful reconnect; None until the first
      successful auth (a DM is never demoted -- auth re-proves the same identity).
    """

    def __init__(
        self,
        *,
        base_url: str,
        token_store: TokenStore,
        client_factory: Callable[[str, str], WireClient] | None = None,
        frame_timeout: float = 10.0,
        sleep: Callable[[float], None] = time.sleep,
        max_attempts: int = 3,
        backoffs: tuple[float, ...] = (1.0, 2.0, 4.0),
    ) -> None:
        self.base_url = base_url
        self.token_store = token_store
        self._factory: Callable[[str, str], WireClient] = (
            client_factory if client_factory is not None else (lambda url, cid: WireClient(url, cid))
        )
        self.frame_timeout = frame_timeout
        self._sleep = sleep
        self.max_attempts = max_attempts
        self._backoffs = backoffs
        self.client: WireClient | None = None
        self.last_seq: int = 0
        self.is_dm: bool | None = None
        self._conn_counter: int = 0

    # ------------------------------------------------------------------ public API

    def mint_conn_id(self) -> str:
        """Mint a FRESH conn_id: monotonic counter + env prefix (default "cli"):
        cli-1, cli-2, cli-3, ... A dropped conn_id is NEVER reused (a reused id risks the 409
        rule, and the dropped record is gone anyway). The SU-5 __main__.py calls this for the
        INITIAL client too, so the first reconnect yields cli-2 (spec example)."""
        self._conn_counter += 1
        prefix = os.environ.get("DTC_CONN_PREFIX", "cli")
        return f"{prefix}-{self._conn_counter}"

    def note_seq(self, frame: dict) -> None:
        """C.1 anchor update: only durable event frames carry a seq; last-wins (max-wins).
        Live-only frames (room_status, harness_state, narration, error) have NO seq and MUST
        NOT move the anchor; non-event frames are ignored."""
        if frame.get("type") != "event":
            return
        seq = frame.get("seq")
        if isinstance(seq, int) and seq > self.last_seq:
            self.last_seq = seq

    def reconnect(self) -> bool:
        """True = reconnected; False = failed (token dropped, back to role-less state).

        Role-less guard: with no room_id/token in the store there is nothing to reconnect.
        Auth error frame -> identity unrecoverable -> clear the token, NO retry.
        Transient failures -> bounded retries; on exhaustion clear the token (spec decision 6:
        a dead room cannot be resurrected -- no v1 recovery; the user can /room or /join).
        """
        room_id = self.token_store.room_id
        token = self.token_store.token
        if room_id is None or token is None:
            return False  # role-less state: nothing to reconnect

        for attempt in range(self.max_attempts):
            try:
                return self._attempt(room_id, token)
            except _AuthFailed:
                # Identity unrecoverable: NO retry, drop the token, return to role-less.
                self.token_store.clear()
                return False
            except (StreamEndedError, TransportError, WireClientError, TimeoutError):
                # Transient: backoff, then retry. PINNED backoff reading (the spec is ambiguous
                # here: "3 attempts, 1s/2s/4s backoff" -- with 3 attempts there are only 2 retry
                # gaps, so the 3 ratified values cannot all be gaps). Pinned: sleep
                # backoffs[attempt] AFTER each failed attempt INCLUDING the last -- attempt 0
                # fails -> sleep 1.0s; attempt 1 fails -> sleep 2.0s; attempt 2 fails -> sleep
                # 4.0s; THEN exhausted (drop token). This uses all three ratified values; the
                # final 4.0s is a grace period before declaring identity lost. Alternative
                # (1-line change, if the stakeholder prefers it): skip the sleep after the last
                # failed attempt (only 2 gaps). Requires len(backoffs) >= max_attempts.
                self._sleep(self._backoffs[attempt])
                continue

        # All attempts exhausted (transient failures only): drop the token, return to role-less.
        self.token_store.clear()
        return False

    # ------------------------------------------------------------------ internals

    def _attempt(self, room_id: str, token: str) -> bool:
        """One fresh-connection cycle (spec C steps 2-5). Raises on transient failure so
        reconnect() can backoff and retry; raises _AuthFailed on an auth error frame."""
        # "Never a parallel stream" (frontend-api.md 2.2/2.3, 409 rule): close the OLD client
        # BEFORE starting a new one. close() is idempotent and never raises.
        if self.client is not None:
            self.client.close()
            self.client = None

        conn_id = self.mint_conn_id()  # FRESH conn_id every attempt (spec 2.3 step 1)
        client = self._factory(self.base_url, conn_id)
        client.start()  # SUBSCRIBE-BEFORE-SEND (client.py contract)
        self.client = client

        # Step 4: auth. Send auth, then await auth_ok.
        client.send({"type": "auth", "room_id": room_id, "token": token})
        auth_ok = self._await_auth_ok(client)
        # Capture the role on every successful reconnect (a DM is never demoted, spec :63-64).
        self.is_dm = auth_ok.get("is_dm")

        # Step 5 (send): resume from the anchor. NOTE (DEVIATION, see module docstring): the
        # replay is NOT consumed here -- the REPL frame loop (SU-5) reads replay + live frames
        # from controller.client and advances the anchor via note_seq. There is no terminal
        # marker on the resume response, so an in-loop drain-timeout would risk EVENT LOSS.
        client.send({"type": "resume", "room_id": room_id, "seq": self.last_seq})

        # Step 5 (consume) + step 6: DELEGATED TO THE REPL (see module docstring).
        return True

    def _await_auth_ok(self, client: WireClient) -> dict:
        """Read frames until auth_ok arrives. Any error frame is an auth failure (_AuthFailed).
        Other frames are defensively anchored via note_seq() and skipped. TimeoutError /
        StreamEndedError propagate (transient -- retried by reconnect())."""
        while True:
            frame = client.next_frame(timeout=self.frame_timeout)
            frame_type = frame.get("type")
            if frame_type == "auth_ok":
                return frame
            if frame_type == "error":
                raise _AuthFailed(str(frame.get("message", "")))
            # Defensive: an event frame before auth_ok should not happen; anchor it anyway.
            self.note_seq(frame)