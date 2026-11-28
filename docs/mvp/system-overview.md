# MVP System Overview - Dungeons & Talkies

> Status: IN DESIGN
> Date: 2025-09-17
> High-level architecture of the first deliverable. It has three pieces: an MCP server (engine), a backend (state + harness), and a chat frontend. Companion docs: scope.md (engine), harness.md (interface).

## 1. The three pieces

| Piece | Responsibility | Nature |
|-------|----------------|--------|
| **MCP Server** | Execute tools atomically, persist state, keep the event log. Deterministic. | Engine - "remembers everything" |
| **Backend** | Own room/session state machine AND run the graph execution harness (the LLM loop) on top of that state. | State + orchestration |
| **Frontend** | Pipe player messages in, render narration and UI state, capture DM steer input. | Dumb pipe + rendering |

## 2. System topology

```
[Chat frontend]
   player text  --------------------> [Backend]
   DM steer input -------------------> [Backend]
   <------------------- narration (rendered prose)
   <------------------- UI state (roster, character pane, room status)

[Backend]
   - Room/session state machine  (source of truth for the chronicle)
   - Graph execution harness (LLM loop):
       context assembly -> LLM call -> tool-call emit -> MCP transport -> engine execute -> results -> repeat until done
   - MCP client --------MCP protocol (stdio or SSE)------> [MCP Server / engine]

[MCP Server / engine]
   tools: world / session / character / npc / encounter / dice
   persistence: Markdown + JSON, append-only event log
```

## 3. The critical boundary: harness vs engine

- The **engine executes** a tool call atomically and reports what happened. It does NOT orchestrate anything.
- The **harness decides what to do next** - it runs the bounded loop that drives the engine.
- The harness lives in the backend, on top of the state machine. Do NOT put the LLM loop inside the MCP server: a deterministic executor must not carry nondeterministic orchestration.

The backend talks to the engine over MCP protocol (stdio or SSE), not by importing it. This keeps the engine independently usable and preserves the boundary.

## 4. The graph execution harness (the loop)

Triggered by one player message, it is a BOUNDED loop:

1. Player message arrives at the backend; it is enqueued (see concurrency guard, section 8).
2. Context assembled from room state + recent-chat window + roster HP/status + active encounter + recent events. Never full raw history.
3. LLM called with system prompt + tool schema. The prompt enforces what counts as a tool action vs free narration.
4. LLM emits narration text and/or one or more tool calls.
5. Tool calls are executed via the MCP client against the engine. Gated changes (section 8 of harness.md) are queued for DM approval before commit.
6. Results are fed back into the loop context. Repeat until the LLM signals done OR a step budget is reached.
7. Narration is published to chat; UI state is updated.

## 5. Transport and process model

- For v1: **same process** for backend + harness (less plumbing; the context it needs is already there). They are distinct modules so the harness can be extracted into its own orchestrator service later without a rewrite.
- The engine runs as a **subprocess** driven over stdio by the backend's MCP client. This keeps the engine portable and independently testable.
- SSE transport is deferred; stdio is the default.

## 6. Engine interface (what the harness calls)

The harness drives the engine purely through the ~16 tools locked in scope.md: world/session/character/npc/encounter/dice. No other integration path exists. Everything the harness needs to change state goes through a tool call.

## 7. Frontend responsibilities

- Send player text and DM steer input to the backend.
- Render narration returned by the harness.
- Render UI state: roster, character pane (own sheet editable; others read-only public fields), room status.
- Do NOT run any graph logic. It is a rendering + transport layer.

## 8. Safety constraints on the loop

- **Step budget / timeout** - bound the loop so an LLM cannot spin forever against the engine on one player message.
- **Concurrency guard** - a turn queue or "DM is thinking" state so two players' messages do not interleave two loops and duplicate narration. One active harness run per room at a time.
- **Gated changes** - meaningful state changes require DM approval before committing (see harness.md section 8).

## 9. Deferred decisions

- MCP transport: stdio (default) vs SSE.
- LLM substrate: provider, model, key, cost, latency.
- Multi-world / multi-room / IDs / auth.
