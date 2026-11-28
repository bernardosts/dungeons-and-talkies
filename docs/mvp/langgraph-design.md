# LangGraph State Machine - Dungeons & Talkies

> Status: IN DESIGN
> Date: 2025-09-17
> Companion to system-overview.md, harness.md, prompt-strategy.md, and tool-contract.md. Defines the shared state schema, nodes, edges, and approval/interrupt flow that make the harness loop concrete.

## 1. Goal

Turn the bounded LLM loop (system-overview.md section 4) into a concrete LangGraph graph: a shared State object flowing through named Nodes, with conditional Edges for the loop and an Interrupt for DM approval of gated tools. This is the raw material LangGraph needs to choose what runs and when.

## 2. Design decisions (already chosen upstream)

- Built on LangGraph state machine over a shared State (not a hand-written loop).
- LLM is a configured endpoint behind an adapter; LangGraph drives it via standard calls.
- MCP transport = stdio subprocess engine.
- v1 serves one room at a time, no parallel requests.

## 3. Shared State schema

State flows through every node. Fields are either scalars (overwritten) or collections (reducer-combined). Reducer decisions matter: lists accumulate with an append reducer; roster/encounter/objective are replaced each turn.

| Field | Type | Reducer | Purpose |
|-------|------|---------|---------|
| room_id | str | overwrite | chronicle boundary |
| phase | str | overwrite | OPEN | ACTIVE | CLOSED (mirrors the room lifecycle in harness.md section 4); gate game-state tools while phase != ACTIVE |
| session_id | Optional[str] | overwrite | active session (None until kickoff) |
| world_id | Optional[str] | overwrite | parent world |
| turn_actor | Optional[dict] | overwrite | {identity, character_id} attributing the current turn (set at intake)
| objective | str | overwrite | current turn objective (from prior narration/DM) |
| context | dict | overwrite | assembled turn payload fed to the LLM (section 4, assemble_context) |
| last_response | dict | overwrite | normalized LLM output: {narration, tools} |
| response_tools | list | replace | tool calls from last_response, consumed once per turn |
| tool_results | list | append | results of executed tools this turn |
| pending_approvals | list | replace | list of {approval_id, tool, arg_path, summary} - gated tool calls awaiting DM decision |
| narration | str | append-join | accumulated narration for this turn |
| roster | list | replace | compact PC summaries (HP/status/level) |
| encounter | Optional[dict] | overwrite | active encounter state |
| recent_chat | list | append | sliding window of {role, text, ts} |
| recent_events | list | append | recent event-log entries |
| dm_instruction | str | overwrite | DM steer folded into context (harness.md section 9) |
| done | bool | overwrite | loop finished |
| turn_count | int | increment | iterations this run |

Reducer note: use `operator.add` for append reducers; a custom `replace` reducer (`def replace(_prev, new): return new`) for roster/encounter/objective/response_tools/pending_approvals/phase/turn_actor; plain assignment semantics for scalars.

**Kickoff gate.** The harness does not drive game state while `phase == OPEN`. In OPEN the LLM may only build/adjust the roster and answer questions; it must not start encounters or mutate session/world state. The phase moves to ACTIVE when the backend calls `session.create` (the engine now has an active session). While phase != ACTIVE, should_continue returns 'publish', so the loop never routes to execute_tools - in OPEN the LLM may only narrate/intake (answer questions); character/roster persistence during intake is handled by the backend intake flow, not the game-state tool loop. The game-state tool loop (execute_tools / await_dm_decision / apply_dm_decision) runs only while ACTIVE. `turn_actor` is set at intake by the backend membership map. `roster` and `encounter` are refreshed from the engine in `assemble_context`, so the whole State is a transient per-run cache - never a checkpointed source of truth.

## 4. Nodes

1. **assemble_context** - reads raw state (recent_chat, roster, encounter, events, dm_instruction), builds `context`, refreshes `roster`/`encounter` from session state via engine queries. Idempotent; runs before every LLM call so context is always fresh.
2. **llm_node** - calls the LLM adapter with system prompt + `context` + tool schema (tool-contract.md). Normalizes output into `last_response` ({narration, tools}), sets `response_tools`, appends narration to `narration`, sets `objective`.
3. **execute_tools** - iterates `response_tools`. For each: determine tier (per-argument, per harness.md section 8). Auto/notify -> execute via MCP client now, append result (or a structured error) to `tool_results`. Gated -> move to `pending_approvals`. Clears `response_tools`. MCP exceptions are captured as structured errors here (never crashes); a dead subprocess triggers redrive (harness.md section 14).
4. **should_continue** - conditional edge function (section 6). Not a node; it routes.
5. **await_dm_decision** - when `pending_approvals` is non-empty, calls `graph.interrupt()` and pauses until the DM decides (approve/decline). Resumes into apply_dm_decision.
6. **apply_dm_decision** - post-resume: consumes either a plain `approval` or a `steer`-as-decision signal. For each pending approval, execute approved gated tools via MCP (append to tool_results), discard declined; for an edit decision re-run the tool with the edit instruction. Clears pending_approvals. Loops back to assemble_context.
7. **publish** - finish node: assemble the turn narration = LLM text blocks + any engine `narration_hint`s collected in `tool_results` (narration ownership: LLM owns story narration, engine owns state; hints are mechanical only), publish it to chat, update UI state (roster/encounter) in the backend, set done.

