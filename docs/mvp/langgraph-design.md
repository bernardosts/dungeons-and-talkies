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
| narration | str | replace | accumulated narration for this turn; `llm_node` rebuilds the full list each pass, so `replace` (not append) avoids duplicating narration on loop |
| roster | list | replace | compact PC summaries (HP/status/level) |
| encounter | Optional[dict] | overwrite | active encounter state |
| recent_chat | list | replace | sliding window of {role, text, ts} (inert unless a node begins writing it) |
| recent_events | list | replace | recent event-log entries; seeded at run start by the dispatcher from the event-log tail (DM-relevant kinds, last 20; degrades to [] on failure) - no longer inert |
| dm_instruction | str | overwrite | DM steer folded into context (harness.md section 9) |
| dm_decision | dict | overwrite | DM gate decision {action, approval_id, edits?} carried in State before resume; the host injects it via aupdate_state (section 7) |
| done | bool | overwrite | loop finished |
| turn_count | int | increment | iterations this run |
| incremental_summary | str | overwrite | running chronicle summary, refreshed after each turn (the continuity anchor fed back into context; harness.md section 7) |

Reducer note: use `operator.add` for append reducers (tool_results); a custom `replace` reducer (`def replace(_prev, new): return new`) for roster/encounter/objective/response_tools/pending_approvals/phase/turn_actor/narration/recent_chat/recent_events; plain assignment semantics for scalars.

**Kickoff gate.** The harness does not drive game state while `phase == OPEN`. In OPEN the LLM may only build/adjust the roster and answer questions; it must not start encounters or mutate session/world state. The phase moves to ACTIVE when the backend calls `session.create` (the engine now has an active session). While phase != ACTIVE, should_continue returns 'publish', so the loop never routes to execute_tools - in OPEN the LLM may only narrate/intake (answer questions); character/roster persistence during intake is handled by the backend intake flow, not the game-state tool loop. The game-state tool loop (execute_tools / await_dm_decision / apply_dm_decision) runs only while ACTIVE. `turn_actor` is set at intake by the backend membership map. `roster` and the active encounter are refreshed from the engine in `assemble_context`, so the whole State is a transient per-run cache - never a checkpointed source of truth.

## 4. Nodes

