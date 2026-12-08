# Cancel Flow Design (Unit 5) - Mid-turn abort + gated-only rollback

**Status:** DONE. Unit 5 merged at `cf8a7ca`; host wiring (Unit 6 / H2) also merged at `cf8a7ca`.
**Scope:** Unit 5 = cancel orchestration primitives + cancel handler + harness-side non-replayable bookkeeping. Full wiring into the host dispatcher is done (Unit 6 / H2, `dispatcher.on_cancel` -> `handle_cancel`; see section 10).

This doc reconciles three inputs:
- The corrected design docs (harness.md, request-lifecycle.md, langgraph-design.md) - all mark CANCEL DONE (Unit 5, `cf8a7ca`); this doc describes the implemented behavior.
- Adversarial review (/tmp/dnt_u5_cancel_adversarial_review.md) - docs consistent; the previously-blocked items are resolved: the host layer now exists (Unit 6 / H2) and case-(b) abort is implemented via cooperative drain + Task.cancel fallback.
- Graph-abort research (/tmp/dnt_u5_graph_abort_research.md) - experiment-backed: Task.cancel() is checkpoint-safe (integrity ok, clean resumable boundary); RunControl cooperative drain is the native clean-stop mechanism; interrupt-resume-to-cancel works at gate boundaries.

The adversarial review of this design (see /tmp/dnt_u5_design_adversarial_review.md) closed these gaps in this revision: G1/G2 case-selection single-point-of-failure and idle state -> dispatcher-owned `run_state()` enum (RUNNING/PAUSED_AT_GATE/IDLE); G3/G4 dead primitive + no-op signature -> fold into one `mark_canceled` action; G5 turn-seq/event-seq mapping -> clarified cancel bookkeeping is DISTINCT from wire replay (does not map to event seqs); G6 scope/eviction -> per-room set + eviction policy; G7 reaper precedence -> mark-aborted-before-release + terminal marker (defense-in-depth); G8 done=False terminal marker -> terminal marker added to abandoned checkpoint AND U5-4 routes should_continue __canceled__->END so the marker is functional; G9/G10 host seams -> documented known test gaps; G11 sync-worker guard -> carried into design; G12 unused thread_id -> removed from contract.

## 1. Why Unit 5 exists

The harness loop (Unit 4) adjudicates a round and gates gated tool calls on DM approval via LangGraph Interrupts. The DM's only mid-turn lever besides resolving a pre-commit gate is CANCEL. `backend/wire/dispatch.py` routes `cancel` to `DispatchAction.CANCEL` (DM-only); the host dispatcher (`backend/harness/dispatcher.py`, Unit 6 / H2) now consumes it and aborts the graph + releases the per-room lock. Unit 5 implements the cancel behavior the docs describe (abort + gated rollback), in the primitives and handler below; the host wiring is in Unit 6.

## 2. Two cases - structurally distinct, must not be conflated

The docs use identical language ("aborts the graph") for two cases that require different mechanisms. Conflating them (e.g. resume-with-decline) is safe for case (a) but WRONG for case (b). Three states exist (not two) - the dispatcher owns all three:

- **Case (a) - gate-pause cancel (PAUSED_AT_GATE).** The graph is PAUSED at `await_dm_decision` (interrupt held); no `ainvoke` is running. "Aborting" = set a terminal marker in the abandoned checkpoint and do NOT resume (no `apply_dm_decision`). Fully handled by LangGraph's interrupt model. Implementable now, no abort API needed.
- **Case (b) - running-graph cancel (RUNNING).** The graph is ACTIVELY RUNNING (`llm_node`/`execute_tools` executing via an in-flight `ainvoke`). Must forcibly stop the run. LangGraph has no native hard-abort; the safe mechanisms are: RunControl cooperative drain (primary), Task.cancel() (emergency fallback, verified checkpoint-safe).
- **IDLE - no active run.** A `cancel` can arrive between turns (lock free, no `ainvoke`). Nothing to abort - no-op + wire error.

Case selection is NOT a single boolean (adversarial G1/R1). The dispatcher owns `run_state()` and answers it from its own run-phase tracking (ainvoke in-flight = RUNNING; ainvoke returned-and-caught-GraphInterrupt = PAUSED_AT_GATE; no ainvoke = IDLE). The handler dispatches on the enum, so misclassification cannot silently pick the wrong primitive.

