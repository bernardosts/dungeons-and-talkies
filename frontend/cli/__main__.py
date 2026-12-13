"""REPL (GAP-2 unit 6, SU-5): the CLI interactive loop, rebuilt around the richer-CLI
collaborators -- TokenStore, ReconnectController, CliSession, CommandDispatcher.

Structure (docs/mvp/frontend-cli.md section A): all verb handling lives in
frontend/cli/commands.py (CommandDispatcher.handle); this module shrinks to building the
collaborators and running the REPL loop. The obsolete Slice-1 _STREAM_END_WARNING is DELETED:
spec Decision 1 deliberately reverses it -- a stream drop now triggers AUTOMATIC reconnect
(section C), and reconnect-False drops the token back to a role-less state (Decision 6).

Auto-reconnect wiring: StreamEndedError PROPAGATES out of CommandDispatcher.handle() (commands.py
error policy); this REPL loop catches it, runs controller.reconnect(), RESYNCS session._client to
the new controller.client (ApprovalGate + CliSession read session._client; raw frames go via
controller.client -- after a reconnect both must point at the SAME new WireClient), then runs the
minimal replay drain (_drain_replay, the LISTEN phase per the documented SU-3 deviation: the
resume replay is consumed HERE, not inside reconnect()), and returns to command reading.

This is a SCRIPT, not a library: one main() entry point, no classes exported. Stdlib only plus the
sibling frontend.cli modules. ZERO backend/ or engine/ imports. ASCII only.
"""

from __future__ import annotations

import os
import sys

from frontend.cli.client import (
    StreamEndedError,
    TransportError,
    WireClient,
    WireClientError,
)
from frontend.cli.commands import CommandDispatcher
from frontend.cli.identity import TokenStore
from frontend.cli.reconnect import ReconnectController
from frontend.cli.session import CliSession

# Frame timeout for the replay drain: kept in sync with CommandDispatcher's default
# (commands.py __init__ frame_timeout=10.0). A 10s tail-pause when the replay is fully drained
# is an accepted MVP tradeoff (SU-5 brief section 5).
_FRAME_TIMEOUT = 10.0


def _print_narration(text: str, speaker: str | None) -> None:
    """Render one narration line: the text, prefixed by the speaker when the frame carries one
    (frontend-api.md 4.1/4.2: the replay event payload is {text, speaker}; speaker is optional
    and the LIVE narration frame has no speaker at all)."""
    if speaker:
        print(f"[{speaker}] {text}")
    else:
        print(text)


def _render_replay_frame(frame: dict, controller: ReconnectController) -> None:
    """Render the MINIMAL replay subset (Option A; full section-H theatrical rendering is
    recorded POST-MVP debt). note_seq() runs for EVERY frame first (it is a no-op for
    non-event / seq-less frames), so the C.1 anchor stays correct for replayed events."""
    controller.note_seq(frame)
    ftype = frame.get("type")
    if ftype == "event":
        # Replay carrier (frontend-api.md 4.2): render ONLY kind=narration (payload
        # {text, speaker}); every other kind is POST-MVP debt.
        if frame.get("kind") == "narration":
            payload = frame.get("payload") or {}
            _print_narration(payload.get("text", ""), payload.get("speaker"))
        return
    if ftype == "narration":
        # LIVE narration shape (frontend-api.md 4.1, limitation 2: render BOTH shapes):
        # {text, speaker?}, no seq.
        _print_narration(frame.get("text", ""), frame.get("speaker"))
        return
    if ftype == "pending_approval":
        # frontend-api.md 4.5: {approval_id, tool, summary}. SU-4b-ii made the approval id
        # REQUIRED, so print the id-based hint -- NO interactive stdin re-prompt here (that
        # would conflict with listen-then-speak: the drain must not block on user input).
        approval_id = frame.get("approval_id", "")
        print(
            f"*** pending approval: tool={frame.get('tool', '')} "
            f"summary={frame.get('summary', '')} approval_id={approval_id} ***"
        )
        print(f"decide via: /approval approve {approval_id} (or /approval reject {approval_id})")
        return
    if ftype == "error":
        # frontend-api.md 4.6: displayable message; errors are events, never HTTP codes.
        print(f"*** error: {frame.get('message', '')} ***")
        return
    # ALL OTHER frame types (room_status, harness_state, auth_ok, history, other event kinds):
    # SKIP (note_seq already ran). Full rendering is POST-MVP debt.


