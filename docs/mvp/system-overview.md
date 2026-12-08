# MVP System Overview - Dungeons & Talkies

> Status: IN DESIGN
> Date: 2025-09-17
> High-level architecture of the first deliverable. It has three pieces: an MCP server (engine), a backend (state + harness), and a chat frontend. Companion docs: scope.md (engine), harness.md (interface).

## 1. The three pieces

| Piece | Responsibility | Nature |
|-------|----------------|--------|
| **MCP Server** | Execute tools atomically, persist state, keep the event log. Deterministic. | Engine - "remembers everything" |
| **Backend** | Own the room lifecycle machine (membership + OPEN/ACTIVE/CLOSED) AND run the graph execution harness (LangGraph). Game entities and the event log are owned by the engine, not the backend. | Room state + orchestration |
| **Frontend** | Pipe player messages in, render narration and UI state, capture DM steer input. | Dumb pipe + rendering |

## 2. System topology

```
[Chat frontend]
   player text  --------------------> [Backend]
   DM steer input -------------------> [Backend]
   <------------------- narration (rendered prose)
   <------------------- UI state (roster, character pane, room status)

[Backend]
   - Room lifecycle machine  (membership + OPEN/ACTIVE/CLOSED; NOT game entities)
   - LangGraph harness:
       context assembly -> LLM call -> tool-call emit -> MCP transport -> engine execute -> results -> loop until done
   - LLM adapter (abstract endpoint) -------------------> [LLM endpoint]
   - MCP client --------MCP protocol (stdio)------------> [MCP Server / engine]
   - subprocess --------stdio ---------------------------> [MCP Server / engine]

[MCP Server / engine]
   tools: world / session / character / npc / encounter / dice
   persistence: Markdown + JSON, append-only event log
   durable source of truth for game entities + event log (backend reads/writes via MCP only)
```

## 3. The critical boundary: harness vs engine

- The **engine executes** a tool call atomically and reports what happened. It does NOT orchestrate anything.
- The **harness decides what to do next** - it runs the bounded loop that drives the engine.
- The harness lives in the backend, on top of the state machine. Do NOT put the LLM loop inside the MCP server: a deterministic executor must not carry nondeterministic orchestration.

The backend talks to the engine over MCP protocol (stdio), not by importing it. This keeps the engine independently usable and preserves the boundary.

## 4. The graph execution harness (LangGraph)

The harness is built as a LangGraph state machine over a shared state object that flows through nodes, rather than a hand-written loop. Nodes are functions that read/update state; edges are control flow; conditional edges branch on the LLM output.

Concrete topology (see langgraph-design.md for the shared State schema and node/edge details):

```
START -> assemble_context -> llm_node -> should_continue
should_continue --response_tools--> execute_tools -> assemble_context   (loop)
should_continue --pending_approvals--> await_dm_decision -> apply_dm_decision -> assemble_context   (loop)
should_continue --end--> publish
```

- **assemble_context**: builds the turn payload from room state + recent-chat window + roster HP/status + recent events. Never full raw history. Refreshes the roster from the engine (character.list); encounter is NOT in the context in V1 (no encounter seam; documented limitation). Idempotent.
- **llm_node**: calls the LLM adapter with system prompt + tool schema. The prompt enforces what counts as a tool action vs free narration. Emits narration text and/or tool calls.
- **execute_tools**: runs tool calls via the MCP client against the engine. Auto/notify tools execute immediately; gated tools move to `pending_approvals`. Results flow back into state.
- **should_continue**: conditional edge (not a node). Routes on phase (kickoff gate: no game-state tool execution while phase != ACTIVE, harness.md section 5), then on pending_approvals/response_tools/done.
- **await_dm_decision**: when `pending_approvals` is non-empty, calls `graph.interrupt()` and pauses until the DM decides (approve/decline/edit).
- **apply_dm_decision**: post-resume; executes approved gated tools, discards declined, re-runs edited tools, then loops back to assemble_context.
- **publish**: emits narration to chat and refreshes UI state.

LangGraph gives the bounded loop, structured shared state, and human-in-the-loop (interrupts) for free - which maps directly onto approval tiers.

## 4.2 LLM substrate: fully abstracted

The LLM is an endpoint behind a single adapter interface (base URL + token + model). Provider/model/key/cost/latency are out of scope - the DM hosts it in v1. The adapter is the only place the harness touches the LLM, so swapping provider or model is a config change, not a code change. LangGraph drives it through its standard LLM calls.

## 5. Transport and process model

- For v1: **same process** for backend + harness (less plumbing; the context it needs is already there). They are distinct modules so the harness can be extracted into its own orchestrator service later without a rewrite.
- The engine runs as a **subprocess** driven over **stdio** by the backend's MCP client. This keeps the engine portable and independently testable. SSE transport is deferred; stdio is the default.

## 6. Engine interface (what the harness calls)

The harness drives the engine purely through the ~16 tools locked in scope.md: world/session/character/npc/encounter/dice. No other integration path exists. Everything the harness needs to change state goes through a tool call.

## 7. Frontend responsibilities

- Send player text and DM steer input to the backend.
- Render narration returned by the harness.
- Render UI state: roster, character pane (own sheet editable; others read-only public fields), room status.
- Do NOT run any graph logic. It is a rendering + transport layer.

## 8. Safety constraints on the loop

- **Step budget** - LangGraph's max iterations bounds the loop so an LLM cannot spin forever against the engine on one player message.
- **Single room, no parallel requests** - v1 serves exactly one room at a time in a controlled test setting. This removes the concurrency guard as a concern for now; there is only one active harness run per deployment. Revisit only when scaling to multiple rooms.
- **Gated changes** - meaningful state changes require DM approval before committing (see harness.md section 8).

## 9. Deferred decisions

- MCP transport: stdio (default) vs SSE.
- LLM substrate: provider, model, key, cost, latency.
- Multi-world / multi-room / IDs / auth.
