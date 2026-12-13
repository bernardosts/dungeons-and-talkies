"""Hermetic tests for frontend/cli/commands.py (SU-4a): role-gated command dispatch.

NO sockets, NO real WireClient: a FakeSession records calls + serves scripted state, a
FakeController carries a settable is_dm + a recording FakeClient + recorded reconnect() calls
+ a last_seq anchor, the REAL TokenStore is used, and ApprovalGate is faked via monkeypatch
for the /go parked flow. stdin is faked for the approval prompt. Every test asserts a
CONTRACT consequence (return value, recorded call, store state, gating refusal, printed
output via capsys) -- never a bare "did not raise".

ASCII only. Modern type syntax. No emoji/arrows/box-drawing anywhere.
"""

from __future__ import annotations

import sys

import pytest

from frontend.cli import commands
from frontend.cli.approval import ApprovalError, ApprovalOutcome
from frontend.cli.client import StreamEndedError
from frontend.cli.identity import TokenStore
from frontend.cli.session import SessionError, TurnResult

_SECRET_TOKEN = "SUPERSECRET-TOKEN-XYZ"  # must NEVER leak into captured output


# ------------------------------------------------------------------ fakes


class FakeClient:
    """Minimal WireClient stand-in: records send(); counts next_frame() calls. Scripted
    frames mode (SU-4b-ii): ``frames`` entries are popped in order -- a dict is returned,
    an Exception instance is raised (TimeoutError / StreamEndedError). With EMPTY frames
    the SU-4a contract stands: the dispatcher must NEVER consume frames (the SU-5 REPL
    loop owns the replay) -- the AssertionError guard below is never reached by SU-4a/SU-4b-i
    tests (they assert next_frame_calls == 0 without calling next_frame)."""

    def __init__(self, frames: list | None = None) -> None:
        self.sent: list[dict] = []
        self.frames: list = list(frames) if frames else []
        self.next_frame_calls = 0
        self.close_calls = 0

    def send(self, frame: dict) -> None:
        self.sent.append(frame)

    def next_frame(self, timeout: float | None = None) -> dict:
        self.next_frame_calls += 1
        if self.frames:
            item = self.frames.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        raise AssertionError("dispatcher must not consume frames")  # SU-4a guard, unchanged

    def close(self) -> None:
        self.close_calls += 1


class FakeSession:
    """Minimal CliSession stand-in: records calls, serves scripted state, scripted failures."""

    def __init__(self) -> None:
        self.room_id: str | None = None
        self.invite_code: str | None = None
        self.session_id: str | None = None
        self.player_id: str | None = None
        self.owner_token: str | None = None
        self.player_token: str | None = None
        self.room_phase: str | None = None
        self.last_seq = 0
        self._client = FakeClient()  # ApprovalGate reads session._client (unused here: faked)
        self.calls: list[tuple] = []
        self.next_turn: TurnResult | None = None
        self.turn_error: Exception | None = None

    def _record(self, *call: object) -> None:
        self.calls.append(call)

    def _named(self, name: str) -> list[tuple]:
        return [c for c in self.calls if c and c[0] == name]

    def create_room(self, name: str) -> str:
        self._record("create_room", name)
        if isinstance(getattr(self, "create_error", None), Exception):
            raise self.create_error
        self.room_id = "room-1"
        self.invite_code = "INVITE-1"
        self.owner_token = "OWNER-TOKEN"
        self.player_id = "p-dm"
        return self.room_id

    def join_room(self, invite_code: str, name: str) -> str:
        self._record("join_room", invite_code, name)
        if isinstance(getattr(self, "join_error", None), Exception):
            raise self.join_error
        self.room_id = "room-1"
        self.invite_code = invite_code
        self.player_token = "PLAYER-TOKEN"
        self.player_id = "p-2"
        return self.room_id

    def start_session(self, title: str | None = None) -> str:
        self._record("start_session", title)
        if isinstance(getattr(self, "session_error", None), Exception):
            raise self.session_error
        self.session_id = "sess-1"
        return self.session_id

    def chat(self, text: str) -> None:
        self._record("chat", text)

    def run_turn(self) -> TurnResult:
        self._record("run_turn")
        if self.turn_error is not None:
            raise self.turn_error
        if self.next_turn is not None:
            return self.next_turn
        return TurnResult(
            state="complete",
            turn_seq=1,
            error=None,
            narrations=["a narration"],
            parked=False,
            approval_id=None,
            tool=None,
            summary=None,
        )

    def close(self) -> None:
        self._client.close()


