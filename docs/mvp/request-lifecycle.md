# Request Lifecycle - Dungeons & Talkies (Harness)

> Status: IN DESIGN
> Date: 2025-09-17
> Companion to [harness.md](harness.md), [langgraph-design.md](langgraph-design.md),
> [prompt-strategy.md](prompt-strategy.md), and [tool-contract.md](tool-contract.md).
>
> This doc closes a gap in the harness design: harness.md describes the event loop,
> the turn queue, and the wire contract in separate sections; langgraph-design.md
> describes the graph topology. None of them traces ONE request end-to-end, from the
> moment it hits the backend to the moment its narration is published. This doc does
> that. It is the "what happens when a request hits the backend" spec.

## 1. Goal

Define, precisely and as one flow, what happens when a request arrives at the backend
and how it is handled. A "request" is one inbound wire message (harness.md section 13)
carrying a `type` field and a `room_id`. Three request types reach the harness:

- `chat`    - player text. Attributed to a room member; becomes a turn.
- `steer`   - DM-only text. Either a context steer or a decision on a pending approval.
- `approval`- DM decision (approve / decline / edit) on a pending gated tool.

Room-lifecycle messages (`room.create`, `room.join`, `room.leave`) are handled by the
backend room machine (harness.md section 4) and do NOT enter the harness. They only
move `phase` (OPEN -> ACTIVE -> CLOSED) and, on room.join, trigger a `history` snapshot.
They are the boundary of this doc, not part of it.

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

    type == "chat"    -> intake_chat()    -> enqueue(room_id, turn_request)
    type == "steer"   -> intake_steer()   -> enqueue(room_id, steer_request)
    type == "approval"-> intake_approval()-> resume_gate(room_id, decision)
    type == "room.*"  -> room machine     -> NOT part of the harness (boundary only)

### 3.1 intake_chat (player text)

1. Backend maps the connection to its registered identity (harness.md section 3, 13).
2. Backend looks up the room membership map: identity -> character_id (or "pending").
3. Backend builds a turn_request: {role: "player", text, ts, turn_actor: {identity,
   character_id}}. If the identity has no character yet (pending), character_id is null
   and the roster/Hp context for that turn is still correct because roster is engine-
   derived (assemble_context), not state-derived.
4. Backend appends the turn_request to the per-room turn queue and signals "DM is
   thinking" (section 6).
5. Backend hands the request to the dispatcher (section 5).

Attribution is a BACKEND responsibility (harness.md section 6), not the graph's. The
turn_actor is carried into the graph State so context ("X says ...", roster Hp) is
correct per turn.

### 3.2 intake_steer (DM-only text)

The backend decides the steer's effect AT RECEIPT (harness.md section 9), based on
whether a gate is currently open:

- Gate OPEN (an interrupt is active, pending_approvals non-empty): the steer is consumed
  as a DECISION on the pending approval. It is NOT folded into context.
    - veto intent  -> decline the pending gated tool.
    - edit intent  -> re-run the tool with the steer text as the edit instruction.
  This is delivered as a resume signal (same path as `approval`, section 3.3). The
  distinction between a steer-as-decision and an approval is internal to the backend;
  the graph sees a decision payload.
- Gate CLOSED: the steer is a CONTEXT steer. Backend folds it into `dm_instruction`
  (overwrite reducer) and enqueues it as a turn_request tagged {role: "dm_steer"}.
  Last steer wins. It is invisible to players and NOT logged as a game event.

### 3.3 intake_approval (DM decision on a pending gate)

1. The backend validates that a gate is open for this room (an interrupt is active).
   If no gate is open, the approval is a no-op / error (emitted to the DM as a wire
   `error`; the graph is not touched).
2. The backend routes the decision to the graph as a RESUME SIGNAL carrying
   {approval_id, decision: approve|decline|edit, edits?}.
3. The harness resumes the paused run at apply_dm_decision (langgraph-design.md section
   4.6). The run is NOT a new invocation; it resumes the same checkpointed State.

A resume is NOT enqueued and does NOT go through the turn queue: it continues the run
that is already in progress.

## 4. The turn queue and single-invocation guarantee (reconciliation)

harness.md section 6 describes a per-room turn queue + "DM is thinking" state and says
new player messages wait and are not dropped. langgraph-design.md section 8 says the
turn queue / hard concurrency guard is "unnecessary now - do not build it yet" and that
the lock is enforced at the backend boundary before invoke(). These are reconciled here:

- HARD INVARIANT (build this): the backend holds a single per-room invocation lock/flag.
  LangGraph does not serialize concurrent invocations; the lock does. While a run is in
  progress, a second invoke(room_id) is rejected (queued or briefly held), so exactly
  one harness graph runs per room at a time. This is the correctness guarantee.
- BEHAVIOR (the controlled default for 3-4 async players): incoming player messages are
  appended to the per-room queue while the run is in progress and processed one at a
  time when the run finishes. This serializes turns without losing input.