## 5. Topology

```
START -> assemble_context -> llm_node -> should_continue
should_continue --response_tools--> execute_tools -> assemble_context   (loop)
should_continue --pending_approvals--> await_dm_decision -> apply_dm_decision -> assemble_context  (loop)
should_continue --end--> publish
```

assemble_context is entered at START and after every execute_tools / apply_dm_decision, so context is rebuilt each iteration.

## 6. Conditional edge logic

should_continue(state):
- if state.phase != "ACTIVE": return "publish"   # kickoff gate: no game-state tool execution while OPEN/CLOSED (harness.md section 5)
- if state.done: return "publish"
- elif state.pending_approvals: return "await_dm_decision"
- elif state.response_tools: return "execute_tools"
- else: return "publish"

The loop terminates when the LLM emits only narration (empty response_tools, no pending approvals), or when max_iterations is reached.

## 7. Approval / interrupt flow (gated changes)

This is where approval tiers become real (harness.md section 8).

- execute_tools routes gated tools to pending_approvals instead of running them.
- should_continue sees pending_approvals non-empty -> await_dm_decision -> graph.interrupt() pauses the run, returning control to the host with the pending decision request.
- The DM decides via a dedicated channel (approve / decline / optionally edit). The decision arrives as input on resume.
- apply_dm_decision executes approved tools, discards declined, then loops back through assemble_context -> llm_node so the result informs the next pass.

Interrupts require a persistent checkpoint store so the run is resumable after pause. Use an SQLite checkpoint store (SQLiteCheckpointStore) for v1.

## 8. Concurrency and checkpointing

- v1 invariant: one room, no parallel requests. The backend guarantees a single active graph invocation per deployment via a simple lock/flag. This makes the turn queue/hard concurrency guard unnecessary now - do not build it yet.
- LangGraph itself does not serialize concurrent invocations; the lock is enforced at the backend boundary, before invoke() is called.
- Checkpoint store persists state across turns and enables interrupt resume.

## 9. LLM adapter and tool binding

Two paths; recommend native.

- **Native tool calling (recommended)**: llm_node uses `llm.bind_tools(tools)` and LangGraph's structured tool_use blocks. LangGraph handles the loop and result feeding; most reliable. The prompt-strategy.md envelope maps onto this: narration = text content, tools = tool_use blocks.
- **Raw prompt/response parsing (fallback)**: llm_node parses the JSON envelope from prompt-strategy.md literally. More work, more fragile parsing, but keeps full control over output shape.

Recommend native for v1; keep the envelope as the normalized internal shape so switching paths is contained in llm_node.

## 10. Safety bounds

- max_iterations set on the graph to bound runaway loops (system-overview.md section 8).
- Per-argument tier registry enforces approval before gated commits.
- assemble_context trims recent_chat/recent_events to their windows (never raw full history).
- Resilience (harness.md section 14): an `error` State field records stage/message; LLM timeouts retry with backoff, MCP exceptions become structured results, dead subprocesses are redriven, hanging interrupts are reaped, and max_iterations forces a clean hard stop.

## 11. Open questions (for v1 design)

- Exact reducer set and whether roster/encounter are queried from the engine each turn or cached in state. RESOLVED: roster/encounter are queried from the engine each turn in `assemble_context`; State is a transient per-run cache, never a checkpointed source of truth.
- Whether DM steer (dm_instruction) should also be able to veto/modify pending tools, or only fold into context. RESOLVED: steer can veto/edit pending gated tools, routed through the approval round-trip (veto -> decline; edit -> re-run with the steer text as edit); while a gate is open, steer is consumed as a decision and is NOT folded as context (harness.md section 9).
- Whether publish should send narration incrementally (streaming) or as one message per turn.
- Checkpoint store TTL / cleanup for completed sessions.