class FakeController:
    """Minimal ReconnectController stand-in: settable is_dm, recorded reconnect(), last_seq."""

    def __init__(self) -> None:
        self.is_dm: bool | None = None
        self.last_seq = 5
        self.client = FakeClient()
        self.reconnect_calls = 0
        self.next_reconnect_ok = True

    def reconnect(self) -> bool:
        self.reconnect_calls += 1
        return self.next_reconnect_ok


class FakeStdin:
    """Scripted stdin for the approval prompt: readline() pops lines; "" means EOF."""

    def __init__(self, *lines: str) -> None:
        self._lines = list(lines)

    def readline(self) -> str:
        if self._lines:
            return self._lines.pop(0)
        return ""  # EOF: sys.stdin.readline() returns "" at end-of-input


def _make_fake_gate(recorder: dict):
    """Build a fake ApprovalGate class that records construction + decisions."""

    class FakeApprovalGate:
        def __init__(self, session, *, frame_timeout: float = 10.0) -> None:
            recorder["frame_timeout"] = frame_timeout

        def approve(self, approval_id: str) -> ApprovalOutcome:
            recorder["decision"] = ("approve", approval_id)
            return ApprovalOutcome(
                state="complete",
                turn_seq=2,
                error=None,
                narrations=["gate done"],
                decision="approve",
                reaped=False,
            )

        def reject(self, approval_id: str) -> ApprovalOutcome:
            recorder["decision"] = ("reject", approval_id)
            return ApprovalOutcome(
                state="complete",
                turn_seq=2,
                error=None,
                narrations=["gate done"],
                decision="reject",
                reaped=False,
            )

    return FakeApprovalGate


def _build(
    monkeypatch: pytest.MonkeyPatch,
    *,
    store_is_dm: bool | None = None,
    controller_is_dm: bool | None = None,
    frame_timeout: float = 10.0,
) -> tuple[commands.CommandDispatcher, FakeSession, FakeController, TokenStore]:
    """Wire a dispatcher over the fakes + the REAL TokenStore."""
    session = FakeSession()
    controller = FakeController()
    controller.is_dm = controller_is_dm
    store = TokenStore()
    if store_is_dm is not None:
        store.set(
            token=_SECRET_TOKEN,
            room_id="room-store",
            is_dm=store_is_dm,
            player_id="p-1",
            invite_code="INVITE-1",
        )
    dispatcher = commands.CommandDispatcher(
        session=session,
        controller=controller,
        token_store=store,
        frame_timeout=frame_timeout,
    )
    return dispatcher, session, controller, store


# ------------------------------------------------------------------ 1. /room