def _drain_replay(controller: ReconnectController, frame_timeout: float) -> None:
    """The LISTEN phase (SU-3 documented deviation): consume the resume replay + snapshot
    frames that reconnect() deliberately did NOT consume, render the minimal subset, advance
    the seq anchor, and return so the REPL resumes command reading ("speak").

    Stop conditions: TimeoutError = the replay is drained (MVP stop condition; the accepted
    10s tail-pause tradeoff). StreamEndedError = the stream dropped AGAIN mid-drain -- CRITICAL:
    this runs INSIDE the REPL's `except StreamEndedError` handler, so it MUST NOT propagate
    (it would crash main()); just stop draining -- the next command re-triggers reconnect."""
    client = controller.client
    if client is None:
        return
    while True:
        try:
            frame = client.next_frame(timeout=frame_timeout)
        except TimeoutError:
            break  # replay drained (MVP stop condition)
        except StreamEndedError:
            break  # stream ended mid-drain: do NOT propagate; the next command reconnects
        _render_replay_frame(frame, controller)


def main() -> None:
    """Run the CLI REPL. Entry point for `python -m frontend.cli`."""
    base_url = os.environ.get("DNT_HOST_URL", "http://127.0.0.1:8000").strip()

    # Build the collaborators (SU-5 wiring). The controller mints conn ids now: the INITIAL
    # client goes through mint_conn_id() too (first id "cli-1"), so the first reconnect yields
    # "cli-2" (mint_conn_id docstring; spec section C example).
    store = TokenStore()
    controller = ReconnectController(base_url=base_url, token_store=store)
    conn_id = controller.mint_conn_id()
    client = WireClient(base_url, conn_id)
    try:
        client.start()  # SUBSCRIBE-BEFORE-SEND
    except (TransportError, WireClientError) as exc:
        print(f"*** Connection failed: {type(exc).__name__}: {exc} ***")
        return
    # Assign so the first reconnect closes THIS client and mints a fresh one (reconnect.py).
    controller.client = client

    session = CliSession(client)
    dispatcher = CommandDispatcher(session=session, controller=controller, token_store=store)

    print("Dungeons & Talkies CLI REPL. Type /help for commands. /quit to exit.")
    try:
        while True:
            try:
                line = sys.stdin.readline()
            except (EOFError, OSError):
                # EOF (stdin closed): same as /quit -- clean shutdown.
                break
            if line == "":
                # Real EOF: sys.stdin.readline() returns "" at end-of-input.
                break
            if not line.strip():
                continue  # empty line -> ignore.

            try:
                keep = dispatcher.handle(line)
            except StreamEndedError:
                # AUTOMATIC reconnect (spec Decision 1). StreamEndedError PROPAGATES out of
                # handle() (commands.py error policy) -- we catch it HERE, at the REPL level.
                print("stream ended -- reconnecting")
                if not controller.reconnect():
                    # reconnect() returned False: it already DROPPED the token (Decision 6).
                    # Role-less state: the user can /room (DM) or /join to start fresh.
                    print("*** reconnect failed -- role lost; /room (DM) or /join to start fresh ***")
                    continue
                # RESYNC: ApprovalGate + CliSession methods read session._client; raw frames
                # go via controller.client. After a reconnect both must point at the SAME
                # new client.
                session._client = controller.client
                _drain_replay(controller, _FRAME_TIMEOUT)  # LISTEN phase, then back to SPEAK.
                continue
            if not keep:
                break  # /quit//exit clean shutdown (commands.py contract).
    except KeyboardInterrupt:
        print("\nGoodbye.")
    finally:
        session.close()  # closes the current WireClient; idempotent, never raises.
