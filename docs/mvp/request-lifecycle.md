# Request Lifecycle - Dungeons & Talkies (Harness)

> Status: IN DESIGN
> Date: 2025-09-17
> Companion to [harness.md](harness.md), [langgraph-design.md](langgraph-design.md),
> [prompt-strategy.md](prompt-strategy.md), and [tool-contract.md](tool-contract.md).
>
> This doc closes a gap in the harness design: harness.md describes the event loop,
> the turn BUFFER, and the wire contract in separate sections; langgraph-design.md
> describes the graph topology. None of them traces ONE request end-to-end, from the
> moment it hits the backend to the moment its narration is published. This doc does
> that. It is the "what happens when a request hits the backend" spec.

## 1. Goal

Define, precisely and as one flow, what happens when a request arrives at the backend
and how it is handled. A "request" is one inbound wire message (harness.md section 13)
carrying a `type` field and a `room_id`. Four request types reach the harness:

- `chat`     - player text. Attributed to a room member. It is APPENDED to the per-room
  turn BUFFER, not a turn. Player lines accumulate until the DM runs a turn.
- `run_turn` - DM trigger. Flushes the per-room turn BUFFER into ONE turn: every buffered
  player line for the round is adjudicated together. This is the ONLY thing that starts a
  turn. (Post-MVP: a System One advisor may advise the DM WHEN to issue it; the DM still
  issues it. See section 16.)
- `steer`    - DM-only text. Either a context steer or a decision on a pending approval.
- `approval` - DM decision (approve / decline / edit) on a pending gated tool.

Room-lifecycle messages (`room.create`, `room.join`, `room.leave`) are handled by the
backend room machine (harness.md section 4) and do NOT enter the harness. They only
move `phase` (OPEN -> ACTIVE -> CLOSED) and, on room.join, trigger a `history` snapshot.
They are the boundary of this doc, not part of it.

`session_start` is a room-lifecycle-family message (DM-only) handled by the backend:
it calls engine `session.create`, binds `session_id` into the room record, and flips the
room OPEN -> ACTIVE. Like `room.*`, it does NOT enter the harness. Kickoff events are
appended to the room's EventStore log and replayed to rebuild room state at restart
(session-kickoff.md D3). See [session-kickoff.md](session-kickoff.md).

## 2. Architecture boundary (read this first)

    Frontend (dumb pipe)
        |  WebSocket / SSE  (wire contract, harness.md section 13)
        v
    BACKEND  =  room machine  +  harness intake  +  harness graph  +  MCP client
        |  MCP over stdio  (engine runs as a subprocess; backend never imports it)
        v
    ENGINE (MCP server)  =  16 tools  +  state machine  +  persistence  +  event log

- The harness lives INSIDE the backend, on top of the room state machine, as a distinct
  module (CONTINUATION_PROMPT.md). It talks to the engine ONLY over MCP. It never imports
  engine code and never keeps its own copy of game state.
- LangGraph State is a transient per-run cache (langgraph-design.md section 3). It is a
  snapshot assembled at run start and refreshed each turn; it is NOT a checkpointed source
  of truth and never reconstructs the chronicle after a restart.
- One room at a time. v1 serves exactly one room in a controlled test setting.

## 3. The three entry points at the backend boundary

The backend receives a framed wire message (single JSON object with `type` + `room_id`).
It routes by `type`:

    type == "chat"     -> intake_chat()    -> append to turn buffer (NOT a turn)
    type == "run_turn" -> intake_run_turn()-> flush buffer into ONE turn (the trigger)
    type == "steer"    -> intake_steer()   -> context steer OR gate decision
    type == "approval" -> intake_approval()-> resume_gate(room_id, decision)
    type == "room.*"   -> room machine     -> NOT part of the harness (boundary only)

### 3.1 intake_chat (player text)

1. Backend maps the connection to its registered identity (harness.md section 3, 13).
2. Backend looks up the room membership map: identity -> character_id (or "pending").
3. Backend builds a turn_request: {role: "player", text, ts, turn_actor: {identity,
   character_id}}. If the identity has no character yet (pending), character_id is null
   and the roster/Hp context for the eventual turn is still correct because roster is
   engine-derived (assemble_context), not state-derived.
4. Backend APPENDS the turn_request to the per-room turn BUFFER. This is NOT a turn and
   does NOT start the graph. The buffer is backend-owned (harness.md section 6).
5. "DM is thinking" is NOT set by chat (section 6). The table keeps chatting; lines
   simply accumulate.