def test_room_success(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """/room <name>: create_room called, store persisted (is_dm=True, owner_token,
    invite_code), "Room created" printed, returns True."""
    d, session, _, store = _build(monkeypatch)
    assert d.handle("/room MyRoom") is True
    assert session._named("create_room") == [("create_room", "MyRoom")]
    assert store.is_dm is True
    assert store.token == "OWNER-TOKEN"
    assert store.room_id == "room-1"
    assert store.invite_code == "INVITE-1"
    assert store.player_id == "p-dm"
    out = capsys.readouterr().out
    assert "Room created. room_id=room-1 invite_code=INVITE-1" in out


def test_room_empty_name_still_calls_create_room(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """/room with no name still calls create_room("") -- the dispatcher never invents a
    name (PINNED brief behavior)."""
    d, session, _, _ = _build(monkeypatch)
    assert d.handle("/room") is True
    assert session._named("create_room") == [("create_room", "")]


# ------------------------------------------------------------------ 2/3. /join


def test_join_success(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """/join <code> [name]: join_room called with (invite_code, name), store persisted
    (is_dm=False, player_token), "Joined room" printed, returns True."""
    d, session, _, store = _build(monkeypatch)
    assert d.handle("/join INV-9 hero") is True
    assert session._named("join_room") == [("join_room", "INV-9", "hero")]
    assert store.is_dm is False
    assert store.token == "PLAYER-TOKEN"
    assert "Joined room. room_id=room-1" in capsys.readouterr().out


def test_join_empty_invite_usage_error(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """/join with no invite code: local usage error, join_room NOT called, returns True."""
    d, session, _, store = _build(monkeypatch)
    assert d.handle("/join") is True
    assert session._named("join_room") == []
    assert store.has_token is False
    assert "Usage: /join" in capsys.readouterr().out


# ------------------------------------------------------------------ 4. DM-only gating


def test_dm_only_gating_player_refused(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """role=False (player): /session and /go refused with the DM-only message; the
    underlying session methods are NOT called."""
    d, session, _, _ = _build(monkeypatch, store_is_dm=False)
    assert d.handle("/session title") is True
    assert d.handle("/go hello") is True
    assert session.calls == []  # nothing reached the session
    out = capsys.readouterr().out
    assert out.count("*** DM-only command: /session ***") == 1
    assert out.count("*** DM-only command: /go ***") == 1


# ------------------------------------------------------------------ 5. role-less gating


def test_roleless_session_refused(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """role=None: /session refused with the no-role message; start_session NOT called."""
    d, session, _, _ = _build(monkeypatch)
    assert d.handle("/session") is True
    assert session._named("start_session") == []
    assert "*** no role yet: /room (DM) or /join (player) first ***" in capsys.readouterr().out


def test_roleless_allows_lifecycle_verbs(monkeypatch: pytest.MonkeyPatch) -> None:
    """role=None: /room /join /status /help /reconnect are accepted (section B role-less
    rule); /quit returns False."""
    d, session, controller, _ = _build(monkeypatch)
    assert d.handle("/room x") is True
    assert session._named("create_room") == [("create_room", "x")]
    assert d.handle("/join INV-1") is True
    assert d.handle("/status") is True
    assert d.handle("/help") is True
    assert d.handle("/reconnect") is True
    assert controller.reconnect_calls == 1
    assert d.handle("/quit") is False


# ------------------------------------------------------------------ 6. /say gating


def test_say_roleless_refused(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """role=None: /say refused with the no-role message; chat NOT called."""
    d, session, _, _ = _build(monkeypatch)
    assert d.handle("/say hello") is True
    assert session._named("chat") == []
    assert "no role yet" in capsys.readouterr().out


def test_say_player_chat_and_echo(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """role=False: /say calls chat and prints the LOCAL echo; run_turn is NOT called."""
    d, session, _, _ = _build(monkeypatch, store_is_dm=False)
    assert d.handle("/say hello world") is True
    assert session._named("chat") == [("chat", "hello world")]
    assert session._named("run_turn") == []
    lines = capsys.readouterr().out.splitlines()
    assert "hello world" in lines


def test_say_empty_usage_error(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """/say with empty text: local usage error, no frame (chat NOT called)."""
    d, session, _, _ = _build(monkeypatch, store_is_dm=False)
    assert d.handle("/say") is True
    assert session._named("chat") == []
    assert "Usage: /say" in capsys.readouterr().out


# ------------------------------------------------------------------ 7. /session


def test_session_with_and_without_title(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """role=True: /session <title> calls start_session(title); bare /session calls
    start_session(None); "Session started" printed."""
    d, session, _, _ = _build(monkeypatch, store_is_dm=True)
    assert d.handle("/session The Lost Mine") is True
    assert session._named("start_session") == [("start_session", "The Lost Mine")]
    assert "Session started. session_id=sess-1" in capsys.readouterr().out
    assert d.handle("/session") is True
    assert session._named("start_session")[-1] == ("start_session", None)


# ------------------------------------------------------------------ 8. /go + parked approval


def test_go_chat_run_narrations(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """role=True: /go <text> calls chat(text) then run_turn(); narrations are printed."""
    d, session, _, _ = _build(monkeypatch, store_is_dm=True)
    session.next_turn = TurnResult(
        state="complete",
        turn_seq=1,
        error=None,
        narrations=["first line", "second line"],
        parked=False,
        approval_id=None,
        tool=None,
        summary=None,
    )
    assert d.handle("/go roll the dice") is True
    assert session._named("chat") == [("chat", "roll the dice")]
    assert session._named("run_turn") == [("run_turn",)]
    out = capsys.readouterr().out
    assert "first line" in out and "second line" in out


def test_go_bare_runs_turn_without_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    """role=True: bare /go runs the turn WITHOUT a chat frame."""
    d, session, _, _ = _build(monkeypatch, store_is_dm=True)
    assert d.handle("/go") is True
    assert session._named("chat") == []
    assert session._named("run_turn") == [("run_turn",)]


def test_go_parked_approve(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """Parked /go: prompt printed; stdin "y" -> ApprovalGate.approve(approval_id) with the
    dispatcher's frame_timeout; outcome line printed."""
    recorder: dict = {}
    monkeypatch.setattr(commands, "ApprovalGate", _make_fake_gate(recorder))
    monkeypatch.setattr(sys, "stdin", FakeStdin("y\n"))
    d, session, _, _ = _build(monkeypatch, store_is_dm=True, frame_timeout=7.5)
    session.next_turn = TurnResult(
        state="parked",
        turn_seq=1,
        error=None,
        narrations=[],
        parked=True,
        approval_id="ap-1",
        tool="tool-x",
        summary="sum-y",
    )
    assert d.handle("/go") is True
    assert recorder["decision"] == ("approve", "ap-1")
    assert recorder["frame_timeout"] == 7.5  # frame_timeout reaches ApprovalGate
    out = capsys.readouterr().out
    assert "*** Pending approval: tool=tool-x summary=sum-y approval_id=ap-1 ***" in out
    assert "Approve? [y/n]" in out
    assert "Approval outcome: state=complete decision=approve reaped=False" in out


def test_go_parked_reject_on_n_and_eof(monkeypatch: pytest.MonkeyPatch) -> None:
    """Parked /go: "n" -> reject; EOF/empty input -> reject (conservative default)."""
    recorder: dict = {}
    monkeypatch.setattr(commands, "ApprovalGate", _make_fake_gate(recorder))
    monkeypatch.setattr(sys, "stdin", FakeStdin("n\n", ""))
    d, session, _, _ = _build(monkeypatch, store_is_dm=True)
    session.next_turn = TurnResult(
        state="parked",
        turn_seq=1,
        error=None,
        narrations=[],
        parked=True,
        approval_id="ap-2",
        tool="t",
        summary="s",
    )
    assert d.handle("/go") is True
    assert recorder["decision"] == ("reject", "ap-2")
    assert d.handle("/go") is True
    assert recorder["decision"] == ("reject", "ap-2")  # EOF -> reject


# ------------------------------------------------------------------ 9. /reconnect


def test_reconnect_ok_and_fail(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """/reconnect: controller.reconnect() called; True -> "Reconnected."; False -> the
    identity-dropped message. The dispatcher NEVER consumes frames (replay belongs to the
    SU-5 REPL loop)."""
    d, _, controller, _ = _build(monkeypatch)
    assert d.handle("/reconnect") is True
    assert controller.reconnect_calls == 1
    assert "Reconnected." in capsys.readouterr().out
    assert controller.client.next_frame_calls == 0  # replay NOT consumed by the dispatcher

    controller.next_reconnect_ok = False
    assert d.handle("/reconnect") is True
    assert controller.reconnect_calls == 2
    out = capsys.readouterr().out
    assert "Reconnect failed -- identity dropped." in out
    assert "Start a new room (/room) or /join." in out
    assert controller.client.next_frame_calls == 0


# ------------------------------------------------------------------ 10. /status


def test_status_dump_never_prints_token(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """/status prints role/room_id/phase/last_seq/token-held; the token VALUE never appears."""
    d, session, controller, _ = _build(monkeypatch, store_is_dm=True)
    session.room_phase = "ACTIVE"
    controller.last_seq = 7
    assert d.handle("/status") is True
    out = capsys.readouterr().out
    assert "role: DM" in out
    assert "room_id: room-store" in out  # session.room_id None -> store.room_id
    assert "phase: ACTIVE" in out
    assert "last_seq: 7" in out
    assert "token: yes" in out
    assert _SECRET_TOKEN not in out  # NEVER-REVEAL (section D)


# ------------------------------------------------------------------ 11. /quit /exit


def test_quit_and_exit(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """/quit and /exit print "Goodbye." and return False (clean shutdown)."""
    d, _, _, _ = _build(monkeypatch)
    assert d.handle("/quit") is False
    assert d.handle("/exit") is False
    assert capsys.readouterr().out.count("Goodbye.") == 2


# ------------------------------------------------------------------ 12. unknown verbs


def test_unknown_verb(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """Unknown verb: "Unknown command" printed, returns True."""
    d, _, _, _ = _build(monkeypatch)
    assert d.handle("/frobnicate") is True
    assert "*** Unknown command: /frobnicate ***" in capsys.readouterr().out


def test_verb_parsing_is_tokenwise(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """/roommate must NOT match /room (proper first-token parsing)."""
    d, session, _, _ = _build(monkeypatch)
    assert d.handle("/roommate bob") is True
    assert session._named("create_room") == []
    assert "*** Unknown command: /roommate ***" in capsys.readouterr().out


# ------------------------------------------------------------------ 13. plain-text shorthand


def test_plain_text_shorthand_dm(monkeypatch: pytest.MonkeyPatch) -> None:
    """role=True: plain text behaves as /go (chat + run_turn)."""
    d, session, _, _ = _build(monkeypatch, store_is_dm=True)
    assert d.handle("roll the dice") is True
    assert session._named("chat") == [("chat", "roll the dice")]
    assert session._named("run_turn") == [("run_turn",)]


def test_plain_text_shorthand_player(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """role=False: plain text behaves as /say (chat + local echo, NO run_turn)."""
    d, session, _, _ = _build(monkeypatch, store_is_dm=False)
    assert d.handle("hello there") is True
    assert session._named("chat") == [("chat", "hello there")]
    assert session._named("run_turn") == []
    assert "hello there" in capsys.readouterr().out.splitlines()


def test_plain_text_shorthand_roleless(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """role=None: plain text is refused with the no-role message; chat NOT called."""
    d, session, _, _ = _build(monkeypatch)
    assert d.handle("hello?") is True
    assert session._named("chat") == []
    assert "no role yet" in capsys.readouterr().out


# ------------------------------------------------------------------ 14. transient error


def test_transient_session_error_printed_loop_continues(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """A SessionError from create_room is printed ("<Verb> error: <Type>: <msg>") and the
    loop continues (True)."""
    d, session, _, _ = _build(monkeypatch)
    session.create_error = SessionError("boom")
    assert d.handle("/room x") is True
    out = capsys.readouterr().out
    assert "*** Room error: SessionError: boom ***" in out


# ------------------------------------------------------------------ 15. StreamEndedError propagates


def test_stream_ended_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    """StreamEndedError from run_turn PROPAGATES out of handle() (the SU-5 REPL loop catches
    it and auto-reconnects)."""
    d, session, _, _ = _build(monkeypatch, store_is_dm=True)
    session.turn_error = StreamEndedError("stream gone")
    with pytest.raises(StreamEndedError):
        d.handle("/go")


# ------------------------------------------------------------------ 16. empty line


def test_empty_line_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    """Empty/whitespace-only lines: ignored, returns True, nothing called."""
    d, session, _, _ = _build(monkeypatch)
    assert d.handle("") is True
    assert d.handle("   ") is True
    assert session.calls == []


# ------------------------------------------------------------------ role source (pinned)


def test_controller_is_dm_wins_over_store(monkeypatch: pytest.MonkeyPatch) -> None:
    """After a reconnect refresh, controller.is_dm WINS over a stale store.is_dm: a store
    PLAYER with controller.is_dm=True is treated as DM (/session allowed)."""
    d, session, _, _ = _build(monkeypatch, store_is_dm=False, controller_is_dm=True)
    assert d.handle("/session") is True
    assert session._named("start_session") == [("start_session", None)]


def test_controller_none_falls_back_to_store(monkeypatch: pytest.MonkeyPatch) -> None:
    """controller.is_dm=None (initial connection): the role comes from the store."""
    d, session, _, _ = _build(monkeypatch, store_is_dm=False)
    assert d.handle("/session") is True  # DM-only refused for the player...
    assert session._named("start_session") == []  # ...nothing called
    assert d.handle("/go") is True
    assert session._named("run_turn") == []


# ------------------------------------------------------------------ SU-4b-i: raw-frame verbs
# Fire-and-forget: send the frame via controller.client, print a local confirmation,
# return True. The dispatcher must NEVER call next_frame() (the SU-5 REPL loop owns all
# frame consumption).


def test_steer_dm_sends_frame_and_prints_confirmation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """/steer (DM, after /room): exact steer frame sent, "steer sent" printed, no consumption."""
    d, _, controller, _ = _build(monkeypatch, store_is_dm=True)
    d.handle("/room DMRoom")
    assert d.handle("/steer make it darker") is True
    assert controller.client.sent == [
        {"room_id": "room-1", "text": "make it darker", "type": "steer"}
    ]
    assert controller.client.next_frame_calls == 0  # NO frame consumption
    out = capsys.readouterr().out
    assert "steer sent" in out
    # room_phase is None: the OPEN-phase reminder must NOT appear.
    assert "declines all pending approvals" not in out


def test_steer_open_phase_prints_decline_reminder(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """/steer with session.room_phase == "OPEN": the decline-reminder line is printed in
    addition to "steer sent" (room_phase is the proxy for "a gate is held")."""
    d, session, controller, _ = _build(monkeypatch, store_is_dm=True)
    d.handle("/room DMRoom")
    session.room_phase = "OPEN"
    assert d.handle("/steer dim the lights") is True
    assert controller.client.sent == [
        {"room_id": "room-1", "text": "dim the lights", "type": "steer"}
    ]
    assert controller.client.next_frame_calls == 0
    out = capsys.readouterr().out
    assert "steer sent" in out
    assert "*** note: a steer while a gate is held declines all pending approvals ***" in out


def test_steer_player_refused_no_frame(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """/steer player (role False): refused with the DM-only message BEFORE dispatch; no frame."""
    d, _, controller, _ = _build(monkeypatch, store_is_dm=False)
    d.handle("/join INV-1 hero")
    controller.client.sent.clear()  # the /join itself sends nothing; assert the verb sent nothing
    assert d.handle("/steer sneaky text") is True
    assert controller.client.sent == []
    assert "*** DM-only command: /steer ***" in capsys.readouterr().out


def test_steer_empty_text_usage_error_no_frame(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """/steer with empty/whitespace text: usage error printed; no frame sent."""
    d, _, controller, _ = _build(monkeypatch, store_is_dm=True)
    d.handle("/room DMRoom")
    assert d.handle("/steer") is True
    assert d.handle("/steer    ") is True
    assert controller.client.sent == []
    out = capsys.readouterr().out
    assert out.count("*** Usage: /steer <text> ***") == 2


def test_cancel_dm_sends_frame_and_prints_confirmation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """/cancel (DM): exact cancel frame sent, "cancel sent" printed, no consumption."""
    d, _, controller, _ = _build(monkeypatch, store_is_dm=True)
    d.handle("/room DMRoom")
    assert d.handle("/cancel") is True
    assert controller.client.sent == [{"room_id": "room-1", "type": "cancel"}]
    assert controller.client.next_frame_calls == 0
    assert "cancel sent" in capsys.readouterr().out


def test_cancel_player_refused_no_frame(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """/cancel player (role False): refused with the DM-only message; no frame."""
    d, _, controller, _ = _build(monkeypatch, store_is_dm=False)
    d.handle("/join INV-1 hero")
    controller.client.sent.clear()
    assert d.handle("/cancel") is True
    assert controller.client.sent == []
    assert "*** DM-only command: /cancel ***" in capsys.readouterr().out


def test_close_dm_sends_frame_and_prints_confirmation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """/close (DM): exact room.close frame sent, "close sent" printed, no consumption."""
    d, _, controller, _ = _build(monkeypatch, store_is_dm=True)
    d.handle("/room DMRoom")
    assert d.handle("/close") is True
    assert controller.client.sent == [{"room_id": "room-1", "type": "room.close"}]
    assert controller.client.next_frame_calls == 0
    assert "close sent" in capsys.readouterr().out


def test_close_player_refused_no_frame(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """/close player (role False): refused with the DM-only message; no frame."""
    d, _, controller, _ = _build(monkeypatch, store_is_dm=False)
    d.handle("/join INV-1 hero")
    controller.client.sent.clear()
    assert d.handle("/close") is True
    assert controller.client.sent == []
    assert "*** DM-only command: /close ***" in capsys.readouterr().out


def test_leave_player_sends_frame_and_prints_confirmation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """/leave player (role False): exact room.leave frame sent, "left room" printed, no
    consumption."""
    d, _, controller, _ = _build(monkeypatch, store_is_dm=False)
    d.handle("/join INV-1 hero")
    controller.client.sent.clear()
    assert d.handle("/leave") is True
    assert controller.client.sent == [{"room_id": "room-1", "type": "room.leave"}]
    assert controller.client.next_frame_calls == 0
    assert "left room" in capsys.readouterr().out


def test_leave_roleless_refused_no_frame(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """/leave role-less (role None): refused with the no-role message; no frame."""
    d, _, controller, _ = _build(monkeypatch)
    assert d.handle("/leave") is True
    assert controller.client.sent == []
    assert "*** no role yet: /room (DM) or /join (player) first ***" in capsys.readouterr().out


def test_raw_frame_verb_no_room_bound_guard(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Guard: no room bound (session.room_id None, no store token): role forced via
    controller.is_dm=True, /cancel prints the no-room message and sends nothing."""
    d, _, controller, _ = _build(monkeypatch, controller_is_dm=True)
    assert d.handle("/cancel") is True
    assert controller.client.sent == []
    assert "*** no room bound: /room or /join first ***" in capsys.readouterr().out


# ------------------------------------------------------------------ SU-4b-ii: /dmtool + /approval
# /dmtool is the ONE frame-consuming verb (spec section E: await the sender-only
# dm_tool_result). FakeClient.frames scripts the frames: a dict is returned, an Exception
# instance is raised. /approval reuses ApprovalGate via monkeypatched fake (decision
# recorder); the handler sends NO frame directly.


_DMTOOL_RESULT = {
    "kind": "dm_tool_result",
    "payload": {"tool": "npc.create", "result": "Gorm created"},
    "type": "event",
}


def _dmtool_dm(monkeypatch: pytest.MonkeyPatch):
    """Common /dmtool fixture: DM role via store + /room DMRoom (session.room_id ==
    store.room_id == "room-1")."""
    d, _, controller, _ = _build(monkeypatch, store_is_dm=True)
    d.handle("/room DMRoom")
    return d, controller


def test_dmtool_success_sends_frame_and_prints_result(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Exact dm_tool_call frame sent (field is args, NOT payload); payload.result printed
    verbatim; exactly ONE frame consumed."""
    d, controller = _dmtool_dm(monkeypatch)
    controller.client.frames = [dict(_DMTOOL_RESULT)]
    assert d.handle('/dmtool npc.create {"name": "Gorm"}') is True
    assert controller.client.sent == [
        {"room_id": "room-1", "tool": "npc.create", "args": {"name": "Gorm"}, "type": "dm_tool_call"}
    ]
    assert controller.client.next_frame_calls == 1
    out = capsys.readouterr().out
    assert "Gorm created" in out  # payload.result VERBATIM


def test_dmtool_error_frame_prints_message(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """An error frame (e.g. "room busy: ...") prints the server message; returns True."""
    d, controller = _dmtool_dm(monkeypatch)
    controller.client.frames = [{"type": "error", "message": "room busy: x"}]
    assert d.handle('/dmtool npc.create {"name": "Gorm"}') is True
    assert controller.client.next_frame_calls == 1
    out = capsys.readouterr().out
    assert "dm_tool_call error" in out
    assert "room busy: x" in out


def test_dmtool_timeout_prints_timeout_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """TimeoutError from next_frame is caught LOCALLY (not transient): a timeout line is
    printed, returns True (never an infinite wait)."""
    d, controller = _dmtool_dm(monkeypatch)
    controller.client.frames = [TimeoutError("t")]
    assert d.handle('/dmtool npc.create {"name": "Gorm"}') is True
    assert controller.client.next_frame_calls == 1
    assert "dm_tool_call timed out" in capsys.readouterr().out


def test_dmtool_stream_end_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    """StreamEndedError from next_frame PROPAGATES out of handle() (SU-5 REPL reconnects)."""
    d, controller = _dmtool_dm(monkeypatch)
    controller.client.frames = [StreamEndedError("gone")]
    with pytest.raises(StreamEndedError):
        d.handle('/dmtool npc.create {"name": "Gorm"}')


def test_dmtool_skips_non_matching_frames(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """A narration frame BEFORE the dm_tool_result is SKIPPED (not printed, not anchored);
    two frames consumed, the result still prints."""
    d, controller = _dmtool_dm(monkeypatch)
    controller.client.frames = [
        {"room_id": None, "text": "narration-never-printed", "type": "narration"},
        dict(_DMTOOL_RESULT),
    ]
    assert d.handle('/dmtool npc.create {"name": "Gorm"}') is True
    assert controller.client.next_frame_calls == 2
    out = capsys.readouterr().out
    assert "Gorm created" in out
    assert "narration-never-printed" not in out


def test_dmtool_bad_json_no_frame_sent(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Malformed args JSON: json.JSONDecodeError reaches the transient wrapper ("Dmtool
    error"); parse happens BEFORE any send, so NO frame goes out; returns True."""
    d, controller = _dmtool_dm(monkeypatch)
    assert d.handle("/dmtool npc.create {bad") is True
    assert controller.client.sent == []
    out = capsys.readouterr().out
    assert "*** Dmtool error: JSONDecodeError:" in out


def test_dmtool_non_object_json_no_frame_sent(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """A JSON array is NOT an object: ValueError from the handler reaches the transient
    wrapper; NO frame sent; returns True."""
    d, controller = _dmtool_dm(monkeypatch)
    assert d.handle("/dmtool npc.create [1,2]") is True
    assert controller.client.sent == []
    assert "*** Dmtool error: ValueError:" in capsys.readouterr().out


def test_dmtool_usage_errors_no_frame(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Missing json-object (tool only) and bare /dmtool: usage line printed twice; no frame."""
    d, controller = _dmtool_dm(monkeypatch)
    assert d.handle("/dmtool npc.create") is True
    assert d.handle("/dmtool") is True
    assert controller.client.sent == []
    assert capsys.readouterr().out.count("*** Usage: /dmtool <tool> <json-object> ***") == 2


def test_dmtool_no_room_bound_guard(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """No room bound (role forced via controller.is_dm=True, no /room /join): no-room
    message printed; NOTHING sent."""
    d, _, controller, _ = _build(monkeypatch, controller_is_dm=True)
    assert d.handle('/dmtool npc.create {"name": "Gorm"}') is True
    assert controller.client.sent == []
    assert "*** no room bound: /room or /join first ***" in capsys.readouterr().out


def test_dmtool_player_refused_no_frame(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Player (role False after /join): refused by the DM_ONLY gate BEFORE dispatch; no
    frame, no consumption."""
    d, _, controller, _ = _build(monkeypatch, store_is_dm=False)
    d.handle("/join INV-1 hero")
    controller.client.sent.clear()
    assert d.handle('/dmtool npc.create {"name": "Gorm"}') is True
    assert controller.client.sent == []
    assert controller.client.next_frame_calls == 0
    assert "*** DM-only command: /dmtool ***" in capsys.readouterr().out


def test_approval_approve_records_decision_and_prints_outcome(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """/approval approve ap-1: fake gate records ("approve", "ap-1"); the SU-4a outcome
    line is printed (mirrors _approve_parked)."""
    recorder: dict = {}
    monkeypatch.setattr(commands, "ApprovalGate", _make_fake_gate(recorder))
    d, _, _, _ = _build(monkeypatch, store_is_dm=True)
    assert d.handle("/approval approve ap-1") is True
    assert recorder["decision"] == ("approve", "ap-1")
    out = capsys.readouterr().out
    assert "Approval outcome: state=complete decision=approve reaped=False" in out


def test_approval_reject_records_decision(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """/approval reject ap-1: fake gate records ("reject", "ap-1"); outcome line printed."""
    recorder: dict = {}
    monkeypatch.setattr(commands, "ApprovalGate", _make_fake_gate(recorder))
    d, _, _, _ = _build(monkeypatch, store_is_dm=True)
    assert d.handle("/approval reject ap-1") is True
    assert recorder["decision"] == ("reject", "ap-1")
    assert "Approval outcome: state=complete decision=reject reaped=False" in capsys.readouterr().out


def test_approval_missing_id_usage_error_gate_never_built(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """/approval approve (no id): usage line printed; the gate is NEVER built (recorder
    stays empty) -- the forced v1 required-id deviation."""
    recorder: dict = {}
    monkeypatch.setattr(commands, "ApprovalGate", _make_fake_gate(recorder))
    d, _, _, _ = _build(monkeypatch, store_is_dm=True)
    assert d.handle("/approval approve") is True
    assert "decision" not in recorder
    assert "*** Usage: /approval <approve|reject> <approval-id> ***" in capsys.readouterr().out


def test_approval_invalid_decision_usage_error_gate_never_built(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """"edit" is OUT of this slice (spec section F): /approval edit ap-1 prints the usage
    line; the gate is NEVER built."""
    recorder: dict = {}
    monkeypatch.setattr(commands, "ApprovalGate", _make_fake_gate(recorder))
    d, _, _, _ = _build(monkeypatch, store_is_dm=True)
    assert d.handle("/approval edit ap-1") is True
    assert "decision" not in recorder
    assert "*** Usage: /approval <approve|reject> <approval-id> ***" in capsys.readouterr().out


def test_approval_player_refused_gate_never_built(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Player (role False after /join): refused by the DM_ONLY gate BEFORE dispatch; the
    gate is never built and nothing is sent."""
    recorder: dict = {}
    monkeypatch.setattr(commands, "ApprovalGate", _make_fake_gate(recorder))
    d, _, controller, _ = _build(monkeypatch, store_is_dm=False)
    d.handle("/join INV-1 hero")
    controller.client.sent.clear()
    assert d.handle("/approval approve ap-1") is True
    assert "decision" not in recorder
    assert controller.client.sent == []
    assert "*** DM-only command: /approval ***" in capsys.readouterr().out


def test_approval_error_transient_printed_loop_continues(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """ApprovalError from the gate PROPAGATES to the transient wrapper (it IS in
    _TRANSIENT_ERRORS): "*** Approval error: ApprovalError: deadline ***"; returns True."""

    class RaisingGate:
        def __init__(self, session, *, frame_timeout: float = 10.0) -> None:
            pass

        def approve(self, approval_id: str) -> ApprovalOutcome:
            raise ApprovalError("deadline")

        def reject(self, approval_id: str) -> ApprovalOutcome:
            raise ApprovalError("deadline")

    monkeypatch.setattr(commands, "ApprovalGate", RaisingGate)
    d, _, _, _ = _build(monkeypatch, store_is_dm=True)
    assert d.handle("/approval approve ap-1") is True
    assert "*** Approval error: ApprovalError: deadline ***" in capsys.readouterr().out