- RECONCILIATION: the lock is the invariant; the queue is the behavior that satisfies it
  under async load. For v1 the queue is a simple in-memory per-room FIFO guarded by the
  lock. It is built because it is what makes "DM is thinking" meaningful for async
  players; the lock (not a hand-written serialize loop) is the guarantee.

Queue discipline:

- A turn is dequeued only when (a) the lock is free AND (b) the previous run has fully
  published. If a gate is open (interrupt), the run is "in progress" and the queue waits;
  the queued turn is NOT processed until the gate is resolved and the run publishes.
- The queue holds only chat turns (and steer-as-context). Resume signals (approvals,
  steer-as-decision) bypass the queue (section 3.3, 3.2).

## 5. The dispatcher (intake -> invoke handoff)

The dispatcher is the backend function that turns a dequeued turn_request into a graph
run. It is the "how it is handled" core:

    dispatcher(room_id, turn_request):
        if not acquire_lock(room_id):            # single-invocation invariant
            enqueue(room_id, turn_request)       # wait; do not drop
            return
        try:
            state = fresh_state(room_id, turn_request)   # section 7
            graph.invoke(state)                  # bounded loop, section 8
            publish(room_id, state)              # section 9
        finally:
            release_lock(room_id)                # next queued turn may run
        # on resume (gate decision): resume_checkpoint(room_id, decision)

- fresh_state seeds room_id, phase, world_id, session_id from the room machine and sets
  turn_actor from the turn_request (harness.md section 6, langgraph-design.md section 3).
- If phase != ACTIVE (kickoff gate), the graph still runs but should_continue routes every
  turn to publish immediately (langgraph-design.md section 6). No game-state tools execute
  while OPEN; intake/roster persistence during OPEN is the backend intake flow, not the
  game-state loop.
- The dispatcher is called once per dequeued turn. The lock ensures serialization.

## 6. "DM is thinking" state

- The backend sets a per-room "thinking" flag when the dispatcher acquires the lock and
  clears it when the run fully publishes (finally block).
- While thinking: chat/steer-as-context requests are queued (section 4); approvals and
  steer-as-decision are routed to the running graph (sections 3.2, 3.3).
- Wire signal: the backend emits `room_status` with an in-flight marker (or a dedicated
  `harness_state: "thinking"` event) so the frontend can show the waiting state. This is
  a wire detail (harness.md section 13), not harness-internal.

## 7. State seeding at intake

Each dispatcher invocation seeds a fresh LangGraph State from the room machine + the
turn_request (langgraph-design.md section 3):

    room_id        = from room machine
    phase          = from room machine (OPEN/ACTIVE/CLOSED)
    session_id     = from room machine (None until session.create)
    world_id       = from room machine
    turn_actor     = {identity, character_id} from the turn_request (section 3.1)
    dm_instruction = steer text, if this turn is a context steer (section 3.2)
    recent_chat    = sliding window tail (trimmed to window bounds, section 10)
    recent_events  = recent event-log tail (trimmed to window bounds, section 10)
    error          = {} (cleared at run start)

All other State fields start empty. roster/encounter/objective/context/etc. are filled by
assemble_context. State is a transient per-run cache (section 2).

## 8. Graph execution (the bounded loop)

The dispatcher calls graph.invoke(state). The graph runs the topology from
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

The loop terminates when the LLM emits only narration (empty response_tools, no
pending approvals) or when max_iterations is reached (langgraph-design.md section 10).

Per-node responsibilities are as in langgraph-design.md section 4:
- assemble_context: refresh roster + encounter from the ENGINE (session.get /
  encounter.get), trim windows, build context. Idempotent; runs before every LLM call.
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

- current_encounter_id is never cleared by the engine. The harness tracks encounter
  lifecycle itself (e.g., treat an encounter as ended when it sees status completed).
- dice.roll is stateless (no session arg, no event). Rolls cannot be reconstructed from
  the event log; the harness keeps its own roll ledger if it needs continuity.
- No item model. Item findings flow through character.update(equipment=[...]). The harness
  composes item narration from the character.update result + the item list.
- character.update / npc.update are schema-closed: unknown keys are silently ignored; a
  field must already exist on disk to be updated.
- character.list type="monster" matches nothing (monsters are type="npc"). Filter by
  reading npcs/.

## 10. Context feeding (never raw full history)

assemble_context builds the context fed to the LLM (harness.md section 7):

- Current objective (from prior narration / DM steer).
- Roster Hp/status summary (all PCs), refreshed from the engine this turn.
- Active encounter + participant Hp, refreshed from the engine this turn.
- Recent events (event-log tail) and a recent-chat window - BOTH trimmed to fixed window
  bounds (recent_chat, recent_events). Never raw full history.
- Current session summary (the incremental summary flushed into the chronicle), for a
  compact continuity anchor.

Window bounds and summary mechanics are the open item flagged in section 12. Until then,
use conservative defaults: recent_chat = last N messages, recent_events = last M events,
summarized when the tail exceeds a threshold (see section 12).

## 11. Narration and publish

publish (langgraph-design.md section 4.7) composes the turn's prose:

- narration = LLM text blocks + any engine narration_hint(s) collected in tool_results.
- The LLM owns story/NPC narration; the engine owns state and returns mechanical hints
  for lifecycle events (harness.md section 10). The harness never fabricates story prose
  directly from raw structured tool results; hints are mechanical only.
- publish emits to the frontend via the wire (harness.md section 13):
    - `narration` {text, speaker?} - DM/LLM narration or NPC dialogue to all players.
    - `event` {seq, kind, payload} - roster/encounter/state-change events for UI refresh;
      seq is a monotonic backend-assigned sequence number.
- done is set; the lock is released in the dispatcher's finally; the next queued turn runs.

## 12. Error handling within the lifecycle (fail forward, never crash the run)

The LangGraph State carries an `error` field {stage, message} so failures are observable
and recoverable (harness.md section 14, langgraph-design.md section 10):

- LLM exception/timeout -> retry with bounded backoff; on exhaustion, record the error,
  narrate a short bridge, and continue.
- MCP tool raises an unexpected exception -> record it in tool_results as a structured
  error (not a crash); feed it back into context so the LLM narrates the failure and
  recovers.
- MCP subprocess dies mid-run -> redrive: restart the subprocess, replay the last
  in-flight tool call, and continue. The event log is append-only, so a replayed call is
  idempotent-safe (the engine dedupes by event id).
- Interrupt hangs (DM does not decide) -> reaper: after a timeout, auto-decline the gated
  tool with a narrated "the DM is slow to respond; nothing happens" and continue, so 3-4
  async players are not blocked by one absent DM.
- max_iterations reached -> hard stop: record the error, publish a controlled closing
  narration, and end the turn cleanly.

## 13. End-to-end trace: a player's combat turn (the canonical request)

chat: "I cast Fireball at the goblins."

1. intake_chat: identity -> character_id (Ser Kaelen, L5 fighter). turn_request built.
2. enqueue + "DM is thinking" set. dispatcher acquires the lock.
3. fresh_state: turn_actor = {Kaelen}. phase = ACTIVE.
4. assemble_context: roster + encounter refreshed from engine; context built.
5. llm_node: LLM returns narration ("Kaelen hurls a ball of flame") + tools
   [{dice.roll {2d6, label:"fireball damage"}, character.update {Kaelen: hp_current down}}].
6. should_continue: response_tools non-empty -> execute_tools.
7. execute_tools: tier each argument. dice.roll = auto -> execute via MCP, parse result,
   append to tool_results. character.update HP = notify -> execute, relay a notify to the
   room. (If the HP drop were a death-tiered change, it would be gated -> pending_approvals
   -> await_dm_decision -> interrupt -> DM decision -> apply_dm_decision.)
8. assemble_context: refresh (Hp changed). llm_node: LLM may emit more narration/tools or
   just narration.
9. should_continue: response_tools empty, no pending approvals -> publish.
10. publish: narration = LLM prose + engine hints; emit `narration` + `event` (seq) to
    frontend. done set. lock released.
11. Next queued turn runs.

## 14. End-to-end trace: a DM steer while a gate is open

A gated tool is pending (interrupt active). DM types: "No, make it only the front goblin."

1. intake_steer detects gate OPEN -> consumes steer as a DECISION (veto/edit intent).
2. Delivered as a resume signal (not enqueued, section 3.2).
3. Graph resumes at apply_dm_decision: re-runs the tool with the edit instruction.
4. assemble_context -> llm_node -> execute_tools (the re-run, now auto/notify) -> publish.

## 15. End-to-end trace: a DM approval decision

A gated tool is pending. DM types an approval: approve.

1. intake_approval validates a gate is open (section 3.3).
2. Routes the decision as a resume signal.
3. Graph resumes at apply_dm_decision: executes the approved gated tool, discards none.
4. assemble_context -> llm_node -> publish.

## 16. Open decisions (carried from langgraph-design.md section 11)

- Streaming vs one-message narration: publish sends ONE narration message per turn in v1;
  streaming (incremental) is deferred (langgraph-design.md section 11).
- Checkpoint store TTL / cleanup for completed sessions: SQLiteCheckpointStore is chosen
  (langgraph-design.md section 7); TTL/cleanup is undefined.
- Window bounds and summary mechanics for recent_chat / recent_events: use conservative
  defaults until specified (section 10).
- MCP transport: stdio in v1 (CONTINUATION_PROMPT.md); SSE deferred.
- LLM hosting: configured endpoint (base URL + token + model); provider/model/key out of
  scope; DM hosts it in v1.

## 17. What this doc does NOT define (in scope of other docs)

- The graph's internal State schema, nodes, edges, reducers: langgraph-design.md.
- Per-tool when-to-use, schema, return shape, error codes, approval tiers: tool-contract.md.
- System prompt as data (role, tool-vs-narration discipline, few-shot, envelope):
  prompt-strategy.md.
- Frontend<->backend wire framing and message types: harness.md section 13.
- The room state machine and room<->session<->world mapping: harness.md section 4.

This doc is the spine that ties them together: request in -> handled -> narration out.
