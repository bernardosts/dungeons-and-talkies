"""Role-gated command dispatch for the richer CLI (SU-4a, GAP-2 unit 6).

Parses REPL lines (docs/mvp/frontend-cli.md section B), enforces DM/PLAYER role gating
client-side (section G -- the server is the enforcement point; this gate is UX hygiene), and
routes each verb to the CliSession / ReconnectController / ApprovalGate / TokenStore APIs.
SU-5's __main__.py shrinks to: build controller + store, run the REPL loop, delegate each line
to this dispatcher. SU-4b extends the if/elif dispatch chain with the raw-frame verbs
(steer/cancel/dmtool/approval/close/leave) without restructuring.

Stdlib only (json, sys) plus the sibling frontend.cli modules. ZERO backend/ or engine/
imports -- this is the CLI-side command dispatcher and stays a plain pipe.

Error policy (PINNED):
- StreamEndedError PROPAGATES out of handle() -- the SU-5 REPL loop catches it and runs the
  auto-reconnect (section C). The obsolete Slice-1 _STREAM_END_WARNING is NOT printed here
  (section A: it is REPLACED by the reconnect flow's messaging).
- Transient errors (SessionError, TransportError, ApprovalError, json.JSONDecodeError,
  ValueError) are caught, printed as "*** <Verb> error: <ExcType>: <exc> ***", and the loop
  continues (return True).
- The token is NEVER printed (section D): /status shows only has_token yes/no.

ASCII only. Modern type syntax. No emoji/arrows/box-drawing anywhere.
"""

from __future__ import annotations

import json
import sys

from frontend.cli.approval import ApprovalError, ApprovalGate
from frontend.cli.client import TransportError
from frontend.cli.identity import TokenStore
from frontend.cli.reconnect import ReconnectController
from frontend.cli.session import CliSession, SessionError, TurnResult

__all__ = ["CommandDispatcher"]

# Local refusal messages (client-side gating; the server remains the enforcement point).
_NO_ROLE_MSG = "*** no role yet: /room (DM) or /join (player) first ***"

# Transient errors: caught by the dispatch wrapper, printed, the REPL loop continues.
# StreamEndedError is deliberately NOT in this tuple -- it PROPAGATES to the SU-5 REPL loop.
# (ApprovalGate wraps stream-end in ApprovalError, so stream-end during the approval tail
# arrives as ApprovalError and IS caught here -- approval.py _decide.)
_TRANSIENT_ERRORS = (
    SessionError,
    TransportError,
    ApprovalError,
    json.JSONDecodeError,
    ValueError,
)