1. **assemble_context** - reads raw state (recent_chat, roster, encounter, events, dm_instruction), builds `context`, refreshes `roster` and the active encounter from session state via engine queries (the encounter goes through the typed `active_encounter` seam, which resolves the session's `current_encounter_id` internally; null when none is active, seeded value kept on engine error). Idempotent; runs before every LLM call so context is always fresh.
2. **llm_node** - calls the LLM adapter with system prompt + `context` + tool schema (tool-contract.md). Normalizes output into `last_response` ({narration, tools}), sets `response_tools`, appends narration to `narration`, sets `objective`.
3. **execute_tools** - iterates `response_tools`. For each: determine tier (per-argument, per harness.md section 8). Auto/notify -> execute via MCP client now, append result (or a structured error) to `tool_results`. Gated -> move to `pending_approvals`. Clears `response_tools`. MCP exceptions are captured as structured errors here (never crashes); a dead subprocess triggers redrive (harness.md section 14).
4. **should_continue** - conditional edge function (section 6). Not a node; it routes.
5. **await_dm_decision** - when `pending_approvals` is non-empty, raises `GraphInterrupt([Interrupt(value)])` (node-raise; LangGraph 1.2 has no `graph.interrupt()`) and pauses until the DM decides (approve/decline/edit). `ainvoke` returns the state with the interrupt captured under the `__interrupt__` key. Resumes into `apply_dm_decision` via `aupdate_state(config, {"__interrupt__": True}, as_node="await_dm_decision")` followed by `ainvoke(None, config)` (resume input is `None`; the decision is carried in a channel, not resume input).
6. **apply_dm_decision** - post-resume: reads the DM decision captured in the channel before resume (approve / decline / edit). For each pending approval, execute approved gated tools via MCP (append to tool_results), discard declined; for an edit decision re-run the tool with the edit instruction. Clears pending_approvals. Loops back to assemble_context.
7. **publish** - finish node: emit ONLY the final closing narration (if any), update UI state (roster/encounter) in the backend, set done. It does NOT assemble, accumulate, or batch narration - that was resolved to incremental streaming (section 6, request-lifecycle.md section 11, harness.md section 6). Every pass's narration and every tool result's state change were already pushed live per-pass; publish emits nothing but the closing line (if any). The engine returns structured results only (no narration_hint); the LLM narrates lifecycle events from the structured results in context (narration ownership: LLM owns story narration, engine owns state). A mid-turn CANCEL aborts the graph rather than publishing the turn (designed behavior; implemented by Unit 5 + host dispatcher at `cf8a7ca`): publish is NOT invoked, every gated state change the LLM attempted is rolled back (held in interrupt, so nothing gated commits) while notify-tier changes remain committed per the tier model (harness.md section 8), and nothing is published (see request-lifecycle.md section 3.3).

**Cancel (mid-turn).** The DM can cancel a running graph at any time. CANCEL ABORTS the running graph/loop (publish is not invoked), releases the per-room lock, rolls back every gated state change the LLM attempted (held in interrupt, so never committed; notify-tier changes remain committed per harness.md section 8), preserves the turn BUFFER, and excludes the canceled turn from deterministic replay (not replayable/redriven - harness-side bookkeeping marks it aborted, keyed to turn seq). This is the DM's only mid-turn lever besides resolving a pre-commit gate (harness.md sections 6/9; request-lifecycle.md section 3.3).

## 5. Topology

```
START -> assemble_context -> llm_node -> should_continue
should_continue --response_tools--> execute_tools -> assemble_context   (loop)
should_continue --pending_approvals--> await_dm_decision -> apply_dm_decision -> assemble_context  (loop)
should_continue --end--> publish
```

assemble_context is entered at START and after every execute_tools / apply_dm_decision, so context is rebuilt each iteration.

**Multi-turn loop.** The topology above is one turn; each `run turn` is a fresh graph invocation. Within one session the room lifecycle stays `ACTIVE` across turns (a session exists; see harness.md section 4/5), so the phase field stays `ACTIVE` between invocations and `should_continue` keeps routing to `execute_tools`. The DM starts the next turn by saying `run turn` again, flushing the newly accumulated buffer as the next turn. So across turns the room lifecycle stays `ACTIVE` (a session exists the whole time; it only moves to `CLOSED` when the session ends), with `incremental_summary` carrying continuity across the inter-turn gaps. (The `ACTIVE -> CLOSED -> ACTIVE` shape describes the multi-session room lifecycle - a session ends, the room goes `CLOSED`, a new session starts, the room goes `ACTIVE` - not intra-session turns.) Session creation (`session.create`) happens during intake (harness.md section 5), before the first `run turn`, so the phase is already `ACTIVE` for the first flush.

## 6. Conditional edge logic

should_continue(state):
- if state.phase != "ACTIVE": return "publish"   # kickoff gate: no game-state tool execution while OPEN/CLOSED (harness.md section 5)
- if state.done: return "publish"
- elif state.pending_approvals: return "await_dm_decision"
- elif state.response_tools: return "execute_tools"
- else: return "publish"

The loop terminates when the LLM emits only narration (empty response_tools, no pending approvals), or when max_iterations is reached.

Streaming: each pass's narration and each tool result's state change are emitted to the
frontend as they are produced (incremental, not batched at publish). See request-lifecycle.md section 11.

**Cancel during a gate-pause:** a CANCEL issued while a run is paused at the pending gate (await_dm_decision / interrupt) aborts the pending gate resolution - the interrupt is NOT resumed and no resume path is taken (see request-lifecycle.md section 3.3).

## 7. Approval / interrupt flow (gated changes)

This is where approval tiers become real (harness.md section 8).

- execute_tools routes gated tools to pending_approvals instead of running them.
- should_continue sees pending_approvals non-empty -> await_dm_decision, which raises `GraphInterrupt([Interrupt(value)])` to pause the run and return control to the host with the pending decision request.
- The DM decides via the `dm_decision` State field (approve / decline / optionally edit). The decision is captured in that field **before** resume: the host calls `aupdate_state(config, {"__interrupt__": True, "dm_decision": {"action": "approve", "approval_id": <id>[, "edits": {...}]}})` -- the resume value clears the pause (`__interrupt__: True`) and simultaneously carries the decision in `dm_decision` (LangGraph 1.2 does not carry resume input). `apply_dm_decision` reads `dm_decision` from that channel after `ainvoke(None, config)`.
- apply_dm_decision executes approved tools, discards declined, then loops back through assemble_context -> llm_node so the result informs the next pass.
- The interrupt/resume cycle does not stop incremental streaming of results already produced; results emitted before the gate stay pushed live.

Interrupts require a persistent checkpoint store so the run is resumable after pause. Use an SQLite checkpoint store (SQLiteCheckpointStore) for v1.

## 8. Concurrency and checkpointing

- v1 invariant: one room, no parallel requests. The backend guarantees a single active graph invocation per room via a per-room lock/flag **that is held across the whole run, including the interrupt/resume cycle** (it is NOT released on interrupt - see request-lifecycle.md section 5). This lock is the hard invariant; it is built.
- The per-room turn BUFFER is the behavior that satisfies the invariant under async load (3-4 players): incoming `chat` lines accumulate in the buffer while a run is in progress and are flushed into ONE round on `run_turn`. The lock and the buffer are BOTH built; the lock is the guarantee, the buffer is the behavior (reconciles harness.md section 6 with request-lifecycle.md section 4).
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

- Exact reducer set and whether roster/encounter are queried from the engine each turn or cached in state. RESOLVED: roster and the active encounter are queried from the engine each turn in `assemble_context` (the encounter via the typed `active_encounter` seam); State is a transient per-run cache, never a checkpointed source of truth.
- Whether DM steer (dm_instruction) should also be able to veto/modify pending tools, or only fold into context. RESOLVED: steer can veto/edit pending gated tools, routed through the approval round-trip (veto -> decline; edit -> re-run with the steer text as edit); while a gate is open, steer is consumed as a decision and is NOT folded as context (harness.md section 9).
- Whether publish should send narration incrementally (streaming) or as one message per turn. RESOLVED: incrementally (streaming). Per-pass narration and per-tool-result state changes are pushed live; publish emits only the closing narration (request-lifecycle.md section 11, harness.md section 6).
- Checkpoint store TTL / cleanup for completed sessions.
- CANCEL (mid-turn abort): DONE (Unit 5, merged at `cf8a7ca`). The DM's only mid-turn lever besides resolving a pre-commit gate is CANCEL: CANCEL ABORTS the running graph and releases the per-room lock, rolling back every GATED state change the turn attempted (held in interrupt, so never committed; notify-tier changes remain committed per harness.md section 8), preserves the buffered round, and excludes the canceled turn from replay (not replayable/redriven - harness-side bookkeeping marks it aborted, keyed to turn seq). IMPLEMENTATION DONE (Unit 5, merged at `cf8a7ca`): `backend/harness/cancel.py` + `dispatcher.py` implement it - dispatch routes `cancel` to DispatchAction.CANCEL, the dispatcher drains/aborts the graph and releases the per-room lock in `finally`, and gated rollback is wired into the harness loop. See request-lifecycle.md section 3.3 (and harness.md sections 6/9).
