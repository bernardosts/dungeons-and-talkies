"""HarnessDispatcher skeleton (Unit H2 - feature/unit-host-dispatcher): the per-room turn-graph host.

Owns the per-room run state and exposes thin primitive accessors that HostRunHandle resolves.
Imports stdlib + langgraph + harness primitives (abort, cancel, turn_graph, turn_bookkeeping)
+ the injected RoomSessionManager. ASCII only. Modern type syntax. No emoji/arrows/box-drawing anywhere."""

from __future__ import annotations

import asyncio
import logging

from langgraph.errors import GraphDrained, GraphRecursionError
from langgraph.runtime import RunControl

from backend.harness.cancel import RunState, handle_cancel
from backend.harness.host_run_handle import HostRunHandle
from backend.harness.turn_bookkeeping import TurnBookkeeping, make_turn_bookkeeping
from backend.harness.turn_graph import Emitter, build_graph, set_emitter
from backend.room_session import RoomSessionManager

logger = logging.getLogger(__name__)

# Fixed system closing narration for the recursion hard stop (request-lifecycle.md:502-504:
# "max_iterations reached -> hard stop: record the error, publish a controlled closing
# narration, and end the turn cleanly"). ASCII-only; wording is a stakeholder sign-off item --
# change here (same convention as turn_graph.BRIDGE_TEXT).
HARD_STOP_TEXT = "The moment fades -- the tale will resume when the dust settles."

# Fixed system narration for the reaper auto-decline (Unit H4; request-lifecycle.md section 12:
# "Interrupt hangs (DM does not decide) -> reaper: after a timeout, auto-decline the gated
# tool with a narrated 'the DM is slow to respond; nothing happens' and continue"). The wording is
# the doc's literal promise, kept verbatim. ASCII-only; change here (same convention as
# HARD_STOP_TEXT).
REAPER_NARRATION_TEXT = "the DM is slow to respond; nothing happens"

# D-1: the 30 s auto-decline reaper timeout, named (Option A ratified; zero behavioral
# delta -- the value is unchanged, it only gets a name).
REAPER_TIMEOUT_SECONDS = 30.0