Attribution is a BACKEND responsibility (harness.md section 6), not the graph's. The
turn_actor is carried into the graph State so context ("X says ...", roster Hp) is
correct per turn. A `chat` message never invokes the LLM on its own.

### 3.2 intake_steer (DM-only text)

The backend decides the steer's effect AT RECEIPT (harness.md section 9), based on
whether a gate is currently open:

- Gate OPEN (an interrupt is active, pending_approvals non-empty): the steer is consumed
  as a DECISION on the pending approval. It is NOT folded into context.
    - veto intent  -> decline the pending gated tool.
    - edit intent  -> re-run the tool with the steer text as the edit instruction.
  This is delivered as a resume signal (same path as `approval`, section 3.4). The
  distinction between a steer-as-decision and an approval is internal to the backend;
  the graph sees a decision payload.
- Gate CLOSED: the steer is a CONTEXT steer. Backend folds it into `dm_instruction`
  (overwrite reducer) and enqueues it as a turn_request tagged {role: "dm_steer"}.
  Last steer wins. It is invisible to players and NOT logged as a game event.

### 3.3 intake_run_turn (DM trigger)

1. Backend validates the room is ACTIVE (a session was started): a non-ACTIVE room is
   refused with a wire `error` ("session not started") and no run is scheduled.
2. Backend reads the per-room turn BUFFER. If it is empty, the run is a no-op turn:
   the graph runs once with an empty buffer and the LLM emits only narration (there is
   nothing to adjudicate). This is harmless and keeps the model uniform.
3. Backend FLUSHES the buffer: the accumulated player lines become the round's input and
   the buffer is cleared. The flushed lines are seeded into State as `recent_chat` for
   this turn (section 7) so assemble_context sees every buffered action of the round.
4. Backend hands the run to the dispatcher (section 5). The lock is acquired here, not at
   chat time. "DM is thinking" is set (section 6).

The buffer flush is the boundary between "the table is talking" and "the turn is running."
One `run_turn` = one round = every buffered line adjudicated together (turn granularity,
section 16). The DM decides when to flush (buffer scope, section 16); for v1 this is
purely DM-driven with no time/size cap.