class CommandDispatcher:
    """Role-gated REPL command dispatcher.

    Public API (PINNED for SU-4b/SU-5):

    - ``CommandDispatcher(*, session, controller, token_store, frame_timeout=10.0)``
    - ``handle(line: str) -> bool``: handle one REPL line. True = continue the loop,
      False = /quit//exit clean shutdown. StreamEndedError PROPAGATES (does NOT catch it).
    """

    # Verb sets (PINNED -- section B "role-less" rule + section G). SU-4b adds branches for
    # the DM_ONLY raw-frame verbs; the sets are final now.
    ROLELESS_OK = frozenset(
        {"room", "join", "quit", "exit", "status", "help", "reconnect"}
    )
    DM_ONLY = frozenset(
        {"session", "go", "steer", "cancel", "dmtool", "approval", "close"}
    )
    # Needs a role (DM or player) but is not DM-only.
    ROLE_REQUIRED = frozenset({"say", "leave"})

    def __init__(
        self,
        *,
        session: CliSession,
        controller: ReconnectController,
        token_store: TokenStore,
        frame_timeout: float = 10.0,
    ) -> None:
        self._session = session
        self._controller = controller
        self._token_store = token_store
        self._frame_timeout = frame_timeout

    # ------------------------------------------------------------------ public API

    def handle(self, line: str) -> bool:
        """Handle one REPL line. True = continue the loop, False = clean shutdown.

        StreamEndedError PROPAGATES (the SU-5 REPL loop catches it and auto-reconnects).
        Transient errors are caught, printed, and return True (loop continues).
        """
        text = line.strip()
        if not text:
            return True

        # Verb parsing (PROPER: first whitespace-delimited token, never startswith("/room")
        # which would wrongly match "/roommate").
        if text.startswith("/"):
            body = text[1:]
            parts = body.split(None, 1)  # [verb] or [verb, rest]
            verb: str | None = parts[0] if parts else ""
            rest = parts[1] if len(parts) > 1 else ""
        else:
            verb = None  # plain text
            rest = text

        # Role gating, applied BEFORE dispatch (section B + G).
        if verb is None:
            # Plain-text shorthand (PINNED reading, section B): role-dependent.
            role = self._role()
            if role is None:
                print(_NO_ROLE_MSG)
                return True
            verb = "go" if role else "say"
        elif verb in self.ROLELESS_OK:
            pass  # always allowed, any state (section B role-less rule).
        elif verb in self.DM_ONLY:
            role = self._role()
            if role is False:
                print(f"*** DM-only command: /{verb} ***")
                return True
            if role is None:
                print(_NO_ROLE_MSG)
                return True
        elif verb in self.ROLE_REQUIRED:
            if self._role() is None:
                print(_NO_ROLE_MSG)
                return True
        else:
            print(f"*** Unknown command: /{verb} ***")
            return True

        # Dispatch: if/elif chain on the verb (SU-4b extends this exact shape). The whole
        # dispatch body is wrapped so transient errors print and the loop continues;
        # StreamEndedError is NOT in _TRANSIENT_ERRORS and propagates.
        try:
            if verb == "room":
                return self._room(rest)
            if verb == "join":
                return self._join(rest)
            if verb == "session":
                return self._start_session(rest)
            if verb == "go":
                return self._go(rest)
            if verb == "say":
                return self._say(rest)
            if verb == "reconnect":
                return self._reconnect(rest)
            if verb == "status":
                return self._status(rest)
            if verb == "help":
                return self._help(rest)
            if verb in ("quit", "exit"):
                return self._quit(rest)
            if verb == "steer":
                return self._steer(rest)
            if verb == "cancel":
                return self._cancel(rest)
            if verb == "close":
                return self._close(rest)
            if verb == "leave":
                return self._leave(rest)
            if verb == "dmtool":
                return self._dmtool(rest)
            if verb == "approval":
                return self._approval(rest)
            # Unknown verb: fall through to the unknown-command message rather than
            # silently dropping.
            print(f"*** Unknown command: /{verb} ***")
            return True
        except _TRANSIENT_ERRORS as exc:
            print(f"*** {verb.capitalize()} error: {type(exc).__name__}: {exc} ***")
            return True

    # ------------------------------------------------------------------ role source

    def _role(self) -> bool | None:
        """PINNED role source (section B + G): controller.is_dm when not None (refreshed
        from auth_ok on every reconnect; it WINS -- a stale is_dm never survives a reconnect
        cycle), else token_store.is_dm (set by /room True, /join False). None = role-less."""
        if self._controller.is_dm is not None:
            return self._controller.is_dm
        return self._token_store.is_dm

    # ------------------------------------------------------------------ verb handlers

    def _room(self, rest: str) -> bool:
        """/room <name>: create room; persist the DM identity; role becomes DM via the store."""
        self._session.create_room(rest)
        self._token_store.set(
            token=self._session.owner_token,
            room_id=self._session.room_id,
            is_dm=True,
            player_id=self._session.player_id,
            invite_code=self._session.invite_code,
        )
        print(
            f"Room created. room_id={self._session.room_id} "
            f"invite_code={self._session.invite_code}"
        )
        return True

    def _join(self, rest: str) -> bool:
        """/join <invite_code> [name]: join; persist the player identity; role becomes PLAYER.
        An empty invite code is a local usage error (no frame sent)."""
        parts = rest.split(None, 1)
        invite_code = parts[0] if parts else ""
        name = parts[1] if len(parts) > 1 else ""
        if not invite_code:
            print("*** Usage: /join <invite_code> [name] ***")
            return True
        self._session.join_room(invite_code, name)
        self._token_store.set(
            token=self._session.player_token,
            room_id=self._session.room_id,
            is_dm=False,
            player_id=self._session.player_id,
            invite_code=self._session.invite_code,
        )
        print(f"Joined room. room_id={self._session.room_id}")
        return True

    def _start_session(self, rest: str) -> bool:
        """/session [title]: session_start (Slice-1 behavior); title optional.
        (Named _start_session, NOT _session: the _session name is the PINNED CliSession
        attribute self._session.)"""
        self._session.start_session(rest or None)
        print(f"Session started. session_id={self._session.session_id}")
        return True

    def _go(self, rest: str) -> bool:
        """/go [text]: optional chat + run_turn + narration printing + parked-approval prompt
        (mirrors Slice-1 _handle_go)."""
        if rest:
            self._session.chat(rest)
        result = self._session.run_turn()
        for narration in result.narrations:
            print(narration)
        if result.parked:
            self._approve_parked(result)
        return True

    def _say(self, rest: str) -> bool:
        """/say <text>: chat frame + LOCAL echo only (chat has no ack -- limitation 1: the
        line surfaces on resume replay). An empty text is a local usage error (no frame)."""
        if not rest:
            print("*** Usage: /say <text> ***")
            return True
        self._session.chat(rest)
        print(rest)
        return True

    def _reconnect(self, rest: str) -> bool:
        """/reconnect: manual reconnect (always available). The replay is NOT consumed here
        -- the SU-5 REPL frame loop consumes it (documented SU-3 deviation)."""
        ok = self._controller.reconnect()
        if ok:
            print("Reconnected.")
        else:
            print(
                "Reconnect failed -- identity dropped. "
                "Start a new room (/room) or /join."
            )
        return True

    def _status(self, rest: str) -> bool:
        """/status: local state dump. The token VALUE is NEVER printed (section D) -- only
        has_token yes/no."""
        role = self._role()
        role_str = "DM" if role is True else ("PLAYER" if role is False else "none")
        room_id = self._session.room_id or self._token_store.room_id
        token_held = "yes" if self._token_store.has_token else "no"
        print("*** Status ***")
        print(f"role: {role_str}")
        print(f"room_id: {room_id}")
        print(f"phase: {self._session.room_phase}")
        print(f"last_seq: {self._controller.last_seq}")
        print(f"token: {token_held}")
        return True

    def _help(self, rest: str) -> bool:
        """/help: role-aware verb list (DM sees the full set; player sees player/common;
        role-less sees the role-less set) + the plain-text shorthand note."""
        role = self._role()
        print("Commands:")
        if role is True:
            print(
                "/room /join /session /go /say /steer /cancel /dmtool /approval "
                "/close /leave /reconnect /status /help /quit /exit"
            )
        elif role is False:
            print("/say /leave /reconnect /status /help /quit /exit")
        else:
            print("/room /join /reconnect /status /help /quit /exit")
        print("Plain text is a shorthand for /go (DM) or /say (player).")
        return True

    def _quit(self, rest: str) -> bool:
        """/quit, /exit: clean shutdown. (Closing the controller/client is the SU-5 REPL's
        job; the dispatcher only signals shutdown.)"""
        print("Goodbye.")
        return False

    # -------------------------------------------------- raw-frame verb helpers (SU-4b-i)

    def _raw_room_id(self) -> str | None:
        """Return the room_id for raw-frame verbs: session.room_id wins, else store.room_id."""
        return self._session.room_id or self._token_store.room_id

    def _steer(self, rest: str) -> bool:
        """/steer <text>: send steer frame (DM-only); print confirmation; no frame consumption."""
        text = rest.strip()
        if not text:
            print("*** Usage: /steer <text> ***")
            return True
        rid = self._raw_room_id()
        if not rid:
            print("*** no room bound: /room or /join first ***")
            return True
        self._controller.client.send({"room_id": rid, "text": text, "type": "steer"})
        print("steer sent")
        if self._session.room_phase == "OPEN":
            print(
                "*** note: a steer while a gate is held declines all pending approvals ***"
            )
        return True

    def _cancel(self, rest: str) -> bool:
        """/cancel: send cancel frame (DM-only); print confirmation; no frame consumption."""
        rid = self._raw_room_id()
        if not rid:
            print("*** no room bound: /room or /join first ***")
            return True
        self._controller.client.send({"room_id": rid, "type": "cancel"})
        print("cancel sent")
        return True

    def _close(self, rest: str) -> bool:
        """/close: send room.close frame (DM-only); print confirmation; no frame consumption."""
        rid = self._raw_room_id()
        if not rid:
            print("*** no room bound: /room or /join first ***")
            return True
        self._controller.client.send({"room_id": rid, "type": "room.close"})
        print("close sent")
        return True

    def _leave(self, rest: str) -> bool:
        """/leave: send room.leave frame (ROLE_REQUIRED); print confirmation; no frame consumption."""
        rid = self._raw_room_id()
        if not rid:
            print("*** no room bound: /room or /join first ***")
            return True
        self._controller.client.send({"room_id": rid, "type": "room.leave"})
        print("left room")
        return True

    # ------------------------------------------------------- frame-consuming verbs (SU-4b-ii)

    def _dmtool(self, rest: str) -> bool:
        """/dmtool <tool> <json-object>: send the dm_tool_call frame (DM-only) and AWAIT the
        sender-only dm_tool_result event -- the ONE frame-consuming verb (spec section E).

        SU-5 note: this bounded sub-wait does NOT render or anchor other frames -- the SU-5
        REPL loop owns the main frame loop. StreamEndedError from next_frame PROPAGATES out
        of handle() (SU-5 reconnects); TimeoutError is caught locally (it is NOT transient).
        A bad args JSON raises json.JSONDecodeError BEFORE any send (transient wrapper prints;
        no frame goes out).
        """
        rid = self._raw_room_id()
        if not rid:
            print("*** no room bound: /room or /join first ***")
            return True
        parts = rest.split(None, 1)
        if len(parts) < 2:
            print("*** Usage: /dmtool <tool> <json-object> ***")
            return True
        tool, json_str = parts
        args = json.loads(json_str)  # JSONDecodeError PROPAGATES (parse before any send).
        if not isinstance(args, dict):
            # ValueError, NOT TypeError: ValueError is in _TRANSIENT_ERRORS (wrapper prints,
            # no frame sent); TypeError would escape the wrapper and break the error policy.
            raise ValueError(  # noqa: TRY004 -- ruff prefers TypeError; see error policy above.
                f"/dmtool args must be a JSON object, got {type(args).__name__}"
            )
        self._controller.client.send(
            {"room_id": rid, "tool": tool, "args": args, "type": "dm_tool_call"}
        )
        try:
            while True:
                frame = self._controller.client.next_frame(timeout=self._frame_timeout)
                ftype = frame.get("type")
                if ftype == "event" and frame.get("kind") == "dm_tool_result":
                    print(frame.get("payload", {}).get("result", ""))  # verbatim result.
                    return True
                if ftype == "error":
                    print(f"*** dm_tool_call error: {frame.get('message', '')} ***")
                    return True
                # Any other frame: SKIP and keep waiting (do NOT render, do NOT note_seq --
                # the SU-5 REPL loop owns the main frame loop; this is a bounded sub-wait).
        except TimeoutError:
            print("*** dm_tool_call timed out: no dm_tool_result within frame timeout ***")
            return True

    def _approval(self, rest: str) -> bool:
        """/approval <approve|reject> <approval-id>: decide a held gate via ApprovalGate
        (REUSE UNCHANGED; the gate sends the approval frame + consumes the resumed tail
        itself -- this handler sends NO frame directly). ApprovalError PROPAGATES to the
        transient wrapper.

        DEVIATION (forced; spec section B writes "/approval <approve|reject> [approval-id]"):
        in v1 the id is EFFECTIVELY REQUIRED. ApprovalGate.approve/reject(approval_id) takes
        it as a positional arg, and the dispatcher NEVER consumes frames (SU-4a contract) so
        it CANNOT track the current pending gate from a resume/replay. A missing id is a
        usage error; the user obtains the id from the printed pending_approval (the /go
        prompt prints approval_id=...). SU-5 MAY later add inference (the REPL tracks the
        current gate) if the stakeholder wants the id optional -- that is SU-5 wiring.

        SU-5 note: ApprovalGate reads session._client, while the raw-verb handlers send via
        controller.client -- SU-5 wiring must keep both pointing at the SAME live WireClient
        (resync on every reconnect).
        """
        parts = rest.split(None, 1)
        if len(parts) < 2:
            print("*** Usage: /approval <approve|reject> <approval-id> ***")
            return True
        decision, approval_id = parts
        if decision not in ("approve", "reject"):  # "edit" is OUT of this slice (section F).
            print("*** Usage: /approval <approve|reject> <approval-id> ***")
            return True
        gate = ApprovalGate(self._session, frame_timeout=self._frame_timeout)
        if decision == "approve":
            outcome = gate.approve(approval_id)
        else:
            outcome = gate.reject(approval_id)
        print(
            f"Approval outcome: state={outcome.state} decision={outcome.decision} "
            f"reaped={outcome.reaped} narrations={outcome.narrations}"
        )
        return True

    # ------------------------------------------------------------------ approval tail

    def _approve_parked(self, result: TurnResult) -> None:
        """Resolve a parked run_turn via ApprovalGate (mirrors Slice-1 _approve_parked_turn /
        _decide): print the prompt, read one y/n line from stdin, decide (conservative
        default: reject on anything else, including EOF), print the outcome."""
        print(
            f"*** Pending approval: tool={result.tool} summary={result.summary} "
            f"approval_id={result.approval_id} ***"
        )
        print("Approve? [y/n] ")
        try:
            answer = sys.stdin.readline()
        except (EOFError, OSError):
            answer = ""
        answer = answer.strip().lower()
        decision = "approve" if answer in ("y", "yes") else "reject"
        gate = ApprovalGate(self._session, frame_timeout=self._frame_timeout)
        if decision == "approve":
            outcome = gate.approve(result.approval_id)
        else:
            outcome = gate.reject(result.approval_id)
        print(
            f"Approval outcome: state={outcome.state} decision={outcome.decision} "
            f"reaped={outcome.reaped} narrations={outcome.narrations}"
        )