## 3. Run handle abstraction

The cancel handler needs a live reference to the in-flight run to act on. This is the "run handle" - an abstract object the host dispatcher provides. It captures all three states behind one interface so the handler does not care which applies:

    class RunState (enum): RUNNING | PAUSED_AT_GATE | IDLE

    class RunHandle (contract, provided by dispatcher):
        run_state() -> RunState          # dispatcher owns this (its run-phase tracking)
        request_cancel(control)          # case (b) RUNNING: cooperative drain via RunControl
        hard_cancel(task)                # case (b) RUNNING: emergency Task.cancel fallback
        mark_canceled(config)            # case (a) PAUSED_AT_GATE: terminal marker in abandoned checkpoint

The dispatcher owns a real RunHandle (wraps `ainvoke`/`RunControl`/checkpoint config). Unit 5 does NOT build the dispatcher; it defines this contract and tests the handler against a stubbed RunHandle. (thread_id() removed from the contract - never used by the handler.)

## 4. Graph-abort primitives - `backend/harness/abort.py`

Stdlib + langgraph only. Two functions, each testable in isolation against a compiled graph.

- **request_drain(control) -> None.** Request a cooperative drain: `control.request_drain("cancel")`. The current node runs to completion; the run stops cleanly at the next super-step boundary; `GraphDrained` is raised. Checkpoint intact, resumable via `ainvoke(None, config)`. No mid-node work lost. This is PATH B (the native clean-stop mechanism). Primary path for case (b).
- **mark_canceled(graph, config) -> None.** Case (a): set a terminal marker in the abandoned checkpoint via `graph.aupdate_state(config, {"__canceled__": True})`, then do NOT resume. The marker stops any future resume cleanly ONLY because U5-4 adds routing so should_continue reads __canceled__ and routes to publish (-> END); without that routing change the marker is inert (adversarial G8). This closes G8/G7 defense-in-depth without relying solely on the external is_aborted marker.

Verified facts grounding this section (from /tmp/dnt_u5_graph_abort_research.md):
- Task.cancel() mid-node leaves a clean resumable boundary checkpoint; integrity_check == ok in all variants (sync + async nodes). No torn checkpoint at node boundaries (LangGraph persists only at super-step boundaries). The earlier "Connection closed"/"disk I/O error" fears were harness bugs (reading through the wrong API / opening a competing live sqlite connection while the run holds the WAL), not cancellation effects.
- RunControl.request_drain(reason=...) exists in langgraph 1.2.24 (langgraph/runtime.py); GraphDrained raised at each boundary when drain requested (langgraph/errors.py). Invoke with `control=RunControl()`.

## 5. Non-replayable bookkeeping - `backend/harness/turn_bookkeeping.py`

Harness-side set of aborted turn seqs. This is DISTINCT from the wire replay path (`EventStore.replay` via `RoomSessionManager.replay_events`, which replays committed wire state events by seq for frontend reconnect) - do NOT conflate them (adversarial G5). Wire replay has no "turn" concept and does not map to cancel bookkeeping; it correctly replays the canceled turn's COMMITTED notify-tier events (they stay committed per harness.md section 8).

"Non-replayable" means the HARNESS will not resume or re-run the canceled turn - checked via `is_aborted(seq)` by the dispatcher's gate loop and the reaper (adversarial G7, closed by marking aborted BEFORE any resume path can act, plus the terminal marker in section 4). It does NOT mean wire replay drops the turn's events.

- A per-room set `aborted_turn_seqs: set[int]`, keyed to the turn's seq. Per-room scope lines up with the per-room seq space of the event store (`EventStore` assigns seqs per room) (adversarial G6, committed).
- Eviction policy: `clear_completed(seq)` when the turn completes successfully (done via publish); oldest-first removal at a bounded size (e.g. 1024) so the set does not grow unbounded across hundreds of canceled turns (adversarial G6, closed).
- `mark_aborted(seq)` / `is_aborted(seq)` / `clear_completed(seq)`.

Why a seq key: one `run_turn` = one round = one turn seq. Each turn seeds a fresh LangGraph State (fresh_state, request-lifecycle.md section 7). The canceled turn's seq is marked aborted; the re-run gets a new seq. The buffer is NOT restored on cancel (v1 limitation): it was already flushed into the canceled run's `recent_chat` at run start and cancel has no restore path, so the re-run sees only chat lines typed after the canceled run started.