class HarnessDispatcher:
    """Turn-graph host for one room: owns run state and exposes primitive accessors."""

    def __init__(
        self,
        engine: object,
        adapter: object,
        tiers: dict[str, object],
        saver: object,
        manager: RoomSessionManager,
    ) -> None:
        self._engine = engine
        self._adapter = adapter
        self._tiers = tiers
        self._saver = saver
        # W1: the composition root (host_server create_app) injects the SAME manager it gives
        # the bridge, so rooms, locks, steer slots and the event store meet on ONE instance.
        # Required on purpose: a default would silently reintroduce the split.
        self._manager = manager
        # Build the graph ONCE and reuse it; one graph drives many turns per room.
        deps: dict[str, object] = {
            "engine": engine,
            "adapter": adapter,
            "tiers": tiers,
            "tools": [],
            "checkpoint": saver,
            # Emitter sink (set via register_emitter); None until the host bridge wires it. Read live by nodes.
            "emitter": None,
        }
        # Keep the deps reference: build_graph stores this SAME dict as the
        # module-global _DEPS the nodes read live, so register_tools/register_emitter
        # can populate entries after construction (E2E-U3).
        self._deps = deps
        self._graph = build_graph(deps)
        # Per-room state (all dicts keyed by room_id).
        self._run_state: dict[str, RunState] = {}
        # In-flight RunControl per room (cancel case-(b) cooperative-drain seam).
        self._controls: dict[str, RunControl] = {}
        self._configs: dict[str, dict[str, object]] = {}
        self._turn_seqs: dict[str, int] = {}
        self._books: dict[str, TurnBookkeeping] = {}
        # H3 (OQ1 robust option): held-approval payload memory for the join/resume
        # SNAPSHOT. While a run is PAUSED_AT_GATE the payloads pushed as
        # pending_approval at the gate-open emit site are remembered per room, so a
        # reconnecting client can receive the SAME frames it would have received live.
        # REPLACED at every gate-open (re-gated turns) and CLEARED at every gate
        # resolution (post-decision path, run_turn finally, reaper, cancel), so a
        # stale list can never be re-emitted. Accessor: held_approvals_for.
        self._held_approvals: dict[str, list[dict]] = {}
        self._decision_waiters: dict[str, asyncio.Future[dict[str, object] | None]] = {}
        # Reaper timeout (seconds): a gate held past this is abandoned (declined).
        self._reaper_timeout = REAPER_TIMEOUT_SECONDS
        # Output emitter sink (set via register_emitter); None until the host bridge wires it.
        self._emitter: Emitter | None = None

    # --------------------------------------------------------------------------- #
    # Output emitter wiring (HB1)
    # --------------------------------------------------------------------------- #
    def register_emitter(self, emitter: Emitter) -> None:
        """Wire the output sink used by graph nodes to push produced events to the transport.

        Called once by the host bridge bootstrap. Nodes read _DEPS["emitter"] live at call time, so this can
        run after __init__; runs started before registration simply emit nothing.
        """
        self._emitter = emitter
        set_emitter(emitter)

    def register_tools(self, tools: list[dict]) -> None:
        """Bind the engine tool schemas the LLM sees on subsequent passes.

        Mutates the SAME deps dict build_graph registered as the module-global
        _DEPS (llm_node reads _DEPS["tools"] live at call time), so this can run
        after __init__ -- the host server calls it during lifespan, once the
        engine session is alive. Turns started before registration simply bind
        the empty default (same live-read contract as register_emitter).
        """
        self._deps["tools"] = list(tools)

    # --------------------------------------------------------------------------- #
    # Primitive accessors (HostRunHandle resolves these through the dispatcher)
    # --------------------------------------------------------------------------- #
    def run_state_for(self, room_id: str) -> RunState:
        """Return the dispatcher-owned run state of one room."""
        return self._run_state.get(room_id, RunState.IDLE)

    def config_for(self, room_id: str) -> dict[str, object]:
        """Return the langgraph-compatible graph config for a room
        ({"configurable": {"thread_id": ...}}). Read-only accessor."""
        return self._configs[room_id]

    def control_for(self, room_id: str) -> RunControl:
        """Return the in-flight RunControl for a room (cancel case-(b) drain seam)."""
        return self._controls[room_id]

    def turn_seq_for(self, room_id: str) -> int:
        """Return the monotonic turn sequence for the in-flight run."""
        return self._turn_seqs.get(room_id, 0)

    def held_approvals_for(self, room_id: str) -> list[dict]:
        """Return a COPY of the held-approval payloads of a room's parked gate (H3).

        Empty for every room that is not PAUSED_AT_GATE (or was never gated). The
        dicts are the SAME payloads the gate-open emit site pushed as
        pending_approval, kept for the bridge's join/resume snapshot; copies are
        returned so a caller can never mutate the dispatcher's memory."""
        held = self._held_approvals.get(room_id)
        return [dict(entry) for entry in held] if held else []

    def _clear_held_approvals(self, room_id: str) -> None:
        """Drop a room's held-approval memory at gate resolution (H3). Idempotent."""
        self._held_approvals.pop(room_id, None)

    def book_for(self, room_id: str) -> TurnBookkeeping:
        """Return the turn bookkeeping for the run's turn."""
        return self._books[room_id]

    @property
    def graph(self) -> object:
        """Return the compiled turn graph."""
        return self._graph


    def _emit_gate(self, room_id: str, event_type: str, payload: dict | None = None) -> None:
        """Push a control-plane gate signal to the host (no-op before register_emitter).

        H2b: the gate_resolved call sites pass {"turn_seq": seq} so the bridge can push the
        room-wide HarnessState(state="gate_resolved") lifecycle frame. The gate CLOSE itself
        stays host-internal (registry.close_gate in the bridge emit arm); only the payload
        grows -- the emitter contract (room_id, event_type, payload dict) is unchanged."""
        if self._emitter is not None:
            self._emitter(room_id, event_type, dict(payload) if payload is not None else {})

    def _emit_harness_state(self, room_id: str, state: str, turn_seq: int) -> None:
        """Push one run-lifecycle harness_state frame through the emitter seam.

        H2a: no-op before register_emitter. The bridge maps the "harness_state" event
        type to a room-wide HarnessState wire frame (live-only, never persisted). The
        emit is GUARDED like the recursion hard stop's narration (HARD_STOP_TEXT site):
        a closed/unknown room must NOT crash the run whose lifecycle it reports on.
        """
        if self._emitter is None:
            return
        try:
            self._emitter(room_id, "harness_state", {"state": state, "turn_seq": turn_seq})
        except Exception:  # noqa: BLE001, S110  # a closed/unknown room must NOT crash the run
            pass

    def _emit_turn_failure(self, room_id: str, turn_seq: int, message: str) -> None:
        """Emit the COMPANION PAIR for ONE failed run (W-ERRFRAME): harness_state(failed)
        plus exactly ONE room-wide Error wire frame carrying the diagnostic message.

        OQ3 consistency rule (harness-state-rulings.md) + triage item 14 ruling (b):
        the Error frame and harness_state(failed) are companions for the SAME failure --
        harness_state(failed) is the room-wide lifecycle signal; the Error frame (internal
        event type "turn_error", mapped by the bridge to the frozen Error wire frame, which
        carries only {message}) is the machine-readable diagnostic carrier. Both are
        emitted TOGETHER, never one without the other, and NEVER twice for one failed run:
        every call site is a single terminal site that returns immediately after (paths 1-2)
        or sits behind the A5 not-IDLE guard (path 3), and every normal exit sets IDLE
        before returning -- so no run can reach two of these sites.

        ORDERING (documented contract; do not flip casually): harness_state(failed) FIRST,
        then the Error frame -- the lifecycle truth lands first, and the Error frame is the
        additive diagnostic that FOLLOWS it (BRIDGE_TEXT narration is additive too and is
        NOT replaced by this frame). No retry/backoff ships with this frame (item 14
        ruling: deferred).

        GUARDED like every lifecycle emit: both emissions swallow emitter exceptions (a
        closed/unknown room must NOT crash the failure reporting itself). The message is
        ASCII-sanitized here; call sites pass a fixed "turn failed: ..." format with no
        secrets and no stack traces (dynamic provider/exception text is coerced to ASCII
        with '?' replacements).
        """
        self._emit_harness_state(room_id, "failed", turn_seq)
        if self._emitter is None:
            return
        safe = message.encode("ascii", "replace").decode("ascii")
        try:
            self._emitter(room_id, "turn_error", {"message": safe})
        except Exception:  # noqa: BLE001, S110  # a closed/unknown room must NOT crash the failure report
            pass

    async def run_turn(self, room_id: str) -> None:
        """Run one turn for a room, then any turns queued while it was running.

        Single-invocation invariant via self._manager.begin_turn/end_turn: if the room is
        busy when called, the trigger is queued and this call returns (no drop). Otherwise
        the run holds the lock for the whole turn (including any interrupt/resume cycle),
        then loops to drain the queue. The lock is ALWAYS released in the finally even on
        failure or cancel, so a cancel from another coroutine observes the room released."""
        while True:
            if not self._manager.begin_turn(room_id):
                # Room busy: do NOT drop the trigger; queue it for when the lock frees.
                self._manager.enqueue_run_turn(room_id, room_id)
                # H2a (OQ4): a queued trigger is OBSERVABLE -- emit harness_state(queued).
                # turn_seq semantics: the seq is assigned by _run_until_complete (counter + 1)
                # when the queued run DRAINS, so this frame carries the seq the next drained
                # run WILL get (current counter + 1). Caveat: several triggers queued behind
                # the same running turn all predict that same seq; each drained run then
                # takes the next consecutive seq (clients pair frames by (turn_seq, state)).
                self._emit_harness_state(room_id, "queued", self._turn_seqs.get(room_id, 0) + 1)
                return
            try:
                state = self._fresh_state(room_id)
                await self._run_until_complete(room_id, state)
            finally:
                # Every exit (normal, drain, recursion error, exception) closes the gate so a stuck
                # gate cannot permanently block run_turn for this room (dispatch.py requires no gate).
                # H2b seq: the run that JUST ended got its seq in _run_until_complete BEFORE any
                # await, so at this point _turn_seqs[room_id] is that run's seq (abandoned/parked
                # crash exits included: the A5 reset does not touch _turn_seqs). Defensive 0 only
                # if the try failed before the run ever started (e.g. _fresh_state RoomNotFound).
                self._emit_gate(
                    room_id, "gate_resolved", {"turn_seq": self._turn_seqs.get(room_id, 0)}
                )
                # H3: every exit path closes the gate here too -- clear the held-approval
                # memory in lockstep so a stale list can never be snapshotted after the run.
                self._clear_held_approvals(room_id)
                self._manager.end_turn(room_id)
            token = self._manager.pop_queued_run_turn(room_id)
            if token is None:
                return

    async def _run_until_complete(self, room_id: str, initial_state: dict[str, object]) -> RunState:
        """Drive one turn through the compiled graph. Returns the dispatcher-owned run state."""
        # Per-turn initialization: unique thread_id (checkpoint isolation), bookkeeping, control.
        seq = self._turn_seqs.get(room_id, 0) + 1
        self._turn_seqs[room_id] = seq
        self._configs[room_id] = {"configurable": {"thread_id": f"room-{room_id}-turn-{seq}"}}
        self._books[room_id] = make_turn_bookkeeping(seq)
        control = RunControl()
        self._controls[room_id] = control
        self._run_state[room_id] = RunState.RUNNING
        # H2a "started": emitted HERE (not in run_turn's busy-guard branch) because the
        # run's turn_seq is assigned just above -- started/complete/failed of ONE run must
        # share the same turn_seq. run_turn reaches this line only after begin_turn
        # succeeded (busy-guard true branch), so this is temporally immediately after the
        # run starts and before any graph work.
        self._emit_harness_state(room_id, "started", seq)
        state: dict[str, object] | None = initial_state
        # W-ERRFRAME (failure path 3): the escapee's text, captured for the companion
        # Error frame's message; empty when no exception escapes (then every normal exit
        # has already set IDLE and the finally guard skips).
        failure_detail = ""
        try:
            while True:
                task = asyncio.create_task(
                    self._graph.ainvoke(state, config=self._configs[room_id], control=control)
                )
                try:
                    state = await task
                except GraphDrained:
                    # Cooperative drain (cancel case-b): run stops at a super-step boundary.
                    self._run_state[room_id] = RunState.IDLE
                    return
                except GraphRecursionError:
                    # Hard stop: max_iterations exceeded (request-lifecycle.md:502-504). Make the
                    # stop OBSERVABLE (E2E-U4): record the error, narrate ONE controlled closing
                    # line, then end the turn cleanly. The emit is GUARDED like llm_node's bridge
                    # (turn_graph.py): a closed/unknown room must not crash the hard stop itself.
                    logger.error("room %s: turn hit the recursion cap; hard stop", room_id)
                    try:
                        if self._emitter is not None:
                            self._emitter(room_id, "narration", {"text": HARD_STOP_TEXT})
                    except Exception:  # noqa: BLE001, S110  # a closed/unknown room must NOT crash the hard stop
                        pass
                    # H2a + W-ERRFRAME: the hard stop is a run FAILURE (OQ3 option (i) FULL);
                    # emit the companion pair (harness_state(failed) + ONE Error frame) with the
                    # SAME turn_seq as this run's started. Single terminal site: returns below.
                    self._emit_turn_failure(
                        room_id, seq, "turn failed: recursion cap exceeded (hard stop)"
                    )
                    self._run_state[room_id] = RunState.IDLE
                    return
                interrupts = state.get("__interrupt__") or []  # interrupt-HELD pattern (no raise)
                if not interrupts:
                    # H2a terminal frame at DISPATCHER level (NOT in publish -- publish cannot
                    # distinguish normal completion from cancel-rule-0 routing). Failed-vs-
                    # complete discrimination: a recorded TOP-LEVEL State error (DEF-3 shape
                    # {stage, message}; seeded {} at run start, written by llm_node /
                    # apply_dm_decision on provider failure) means the run FAILED even though
                    # the graph exited normally -- emit "failed" INSTEAD of "complete".
                    # W-ERRFRAME (failure path 1): the failed branch emits the companion pair
                    # (harness_state(failed) + ONE Error frame, recorded stage/message); the
                    # complete branch is unchanged. Single terminal site: returns below.
                    recorded_error = state.get("error") if isinstance(state, dict) else None
                    if isinstance(recorded_error, dict) and recorded_error:
                        stage = str(recorded_error.get("stage") or "unknown")
                        detail = str(recorded_error.get("message") or "unknown error")
                        self._emit_turn_failure(
                            room_id, seq, f"turn failed: {stage}: {detail}"
                        )
                    else:
                        self._emit_harness_state(room_id, "complete", seq)
                    self._run_state[room_id] = RunState.IDLE
                    return  # published / done
                # Gate open: the DM must decide. Emit one pending_approval per held approval so the DM sees the
                # request promptly, before we park and wait for the decision (interrupt stays HELD).
                # H3: the payloads are built ONCE and remembered per room while parked
                # (_held_approvals) for the join/resume snapshot (held_approvals_for);
                # each gate-open REPLACES the room's list (a re-gated turn's previous
                # gate was already cleared at its gate_resolved emit sites). The live
                # emission below keeps the EXACT H2b payload shape and order; dict(entry)
                # keeps the stored copy from aliasing what the emitter received.
                held: list[dict] = []
                for _intr in interrupts:
                    payload = getattr(_intr, "value", _intr)
                    approvals = payload.get("approvals") if isinstance(payload, dict) else None
                    if approvals:
                        for approval in approvals:
                            held.append(
                                {
                                    "approval_id": approval.get("approval_id"),
                                    "tool": approval.get("tool"),
                                    "summary": approval.get("summary"),
                                }
                            )
                self._held_approvals[room_id] = held
                if self._emitter is not None:
                    for entry in held:
                        self._emitter(room_id, "pending_approval", dict(entry))
                # Gate open: interrupt is HELD; park and wait for the DM decision (reaped on timeout).
                self._run_state[room_id] = RunState.PAUSED_AT_GATE
                decision = await self._wait_for_decision(room_id)
                # The pause is resolved (DM approval, cancel, or reaper auto-decline). Close the gate
                # BEFORE resuming so a following run_turn routes instead of being rejected.
                # H2b: the gate_resolved payload carries the parked run's seq (the loop-local `seq`,
                # same value the started frame carries) for the bridge's lifecycle fan-out.
                self._emit_gate(room_id, "gate_resolved", {"turn_seq": seq})
                # H3: the gate is resolved (DM decision, reaper decline, or cancel
                # decline) -- drop the held-approval memory NOW so a join/resume
                # snapshot can never re-emit stale approvals.
                self._clear_held_approvals(room_id)
                # The decision just resolved: the run is RESUMING and is RUNNING again. Without
                # this reset run_state stays stale at PAUSED_AT_GATE for the whole resumed run,
                # which makes _on_steer wrongly refuse steers and handle_cancel take the wrong
                # (mark_canceled instead of drain) branch.
                self._run_state[room_id] = RunState.RUNNING
                await self._graph.aupdate_state(
                    self._configs[room_id],
                    {"__interrupt__": True, "dm_decision": decision},
                    as_node="await_dm_decision",
                )
                state = None
                # Loop resumes: ainvoke(None, config, control=control) continues at apply_dm_decision.

        except BaseException as exc:  # capture the escapee's text for the failure report, then RE-RAISE
            failure_detail = str(exc)
            raise
        finally:
            # A5 (triage item 13): abnormal-exit run_state guard. Every NORMAL exit
            # inside the loop sets IDLE before returning; the ONLY way to leave this
            # frame with a non-IDLE state is an exception escaping the loop (e.g.
            # _wait_for_decision or aupdate_state raising, or a non-drain/non-recursion
            # error from ainvoke), which would strand _run_state at PAUSED_AT_GATE or
            # RUNNING -- the stale-state failure the resume comment describes
            # (handle_cancel takes the wrong branch on a dead run). This cannot touch a
            # parked run: parking is an AWAIT inside the loop (the frame has not exited),
            # so a parked run keeps PAUSED_AT_GATE while the gate is open. Gate closing
            # stays in run_turn's finally (this fixes the STATE only, no double-close).
            if self._run_state.get(room_id) is not RunState.IDLE:
                # H2a "failed" + W-ERRFRAME (exception path, OQ3 option (i)): an exception
                # escaping the gate loop is a run failure; emit the companion pair
                # (harness_state(failed) + ONE Error frame carrying the escapee's text)
                # BEFORE the IDLE reset. _emit_turn_failure is guarded and cannot raise, so
                # A5's reset guard stays intact. Every NORMAL exit (complete, recorded-error
                # failed, recursion-cap failed, drain) sets IDLE before returning, so this
                # cannot double-emit for those paths (no run reaches BOTH a terminal-path
                # failed pair AND this guard: the terminal paths return only after IDLE).
                detail = failure_detail or "unexpected dispatcher failure"
                self._emit_turn_failure(
                    room_id, self._turn_seqs.get(room_id, 0), f"turn failed: {detail}"
                )
                self._run_state[room_id] = RunState.IDLE

    # DM-relevant event kinds for the recent_events seed (grounded in the
    # record_event/_append_event call sites of room_session.py and host_bridge.py).
    _RECENT_EVENT_KINDS = frozenset(
        {"dm_tool_result", "narration", "chat_appended", "phase_transition", "turn_complete"}
    )

    def _recent_events_seed(self, room_id: str) -> list[dict[str, object]]:
        """Seed recent_events from the event-log tail (last 20 DM-relevant entries).
        Mirrors the assemble_context trim. Never crash: degrades to [].
        """
        try:
            events = self._manager.replay_events(room_id)
            return [
                {"seq": ev.seq, "kind": ev.kind, "payload": ev.payload}
                for ev in events
                if ev.kind in self._RECENT_EVENT_KINDS
            ][-20:]
        except Exception:  # noqa: BLE001, S110  # seed must never crash the run
            return []

    def _fresh_state(self, room_id: str) -> dict[str, object]:
        """Seed one turn's initial graph state from the room machine + flushed round lines."""
        session = self._manager.get_room(room_id)
        # B5-U1: fold a pending DM steer (if any) into this run's dm_instruction.
        # Read-and-clear: the steer reaches the LLM as the instruction of exactly ONE
        # run (it also stays a recent_chat buffer line -- both deliveries intended).
        pending_steer = self._manager.take_pending_steer(room_id)
        return {
            "room_id": room_id,
            "phase": session.phase.value,
            "session_id": session.session_id,
            "world_id": session.world_id,
            "turn_actor": None,
            "objective": "",
            "context": {},
            "last_response": {},
            "response_tools": [],
            "tool_results": [],
            "pending_approvals": [],
            "narration": [],
            "roster": [],
            "encounter": None,
            "recent_chat": self._manager.flush_buffer(room_id),
            "recent_events": self._recent_events_seed(room_id),
            "dm_instruction": pending_steer if pending_steer is not None else "",
            "dm_decision": None,
            "done": False,
            "__canceled__": False,
            "turn_count": 0,
            "incremental_summary": "",
            # Run-level lifecycle error record, cleared at run start (request-lifecycle.md:293).
            "error": {},
        }

    def set_room_decision(self, room_id: str, decision: dict[str, object]) -> None:
        """Resolve a held DM decision (host-design.md section 3.6). No-op if no gate is open."""
        waiter = self._decision_waiters.get(room_id)
        if waiter is not None and not waiter.done():
            waiter.set_result(decision)
            self._decision_waiters.pop(room_id, None)

    async def _wait_for_decision(self, room_id: str) -> dict[str, object]:
        """Park the turn at a gate; resolve via the DM decision or a reaper auto-decline."""
        loop = asyncio.get_event_loop()
        future = loop.create_future()
        self._decision_waiters[room_id] = future
        try:
            return await asyncio.wait_for(future, timeout=self._reaper_timeout)
        except TimeoutError:
            # Reaper (host-design.md section 3.7): DM too slow; auto-decline so a dead turn
            # cannot hold the room lock open forever.
            # H2b: the reaper firing is an observable lifecycle fact -- emit harness_state(reaped)
            # with the parked run's seq BEFORE returning the auto-decline (the guarded emitter
            # helper cannot raise, so the reaper path can never be poisoned by a dead room).
            # H4: the reaper's lifecycle fact (harness_state(reaped), kept from H2b) is
            # followed by the narrated closing line the spec promises (request-lifecycle.md
            # section 12), emitted as a NORMAL narrator-line event through the SAME seam the
            # recursion hard stop's narration uses, guarded the same way: a closed/unknown
            # room must NOT crash the reaper path.
            self._emit_harness_state(room_id, "reaped", self._turn_seqs.get(room_id, 0))
            # H3: the reaper RESOLVES the gate (auto-decline); drop the held-approval
            # memory so a join/resume snapshot never re-emits approvals of a dead gate.
            self._clear_held_approvals(room_id)
            try:
                if self._emitter is not None:
                    self._emitter(room_id, "narration", {"text": REAPER_NARRATION_TEXT})
            except Exception:  # noqa: BLE001, S110  # a closed/unknown room must NOT crash the reaper
                pass
            return {"action": "decline", "approval_id": None}
        finally:
            self._decision_waiters.pop(room_id, None)

    async def on_cancel(self, room_id: str) -> object:
        """Cancel one room's in-flight turn via HostRunHandle + handle_cancel."""
        # Ensure bookkeeping/seq exist defensively (set by _run_until_complete for a live run).
        self._turn_seqs.setdefault(room_id, 0)
        self._books.setdefault(room_id, make_turn_bookkeeping(self._turn_seqs[room_id]))
        handle = HostRunHandle(self, room_id)
        # Run the cancel FIRST: it writes __canceled__ (case-a) / drains (case-b) and releases
        # the lock. Only after does resolving the parked waiter resume the loop with the marker
        # already present in the checkpoint. self._manager is passed explicitly so handle_cancel
        # releases the lock on the SAME manager run_turn acquired it on (W1 RISK 1).
        outcome = await handle_cancel(room_id, handle, self._manager)
        # H2b: a SUCCESSFUL (non-IDLE) cancel is an observable lifecycle fact -- emit
        # harness_state(canceled) with the CANCELED run's seq, BEFORE the parked waiter is
        # resolved so the canceled frame precedes any frame of the rule-0 resumed run.
        # IDLE cancels emit NOTHING here: there is no run to label, and the bridge acks
        # them sender-scoped (Error, OQ4 ruling) in the _on_cancel handler instead.
        # The mark_canceled / rule-0 mechanics in cancel.py are untouched.
        if outcome.case is not RunState.IDLE:
            self._emit_harness_state(room_id, "canceled", self._turn_seqs.get(room_id, 0))
        future = self._decision_waiters.get(room_id)
        if future is not None and not future.done():
            future.set_result({"action": "decline", "approval_id": None})
        # H3: a cancel RESOLVES the gate (the decline above wakes the parked run, and
        # case-a abandons its checkpoint); clear the held-approval memory here so a
        # join/resume snapshot can never re-emit approvals of a canceled gate -- even
        # before the parked coroutine resumes and reaches its own clear site.
        self._clear_held_approvals(room_id)
        return outcome

__all__ = ["HarnessDispatcher"]

