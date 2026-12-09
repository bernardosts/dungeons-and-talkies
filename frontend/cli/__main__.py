"""REPL (U4 of FRONTEND SLICE-1): the CLI interactive loop that wires U1 WireClient,
U2 CliSession, and U3 ApprovalGate into a playable command loop.

Stdlib only plus the sibling frontend.cli.client / frontend.cli.session /
frontend.cli.approval modules. NO backend/ or engine/ imports anywhere in this file.
This is a SCRIPT, not a library: one main() entry point, no classes exported.

ASCII only.
"""

from __future__ import annotations

import os
import sys

from frontend.cli.approval import ApprovalError, ApprovalGate
from frontend.cli.client import (
    StreamEndedError,
    TransportError,
    WireClient,
    WireClientError,
)
from frontend.cli.session import CliSession, SessionError, TurnResult

# LOUD warning printed when the SSE stream ends (R2: the DM role dies with the stream; a
# stream drop forces a new room). Printed verbatim per the U4 brief.
_STREAM_END_WARNING = "*** STREAM ENDED -- the DM role is dead. A stream drop forces a new room. ***"


def _handle_command(session: CliSession, line: str) -> bool:
    """Handle one REPL line. Returns True if the loop should continue, False on a
    /quit-style clean shutdown. Empty lines are ignored."""
    text = line.strip()
    if not text:
        return True

    if text.startswith(("/quit", "/exit")):
        print("Goodbye.")
        return False

    if text.startswith("/help"):
        print("Commands: /room <name>, /session [title], /go <text>, /quit, /exit, /help.")
        print("Plain text is a shorthand for /go <text>.")
        return True

    # /room <name> -- create a room, print room_id + invite_code.
    if text.startswith("/room"):
        body = text.split(" ", 1)[1].strip() if " " in text else ""
        try:
            room_id = session.create_room(body)
        except StreamEndedError:
            # R2: the SSE stream ended -- the DM role is dead. Break the loop.
            print(_STREAM_END_WARNING)
            return False
        except (SessionError, WireClientError) as exc:
            print(f"*** Room error: {exc} ***")
            return True
        print(f"Room created. room_id={room_id} invite_code={session.invite_code}")
        return True

    # /session [title] -- start a session; title optional, omitted means None.
    if text.startswith("/session"):
        body = text.split(" ", 1)[1].strip() if " " in text else ""
        try:
            session.start_session(body or None)
        except StreamEndedError:
            # R2: the SSE stream ended -- the DM role is dead. Break the loop.
            print(_STREAM_END_WARNING)
            return False
        except (SessionError, WireClientError) as exc:
            print(f"*** Session error: {exc} ***")
            return True
        print(f"Session started. session_id={session.session_id}")
        return True

    # /go <text> -- chat, then run one turn.
    if text.startswith("/go"):
        body = text.split(" ", 1)[1].strip() if " " in text else ""
        return _handle_go(session, body)

    # Plain text (no leading /) -- shorthand for /go <text>.
    if not text.startswith("/"):
        return _handle_go(session, text)

    # Unknown command -- print an error and keep the loop going.
    print(f"*** Unknown command: {text} ***")
    return True


def _handle_go(session: CliSession, text: str) -> bool:
    """chat(text) + run_turn(); print narrations; resolve a parked turn via the approval
    gate. Returns False only on StreamEndedError (loud warning, clean shutdown),
    True otherwise (loop continues)."""
    try:
        session.chat(text)
        result = session.run_turn()
    except StreamEndedError:
        # R2: the SSE stream ended -- the DM role is dead. Break the loop, do NOT
        # reconnect (out of scope).
        print(_STREAM_END_WARNING)
        return False
    except (TransportError, SessionError, ApprovalError) as exc:
        # Transient transport failure / lifecycle failure / approval failure: print,
        # do NOT break the loop -- the user can retry.
        print(f"*** Turn error: {type(exc).__name__}: {exc} ***")
        return True

    for narration in result.narrations:
        print(narration)

    if result.parked:
        try:
            _approve_parked_turn(session, result)
        except StreamEndedError:
            # R2: the SSE stream ended during the approval flow -- the DM role is
            # dead. Break the loop, do NOT reconnect (out of scope).
            print(_STREAM_END_WARNING)
            return False
        except (TransportError, SessionError, ApprovalError) as exc:
            # Approval-flow failure: print, do NOT break the loop.
            print(f"*** Approval error: {type(exc).__name__}: {exc} ***")
    return True


def _approve_parked_turn(session: CliSession, result: TurnResult) -> None:
    """Resolve a parked run_turn via the approval gate (U3), per the approval flow:
    print the approval prompt (tool/summary/approval_id), prompt y/n, approve on y,
    reject on n, and reject (conservative default) on any other input."""
    approval_gate = ApprovalGate(session)
    print(
        f"*** Pending approval: tool={result.tool} summary={result.summary} "
        f"approval_id={result.approval_id} ***"
    )
    print("Approve? [y/n] ")
    while True:
        try:
            answer = sys.stdin.readline()
        except (EOFError, OSError):
            answer = ""
        if not answer:
            # EOF during the prompt: conservative default is reject.
            _decide(session, approval_gate, result, "reject")
            return
        answer = answer.strip()
        if answer.lower() in ("y", "yes"):
            _decide(session, approval_gate, result, "approve")
            return
        if answer.lower() in ("n", "no"):
            _decide(session, approval_gate, result, "reject")
            return
        # Any other input: treat as "n" (reject).
        _decide(session, approval_gate, result, "reject")
        return


def _decide(session: CliSession, approval_gate: ApprovalGate, result: TurnResult, decision: str) -> None:
    """Echo one decision (approve/reject) through ApprovalGate and print the outcome."""
    if decision == "approve":
        outcome = approval_gate.approve(result.approval_id)
    else:
        outcome = approval_gate.reject(result.approval_id)
    print(
        f"Approval outcome: state={outcome.state} decision={outcome.decision} "
        f"reaped={outcome.reaped} narrations={outcome.narrations}"
    )
    if outcome.state == "failed":
        print(f"*** Approval failed: {outcome.error} ***")


def main() -> None:
    """Run the CLI REPL. Entry point for `python -m frontend.cli`."""
    base_url = os.environ.get("DNT_HOST_URL", "http://127.0.0.1:8000").strip()
    conn_id = os.environ.get("DNT_CONN_ID", "cli-1").strip()

    client = WireClient(base_url, conn_id)
    try:
        client.start()  # SUBSCRIBE-BEFORE-SEND
    except (TransportError, WireClientError) as exc:
        print(f"*** Connection failed: {type(exc).__name__}: {exc} ***")
        return

    session = CliSession(client)
    print("Dungeons & Talkies CLI REPL. Type /help for commands. /quit to exit.")
    try:
        while True:
            try:
                line = sys.stdin.readline()
            except (EOFError, OSError):
                # EOF (stdin closed): same as /quit -- clean shutdown.
                break
            if line == "":
                # Real EOF: sys.stdin.readline() returns "" at end-of-input (it does
                # NOT raise EOFError). Treat as /quit -- clean shutdown.
                break
            if not line.strip():
                continue  # empty line -> ignore.
            if not _handle_command(session, line):
                break
    except KeyboardInterrupt:
        print("\nGoodbye.")
    finally:
        session.close()  # closes the WireClient; idempotent, never raises.