Cancel (mid-turn): the DM's only mid-turn lever besides resolving a pre-commit gate is
CANCEL. CANCEL is NOT a resume and NOT a new buffered turn: it ABORTS the graph and
releases the per-room lock, rolling back every GATED state change the LLM attempted (held in
interrupt, so never committed) while notify-tier changes stay committed per harness.md section
8 (retraction of notify-tier changes is deferred to v2); a re-trigger reprocesses from the last stable state (the buffered round is NOT restored - see below). Cancel during a gate-pause (section 8) aborts everything,
including the pending gate resolution (no resume). The buffer is NOT restored on cancel (v1 limitation): the buffer was already flushed into the
canceled run's `recent_chat` context at run start and cancel has no restore path, so a re-run
sees only chat lines typed after the canceled run started. A canceled turn is NOT replayable/redriven: the ENGINE event log carries
only per-mutation state events; the "aborted" marker of a canceled turn is HARNESS-SIDE
bookkeeping (tracked in harness memory keyed to the turn's seq). Deterministic replay
excludes canceled turns by that harness-side seq.

Rollback mechanism (gated-only): see section 7 (fresh_state / Cancel rollback) for the
harness-side bookkeeping and aborted-turn handling.

### 3.4 intake_approval (DM decision on a pending gate)

1. The backend validates that a gate is open for this room (an interrupt is active).
   If no gate is open, the approval is a no-op / error (emitted to the DM as a wire
   `error`; the graph is not touched).
2. The backend routes the decision to the graph as a RESUME SIGNAL carrying
   {approval_id, decision: approve|decline|edit, edits?}.
3. The harness resumes the paused run at apply_dm_decision (langgraph-design.md section
   4.6). The run is NOT a new invocation; it resumes the same checkpointed State.

A resume is NOT enqueued and is NOT a new buffered turn: it continues the run
that is already in progress.

### 3.5 intake_dm_tool_call (DM direct tool calls, between-turns only)

The DM may issue tool calls DIRECTLY, but ONLY when the graph is IDLE (between turns).
The DM is the authority: it commits a tool call DIRECTLY with no self-gate (the
pre-commit gate is one-directional - only the LLM's consequential calls are gated).
Players still CANNOT call tools; only the LLM (delegated) and the DM (authority) may
issue tool calls.

A `dm_tool_call` is the new wire message type `dm_tool_call`, carrying the tool name +
args (tool name and arguments only). It is NOT a `chat`, NOT a `run_turn`, and NOT a
resume signal: it is a DM-authority call issued between turns.

Backend intake (intake_dm_tool_call):

1. Idle window: the call is accepted ONLY when the graph is idle (between turns; no run
   in progress). If a run is in progress, the call is not a direct DM call and is never
   concurrent with the LLM's graph (section 4).
2. Lock-serialized: the call is SERIALIZED AGAINST THE PER-ROOM LOCK - it waits for the lock
   to free before being delivered, so it never runs concurrently with the LLM's graph (the
   lock is the single-invocation guarantee, section 4).
3. Direct commit, no self-gate: the DM is the authority, so the pre-commit gate does not
   apply to the DM's own call (one-directional). The call is committed directly to the room
   state.
4. Role attribution (PINNED): role is a DATA KEY in the event payload, not a top-level schema field
   (the engine event-log schema is `{id, type, timestamp, data}` - it has NO role field);
   the `dm_tool_call` entry carries `data={"role": "dm"}` (DM) and `data={"role": "llm"}`
   (LLM), while the event `type` remains the mutation type (e.g. `character_update`).
5. Players excluded: a `dm_tool_call` can only originate from the DM; a player tool call is
   not a valid DM message and is never accepted as a direct tool call.

Clarification (locked, D4): approval tiers govern LLM-initiated in-graph tool calls
ONLY. Backend/DM-initiated engine calls (`dm_tool_call`, the `session_start` handler,
the ROOM_CREATE `world.create` call) never self-gate, regardless of the tool's tier --
the tiers protect the game state from the LLM, not from the DM/backend. See
[session-kickoff.md](session-kickoff.md).

## 4. The turn buffer and single-invocation guarantee (reconciliation)

harness.md section 6 describes a per-room turn BUFFER + "DM is thinking" state and says
player messages accumulate in the buffer until the DM runs a turn. langgraph-design.md
section 8 says the hard concurrency guard is enforced at the backend boundary before
invoke(); the lock is the guarantee. These are reconciled here.

- HARD INVARIANT (build this): the backend holds a single per-room invocation lock/flag.
  LangGraph does not serialize concurrent invocations; the lock does. While a run is in
  progress, a second invoke(room_id) is rejected (queued or briefly held), so exactly
  one harness graph runs per room at a time. This is the correctness guarantee.
- BEHAVIOR (the controlled default for 3-4 async players): player `chat` lines accumulate
  in the per-room BUFFER and are NOT turned into runs. The DM runs a turn (`run_turn`),
  which flushes the whole buffer into ONE round. The lock is held across that run.
- RECONCILIATION: the lock is the invariant; the buffer is the behavior that satisfies it
  under async load. For v1 the buffer is a simple in-memory per-room list guarded by the
  lock. It is built because it is what makes "DM is thinking" meaningful: the buffer is
  what the DM flushes; the lock (not a hand-written serialize loop) is the guarantee.

Buffer discipline:

- The buffer accumulates `chat` lines only. A run starts ONLY on `run_turn`, which flushes
  the buffer and clears it. If a gate is open (interrupt), the run is "in progress" and no
  new `run_turn` is processed for another room (the lock holds); the DM's own `run_turn`
  for the running room is queued until the gate resolves.
- Resume signals (approvals, steer-as-decision) bypass the buffer (sections 3.4, 3.2). They
  do NOT flush the buffer and do NOT start a new run; they continue the run already in
  progress.
- Ephemeral (documented choice): the buffer is backend-owned in-memory and is NOT
  persisted or replayed. A `chat` line buffered but not yet flushed by `run_turn` is lost
  on reconnect/cold-start while the table is 'just chatting'. The wire replay (harness.md
  section 13) replays only engine STATE EVENTS by seq, not unflushed buffer lines. No
  unadjudicated player input is silently carried across a restart; the DM re-issues or
  continues from the already-flushed state.
- `chat` never starts a run and never sets "DM is thinking". Only `run_turn` does.

## 5. The dispatcher (run_turn -> invoke handoff)

The dispatcher is the backend function that turns a `run_turn` trigger into a graph run.
It is the "how it is handled" core. It is invoked ONLY on `run_turn` (section 3.3), never
on `chat`.

    dispatcher(room_id):
        if not acquire_lock(room_id):            # single-invocation invariant
            enqueue_run_turn(room_id)            # wait; do not drop
            return
        try:
            state = fresh_state(room_id)         # section 7 (buffer already flushed)
            run_until_complete(room_id, state)   # section 8 (gate loop)
        finally:
            release_lock(room_id)                # reached only after the run fully streams
        # THE LOCK IS HELD ACROSS THE ENTIRE RUN, INCLUDING THE INTERRUPT/RESUME CYCLE.
        # graph.interrupt() (await_dm_decision) does NOT release it; the lock is released
        # only when run_until_complete returns after the run streams (finally). This is the
        # fix for the "lock released on interrupt" gap: the invariant is one graph per room for
        # the whole run lifetime, not per single invoke() call.
        # on resume (gate decision): resume_checkpoint(room_id, decision) continues run_until_complete.

- fresh_state seeds room_id, phase, world_id, session_id from the room machine. The turn
  buffer was already flushed at intake (section 3.3); the flushed lines seed `recent_chat`
  (section 7). `turn_actor` is the round's composite actor (see below).
- If phase != ACTIVE (kickoff gate), the graph still runs but should_continue routes every
  pass to publish immediately (langgraph-design.md section 6). No game-state tools execute
  while OPEN; intake/roster persistence during OPEN is the backend intake flow, not the
  game-state loop.
- The dispatcher is called once per `run_turn`. The lock ensures exactly one run per room.

Round actor. One `run_turn` may adjudicate several players' actions in a single round.
There is no single `turn_actor` for the round; each buffered line carries its own
`turn_actor` (from section 3.1) and is adjudicated in context. The round's narration is
the LLM's composition over all flushed lines.

Cancel is a MID-TURN lever, not a trigger: a CANCEL is issued while a run is in progress
(while the lock is held, during a gate-pause, or streaming). It is not a `run_turn`, not a
resume, and not a buffered turn; it ABORTS the graph and releases the per-room lock
(section 3.3), fully rolling back the turn (the buffered round is NOT preserved -- section 3.3).

## 6. "DM is thinking" state

- The backend sets a per-room "thinking" flag when the dispatcher runs a `run_turn` and
  acquires the lock; it clears it when the run fully streams (finally block). The window is
  between the DM issuing `run_turn` and the run-stream completion (harness.md section 6).
- While thinking: chat lines accumulate in the per-room buffer (NOT queued as turns, NOT
  turned into a run); steer-as-context and steer-as-decision are routed to the running graph
  (section 3.2); approvals are routed to the running graph (section 3.4).
- A `run_turn` issued while thinking is queued (section 4) and processed only when the lock
  frees (i.e., after the current run streams).
- Wire signal (SHIPPED): the backend emits a room-wide, live-only `harness_state` event --
  `state: "started"` once the run begins, or `state: "queued"` when a `run_turn` arrives
  while the room is busy -- so the frontend can show the waiting state (the `room_status`
  in-flight-marker alternative was NOT shipped). This is a wire detail (harness.md section 13,
  wire-endpoints.md section 5), not harness-internal.
- Cancel issued while the run is in progress (thinking, streaming, or a gate-pause): it is
  honored as a mid-turn abort (section 3.3) - the graph aborts, the per-room lock is released,
  and the turn is fully rolled back; the pending gate (if any) is aborted with it.

## 7. State seeding (fresh_state)

Each `run_turn` seeds a fresh LangGraph State from the room machine + the flushed buffer
(langgraph-design.md section 3). The buffer was flushed at intake (section 3.3); the
flushed lines are the round's input.

    room_id        = from room machine
    phase          = from room machine (OPEN/ACTIVE/CLOSED)
    session_id     = from room machine (None until session.create)
    world_id       = from room machine
    turn_actor     = the round's composite actor (see dispatcher, section 5)
    dm_instruction = steer text, if this turn is a context steer (section 3.2)
    recent_chat    = the FLUSHED BUFFER (every buffered line of the round) ONLY; v1 seeds NO
                     prior window (v1 limitation); assemble_context trims to the last 10 entries
                     (section 10)
    recent_events  = recent event-log tail (trimmed to window bounds, section 10)
    error          = {} (cleared at run start)

All other State fields start empty. roster/objective/context/etc. are filled by
assemble_context; encounter starts at its seeded None and is refreshed by assemble_context via the active_encounter seam (null when no encounter is active). State is a transient per-run cache (section 2). The flushed buffer is the
whole round; the LLM adjudicates every buffered line together.

Cancel rollback (gated-only): a CANCEL aborts the turn and rolls back every GATED state change
the LLM attempted during that turn (each gated tool result was held in interrupt, so it was
never committed); notify-tier changes the engine already applied stay committed (retraction of
notify-tier changes is deferred to v2, per harness.md section 8). Rollback is therefore not a
snapshot/restore of committed engine state - the engine cannot undo committed events, and
notify-tier changes are intentionally left in place. Re-run proceeds as follows:

- The canceled turn's GATED tool results are discarded (they were never committed) and the
  canceled turn is excluded from deterministic replay via HARNESS-SIDE bookkeeping (marked
  aborted, keyed to turn seq).
- notify-tier state changes already committed by the engine stay committed.
- fresh_state is re-seeded from the last stable state, so the re-run does not inherit the
  canceled turn's (gated, uncommitted) results.

This keeps one mechanical driver honest and makes CANCEL a precise "undo the gated work of the
turn" without reverting notify-tier changes the engine already applied.
A re-run seeds fresh state from the last stable state: the buffer is NOT preserved on cancel
(section 3.3) -- it was flushed into the canceled run's context at run start -- so the re-run
reprocesses only chat lines typed after the canceled run started.

## 8. Graph execution (the bounded loop)

The dispatcher calls run_until_complete(room_id, state). The graph runs the topology from
langgraph-design.md section 5:

    START -> assemble_context -> llm_node -> should_continue
    should_continue --response_tools--> execute_tools -> assemble_context   (loop)
    should_continue --pending_approvals--> await_dm_decision -> apply_dm_decision -> assemble_context
    should_continue --end--> publish

should_continue (langgraph-design.md section 6):
    if phase != "ACTIVE": return "publish"     # kickoff gate
    if done:            return "publish"
    elif pending_approvals: return "await_dm_decision"
    elif response_tools:  return "execute_tools"
    else:               return "publish"

run_until_complete is the loop that drives the graph to a finished state:

    run_until_complete(room_id, state):
        loop:
            task = create_task(graph.ainvoke(state, config=config, control=control))
            try:
                state = await task
            except GraphDrained:          # cancel case (b): cooperative drain at a super-step
                return                     # published; loop exits
            except GraphRecursionError:   # hard stop: max_iterations exceeded
                return                     # published; loop exits
            interrupts = state.get("__interrupt__") or []   # interrupt-HELD pattern (no raise)
            if not interrupts:
                return                     # published / done
            decision = wait_for_resume(room_id)  # blocks on the gate; lock still held
            aupdate_state(config, {"__interrupt__": True, "dm_decision": decision},
                          as_node="await_dm_decision")
            state = None                   # loop resumes via ainvoke(None, config) at same checkpoint

With langgraph 1.2.24 the gate does NOT raise. await_dm_decision HELDs the interrupt in the
returned state as `__interrupt__`; run_until_complete inspects it instead of catching an
exception. It waits for the DM's decision (approval or steer-as-decision), then aupdate_state
injects the decision at the SAME node and the loop resumes the SAME checkpoint via
ainvoke(None). The lock acquired in the dispatcher stays held across this entire loop - it is
released only when run_until_complete returns after publish (the dispatcher's finally). So a
gate never frees the room for another turn. Two extra termination paths exist: GraphDrained
(cancel case-b cooperative drain) and GraphRecursionError (max-iterations hard stop); both exit
the loop and return.

The loop terminates when the LLM emits only narration (empty response_tools, no
pending approvals) or when max_iterations is reached (langgraph-design.md section 10).

Cancel during gate-pause: if the graph is paused waiting on a pre-commit gate (an
interrupt is active) and the DM CANCELS, the CANCEL ABORTS everything - the graph, the
lock, and the pending gate resolution (no resume, no apply_dm_decision). This is a mid-turn
abort (section 3.3), not a resume signal (sections 3.4, 8).

Incremental streaming (not batched). Each pass's narration is emitted to the frontend as it
is produced (per-pass `narration` events), and each tool result's state change is pushed
live as an `event` (section 11). This is NOT a batched publish at turn end (section 11).
The DM sees the round resolve progressively across passes, which matters for a 3-4 player
round with many actions. See section 11.

Per-node responsibilities are as in langgraph-design.md section 4:
- assemble_context: refresh the roster from the ENGINE (character.list) and the active
  encounter via the active_encounter seam (null when none), trim windows, build context.
  Idempotent; runs before every LLM call.
- llm_node: call the LLM adapter with system prompt + context + tool schema; normalize
  into last_response ({narration, tools}); set response_tools; append narration; set
  objective.
- execute_tools: iterate response_tools; tier each argument (harness.md section 8);
  auto/notify execute now; gated -> pending_approvals; capture MCP exceptions as
  structured errors; dead-subprocess redrive.
- await_dm_decision: when pending_approvals non-empty, call graph.interrupt() and pause.
- apply_dm_decision: post-resume; execute approved gated tools, discard declined,
  re-run edited; clear pending_approvals; loop back to assemble_context.
- publish: compose narration, emit to frontend, set done.

## 9. Engine interaction (how the harness calls the engine)

Every tool execution goes through the MCP client over stdio (CONTINUATION_PROMPT.md).
Critical contract details the harness MUST honor (engine contract synthesis):

- DO NOT use the MCP is_error flag. Every tool returns its result (including errors) as
  plain JSON inside content[0].text. The harness parses content[0].text and inspects for
  the "error" key. An error envelope is {"error": {"code", "message", "details"}}.
- Read the envelope shape per tool (engine contract synthesis section 8): creations return
  <noun>_id + status; reads return {<noun>: ...} or {<plural>: [...]}; dice returns
  {expression, rolls, modifiers, total, breakdown}; errors return the error envelope.
- Tier each tool argument before executing (harness.md section 8, tool-contract.md
  section 2): tier registry is a dict keyed by (tool, arg_path) -> {auto|notify|gated},
  with optional numeric ranges. A tool is held in full only when one of its tiered
  arguments is gated.
- Auto: pure reads and simple rolls (dice.roll). Notify: harmless updates (HP changes,
  notes) - execute, then relay a delivery message to affected player channel(s). Gated:
  meaningful changes (new NPC, item acquisition, character death, encounter end) - route
  to pending_approvals -> interrupt -> DM decision.

Engine limitations the harness must handle (engine contract synthesis section 7):

- current_encounter_id is never cleared by the engine (set on encounter.create/encounter.update,
  never on completion/abortion; no tool resets it). session.get still returns this stale field.
  The harness tracks the active encounter through the typed active_encounter seam
  (EngineClient.active_encounter resolves current_encounter_id internally and returns None when
  the encounter is absent or not active), so the stale pointer never leaks a finished encounter
  into context; the State `encounter` field falls back to its seeded None when no encounter is
  active (see turn_graph.assemble_context).
- dice.roll is stateless (no session arg, no event). Rolls cannot be reconstructed from
  the event log; the harness keeps its own roll ledger if it needs continuity.
- No item model. Item findings flow through character.update(equipment=[...]). The harness
  composes item narration from the character.update result + the item list.
- character.update / npc.update are schema-closed: unknown keys are silently ignored; a
  field must already exist on disk to be updated.
- character.list type="monster" matches nothing (monsters are type="npc"). Filter by
  reading npcs/.

Cancel during gate-pause: a CANCEL issued while a gated tool is pending (interrupt active)
aborts the pending gate as part of the mid-turn abort (section 3.3); it is not a resume
(section 3.4) and the lock is released with the abort.

## 10. Context feeding (never raw full history)

assemble_context builds the context fed to the LLM (harness.md section 7):

- Current objective (from prior narration / DM steer).
- Roster Hp/status summary (all PCs), refreshed from the engine this turn.
- Encounter: the active encounter state (null when none is active), refreshed from the engine via the active_encounter seam.
- Recent events (event-log tail) and a recent-chat window - BOTH trimmed to fixed window
  bounds (recent_chat, recent_events). Never raw full history.
- Current session summary (the incremental summary flushed into the chronicle), for a
  compact continuity anchor.

Window bounds and summary mechanics are the open item flagged in section 12. Until then,
use conservative defaults: recent_chat = last N messages, recent_events = last M events,
summarized when the tail exceeds a threshold (see section 12).

## 11. Narration and publish (incremental streaming)

The turn's narration and state changes are emitted INCREMENTALLY as each pass produces them
(see section 8), NOT batched at turn end.

- Per-pass narration: each llm_node pass appends to `narration`; the harness emits that
  pass's `narration` to the frontend as it is produced (per-pass `narration` wire events).
  This covers the LLM's own prose AND its consequence narration (the rules-engine output).
- Per-tool-result state change: each tool result's state change is pushed live as an `event`
  {seq, kind, payload} (seq is a monotonic backend-assigned sequence number). The UI
  refreshes as changes happen, not at the end of the round.
- publish (langgraph-design.md section 4.7) is the terminal node: it emits the final
  closing narration (if any), sets done, and returns. It does NOT accumulate and batch
  narration - that was deferred and is now resolved (section 16).

Narration ownership (unchanged): narration = LLM-composed prose, its own text blocks plus
the structured tool results the harness feeds back into context (including for lifecycle
events). The engine returns structured results only (no narration_hint); the LLM narrates
lifecycle events from those fed-back results. The LLM owns story/NPC narration; the engine
owns state. The harness never fabricates story prose directly from raw structured tool
results. See langgraph-design.md (publish node) and prompt-strategy.md.

- done is set; the lock is released in the dispatcher's finally; the next queued `run_turn`
  runs.

Cancel excluded from replay: a CANCELED turn is NOT replayable / not redriven (section 3.3).
The ENGINE event log carries only per-mutation state events; the "aborted" marker of a
canceled turn is HARNESS-SIDE bookkeeping (tracked in harness memory keyed to the turn's seq);
deterministic replay excludes canceled turns by that harness-side seq. Nothing from a canceled
turn is redriven (section 3.3).

## 12. Error handling within the lifecycle (fail forward, never crash the run)

The LangGraph State carries an `error` field {stage, message} so failures are observable
and recoverable (harness.md section 14, langgraph-design.md section 10):

- LLM exception/timeout -> retry with bounded backoff; on exhaustion, record the error,
  narrate a short bridge, and continue.
- MCP tool raises an unexpected exception -> record it in tool_results as a structured
  error (not a crash); feed it back into context so the LLM narrates the failure and
  recovers.
- MCP subprocess dies mid-run -> redrive: restart the subprocess. The engine has NO event
  dedup, so replaying a mutating call DUPLICATES state/events (replaying character.create makes
  a second PC; replaying encounter.update(status=completed) re-emits encounter_ended and re-sets
  outcome). Redrive therefore replays ONLY non-mutating calls (reads, dice.roll) or calls already
  known to have failed before any state change; mutating calls that may have partially applied are
  NOT replayed. Redrive reconciliation is NOT implemented: resume/redrive is event replay only --
  the harness never reads engine state back (no session.get / encounter.get reconciliation pass;
  ruling: resume stays EVENTS-ONLY). A crashed-subprocess redrive with mutating calls is an
  untested edge case in the controlled single-room v1 test setting (v1 limitation).
- Interrupt hangs (DM does not decide) -> reaper: after a timeout, auto-decline the gated
  tool with a narrated "the DM is slow to respond; nothing happens" and continue, so 3-4
  async players are not blocked by one absent DM.
- max_iterations reached -> hard stop: record the error, publish a controlled closing
  narration, and end the turn cleanly.

## 13. End-to-end trace: a player's combat turn (the canonical request)

The table chats freely; the DM decides when to run the round.

chat: "I cast Fireball at the goblins."  (Ser Kaelen)
chat: "I shove the cultist off the ledge." (Brook)

1. intake_chat: each line attributed to its identity; appended to the per-room turn BUFFER
   (NOT a turn). No graph runs. "DM is thinking" stays off.
run_turn: DM triggers.
2. intake_run_turn: buffer has 2 lines. Backend flushes both into recent_chat and clears
   the buffer. dispatcher acquires the lock; "DM is thinking" set.
3. fresh_state: recent_chat = the 2 flushed lines. phase = ACTIVE.
4. assemble_context: roster refreshed from engine (character.list); active encounter refreshed via active_encounter seam (null when none); context built (both actions).
5. llm_node: LLM returns narration ("Kaelen hurls a ball of flame") + tools
   [{dice.roll {2d6, label:"fireball damage"}, character.update {Kaelen: hp_current down}}].
6. should_continue: response_tools non-empty -> execute_tools.
7. execute_tools: tier each argument. dice.roll = auto -> execute via MCP, parse result,
   append to tool_results. character.update HP = notify -> execute, relay a notify to the
   room. (If the HP drop were a death-tiered change, it would be gated -> pending_approvals
   -> await_dm_decision -> interrupt -> DM decision -> apply_dm_decision.)
8. assemble_context: refresh (Hp changed). llm_node: LLM may adjudicate Brook's shove (the
   second buffered line) with its own tools, or emit just narration.
9. should_continue: response_tools empty, no pending approvals -> publish.
10. publish: emits closing narration (if any); done set. lock released.
11. Next queued `run_turn` runs. (Chat continues to accumulate in the buffer meanwhile.)

Every buffered line of the round is adjudicated together as one turn.

Cancel exclusion: a CANCELED turn is NOT replayable/redriven (section 3.3) - HARNESS-SIDE
bookkeeping marks it aborted (keyed to turn seq) and it is excluded from deterministic replay
(which replays only committed state events by seq). A canceled turn's GATED state changes are
rolled back (held in interrupt, never committed); notify-tier changes stay committed; re-running
reprocesses from the last stable state (section 3.3).


## 14. End-to-end trace: a DM steer while a gate is open

A gated tool is pending (interrupt active). DM types: "No, make it only the front goblin."

1. intake_steer detects gate OPEN -> consumes steer as a DECISION (veto/edit intent).
2. Delivered as a resume signal (not enqueued, section 3.2).
3. Graph resumes at apply_dm_decision: re-runs the tool with the edit instruction.
4. assemble_context -> llm_node -> execute_tools (the re-run, now auto/notify) -> publish.

## 15. End-to-end trace: a DM approval decision

A gated tool is pending. DM types an approval: approve.

1. intake_approval validates a gate is open (section 3.4).
2. Routes the decision as a resume signal.
3. Graph resumes at apply_dm_decision: executes the approved gated tool, discards none.
4. assemble_context -> llm_node -> publish.

## 16. Open decisions (carried from langgraph-design.md section 11)

- Streaming vs one-message narration: RESOLVED. The harness streams incrementally - per-pass
  narration and per-tool-result state changes are pushed live (section 11). One-message-per-
  turn was rejected for v1 (faster feedback for a 3-4 player round).
- Buffer scope / turn granularity: RESOLVED. One `run_turn` = one round = every buffered line
  adjudicated together (section 3.3). Buffer scope (when a line belongs to the current round
  vs the next) is purely DM-decided; no automatic time/size cap for v1.
- Checkpoint store TTL / cleanup for completed sessions: SQLiteCheckpointStore is chosen
  (langgraph-design.md section 7); TTL/cleanup is undefined.
- Window bounds and summary mechanics for recent_chat / recent_events: use conservative
  defaults until specified (section 10).
- MCP transport: stdio in v1 (CONTINUATION_PROMPT.md); SSE deferred.
- LLM hosting: configured endpoint (base URL + token + model); provider/model/key out of
  scope; DM hosts it in v1.
- CANCEL (mid-turn abort + gated-only rollback): DONE (Unit 5, merged at `cf8a7ca`). The DM's only mid-turn lever besides
  resolving a pre-commit gate is CANCEL; CANCEL ABORTS the graph and releases the per-room lock,
  rolling back every GATED state change the turn attempted (held in interrupt, so never committed)
  while notify-tier changes stay committed (retraction deferred to v2); a re-trigger reprocesses
  from the last stable state. The buffer is NOT restored on cancel (v1 limitation: the buffer is
  flushed into the run's context at run start with no restore path), and a canceled turn
  is excluded from replay (harness-side bookkeeping marks it aborted, keyed to turn seq).
  IMPLEMENTATION DONE (Unit 5, merged at `cf8a7ca`): `backend/harness/cancel.py` + `dispatcher.py` implement it - dispatch routes `cancel` to DispatchAction.CANCEL, the dispatcher's `handle_cancel` drains/aborts the graph and releases the per-room lock in `finally`, and gated rollback is wired into the harness loop.
- DM direct tool calls: RESOLVED (v1 MVP). The DM may issue tool calls DIRECTLY (between-turns
  only), serialized against the per-room lock, attributed `role: "dm"` in the event log, and
  committed directly with no self-gate; delivered via the new `dm_tool_call` wire type (section
  3.5).


## 17. Post-MVP: System One `run_turn` advisor (deferred)

The DM stays the explicit trigger. A post-MVP advisor watches the buffered round and advises
the DM WHEN to issue `run_turn`. It NEVER auto-triggers and NEVER changes state.

- Model: a fast, calibrated decision-support model over the round's buffered state - either
  the vendor JEV System One (typed primitives: Choice, Score, Noul) or the open-source local
  laya (Apache 2.0, ~33ms forward pass). laya is a local realization of System One, not a
  Jev reimplementation; it outputs choice + score + noul + probabilities + calibrated
  confidence + abstain + conformal prediction_set + OOD flag + route:auto|review.
- Interface: a per-room `Noul` "is now a good moment to run the turn?" that returns a
  probability + calibrated confidence. The DM reads the advice and issues `run_turn`
  (the DM stays the trigger).
- Route on ambiguity: on low confidence the model abstains (route:review / abstain) instead
  of guessing; the DM decides. It does not push an auto-trigger.
- Calibration: thresholds and criteria are defined and validated on D&T's own data (laya
  wants "a few hundred rows"); it is not a turn-taking/pacing model out of the box.

This is a separate subsystem from the rules-engine LLM (harness.md section 5). It advises
the DM; it does not run turns.

## 18. What this doc does NOT define (in scope of other docs)

- The graph's internal State schema, nodes, edges, reducers: langgraph-design.md.
- Per-tool when-to-use, schema, return shape, error codes, approval tiers: tool-contract.md.
- System prompt as data (role, tool-vs-narration discipline, few-shot, envelope):
  prompt-strategy.md.
- Frontend<->backend wire framing and message types: harness.md section 13.
- The room state machine and room<->session<->world mapping: harness.md section 4.

This doc is the spine that ties them together: request in -> handled -> narration out.