## 6. Lock release on cancel - no deadlock

request-lifecycle.md section 5: the lock is held across the ENTIRE run (including the interrupt/resume cycle) and released only in `finally` after the run streams. On a mid-turn cancel, `run_until_complete` never returns cleanly (the graph is aborted), so that `finally` is not reached - the room would stay locked forever (dead single-invocation invariant).

Resolution: the cancel handler EXPLICITLY releases the lock via `room_session.end_turn(room_id)` (release lock + clear thinking; idempotent per room_session.py line 127-132). This is the cancel-path lock release, distinct from the run-completion release. Tested directly on RoomSessionManager.

Thread caveat (adversarial gap 9): `room_lock` is a threading.Lock; the harness runs in an async event loop. Cancel is issued from a different coroutine than the one running the graph. `release()` is correct across threads/coroutines; the handler calls it unconditionally on cancel. Documented, not further actioned (material only once the host exists).

## 7. Cancel handler - `backend/harness/cancel.py`

The decision tree. Given a room_id and a RunHandle (stubbed in tests), it:

    def handle_cancel(room_id, run_handle) -> CancelOutcome:
        state = run_handle.run_state()          # dispatcher owns this; not a single boolean
        if state == RunState.IDLE:
            # No active run - nothing to abort. Emit wire error "no active turn".
            return CancelOutcome(case="idle", lock_released=False, aborted=False)
        if state == RunState.PAUSED_AT_GATE:
            # Case (a): set terminal marker in the abandoned checkpoint (defense-in-depth), then do NOT resume.
            run_handle.mark_canceled(config)    # aupdate_state({"__canceled__": True}); no apply_dm_decision
        else:  # RUNNING
            # Case (b): cooperative drain (primary). If GraphDrained does not stop the run, escalate to hard_cancel.
            run_handle.request_cancel(control)
            # escalation: if the run did not stop on GraphDrained, run_handle.hard_cancel(task)
        # Common post-cancel actions (after any case):
        turn_bookkeeping.mark_aborted(turn_seq)  # non-replayable - BEFORE release/resume so reaper can't resurrect
        room_session.end_turn(room_id)           # release lock + clear thinking (no deadlock)
        # Buffer is NOT restored - it was flushed into this run's context at run start; cancel has no restore path (v1 limitation).
        return CancelOutcome(case=state, lock_released=True, aborted=True)

CancelOutcome carries: case (idle|PAUSED_AT_GATE|RUNNING), lock_released: bool, aborted: bool. The handler does NOT touch the engine (engine cannot undo committed events; notify-tier changes stay committed per harness.md section 8, retraction deferred to v2).

Escalation note (adversarial G10): the design reserves hard_cancel as an emergency fallback when cooperative drain fails to stop a genuinely hung node. The real dispatcher implements "if GraphDrained did not stop it, escalate to Task.cancel" - a documented host seam (adversarial G9/G10 note the complete drain-and-stop cycle is verified by the dispatcher, not U5-2).

Sync-worker guard (adversarial G11): if llm_node/execute_tools run synchronously and long-running, hard_cancel's Task.cancel() does not stop the worker thread promptly - it keeps running until completion and its return value is discarded. Guard those nodes' post-cancel side effects: do NOT double-append narration/tool_results and do NOT re-emit tool results for an abandoned sync worker (LangGraph persists checkpoints only at super-step boundaries, so a discarded node output is not checkpointed anyway).

## 8. Cancel + re-run (v1 limitation: buffer NOT restored)

On cancel the per-room turn BUFFER is NOT restored (request-lifecycle.md section 3.3; v1 limitation). The buffer was already flushed into the canceled run's `recent_chat` at run start (`dispatcher._fresh_state` seeds from `manager.flush_buffer(room_id)`, and the buffer flush clears it), and cancel has no restore path - a re-triggered run sees only chat lines typed after the canceled run started, NOT the canceled round. The canceled turn's gated results were held in interrupt (never committed) and are discarded automatically; fresh_state on the re-run does not inherit them. The canceled turn is excluded from harness resume/replay by its aborted seq.

## 9. Reaper vs cancel precedence (adversarial G7/G8 closed)

The reaper auto-declines a hung interrupt; cancel during a gate-pause targets the same paused interrupt. Precedence is closed by TWO independent mechanisms:
1. **Ordering:** the handler marks aborted BEFORE releasing/resuming, and the dispatcher/reaper check `is_aborted(seq)` before any resume - so a canceled turn cannot be reaped (auto-declined + resumed).
2. **Terminal marker:** the abandoned checkpoint carries `__canceled__` (section 4), so even a stray resume that misses the external marker stops cleanly at END (should_continue routes __canceled__ -> END) instead of continuing the loop nondeterministically.

Together these close adversarial gap 5 (an abandoned checkpoint with done=False must not be resumed later by any path).

## 10. Integration with the dispatcher (DONE - Unit 6 / H2, `cf8a7ca`)

request-lifecycle.md section 5 specifies the dispatcher: `acquire_lock -> fresh_state -> run_until_complete -> release_lock`, plus resume/reaper. This now exists in `backend/harness/dispatcher.py` (`HarnessDispatcher`). Cancel is fully wired: `dispatcher.on_cancel(room_id, run_handle)` calls `cancel.handle_cancel(room_id, run_handle)` (section 7), owns the real run handle + the GraphDrained catch/resume loop, and releases the lock in `finally`. Unit 5 provides the handler + primitives; Unit 6 provides the host wiring.

    dispatcher.on_cancel(room_id, run_handle):
        outcome = cancel.handle_cancel(room_id, run_handle)   # section 7
        # the dispatcher owns the real run handle + the GraphDrained catch/resume loop; unit 5 provides the handler + primitives

Known host seams (adversarial G9/G10), now implemented and verified by the dispatcher: the `ainvoke` GraphDrained catch/resume; the reaper's `is_aborted` check; the hard_cancel escalation when drain fails.

## 11. What Unit 5 implements (all merged, `cf8a7ca`)

IMPLEMENTS:
- `turn_bookkeeping.py` - aborted-turn set (per-room) + eviction (U5-1).
- `abort.py` - request_drain / mark_canceled (U5-2), tested against a compiled graph.
- `cancel.py` - handle_cancel decision tree + CancelOutcome, tested with a stubbed RunHandle + RoomSessionManager (U5-3).
- `turn_graph.py` routing (U5-4) - add `__canceled__: bool` to State (replace reducer) and short-circuit `should_continue` (`if state.get("__canceled__"): return "publish"`) so the terminal marker set by mark_canceled actually stops a stray resume cleanly at END. This is the focused, additive change that makes the section-4 terminal marker functional (adversarial G8, closed).

Host wiring (Unit 6 / H2, `cf8a7ca`, no longer a block):
- Full dispatcher wiring (`HarnessDispatcher.run_until_complete` / resume / reaper), case-(b) real run handle (drain + Task.cancel fallback), fresh_state re-seed anchor.

## 12. Verification plan

- Unit tests per module (stdlib + langgraph only; standalone units import no engine/game logic).
- abort.py: drive a 3-node StateGraph with AsyncSqliteSaver, request drain mid-run, assert clean stop + checkpoint remains resumable (integrity ok) - reproduces the research experiment in the test suite. mark_canceled: assert the abandoned checkpoint carries __canceled__.
- turn_graph.py (U5-4): assert should_continue routes a state with __canceled__=True to "publish" (-> END); add unit tests for the new State field and routing short-circuit.
- cancel.py: stubbed RunHandle for each of the three states (IDLE/PAUSED_AT_GATE/RUNNING); assert lock released, aborted marked, engine untouched, correct CancelOutcome per state. (The cancel handler does not touch the turn buffer - it is flushed at run start and NOT restored on cancel; section 8.)
- turn_bookkeeping.py: mark/is_aborted/clear_completed semantics + bounded eviction + replay-distinction assertion (does not touch the wire replay path).
- Full suite green; ruff clean; ASCII sweep (grep -qP '[^\x00-\xFF]').

## 13. Decomposition (localdev)

- U5-1 - turn_bookkeeping.py (per-room aborted-turn set keyed to seq + eviction).
- U5-2 - abort.py (graph-abort primitives: request_drain, mark_canceled).
- U5-3 - cancel.py (handle_cancel decision tree + CancelOutcome), stubbed run handle.
- U5-4 - turn_graph.py __canceled__ routing (add State field + should_continue short-circuit) making the terminal marker functional.
Each unit: small-model implement -> independent adversarial review -> commit with co-author trailer.
