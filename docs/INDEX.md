# Documentation Index

> The design documentation for Dungeons & Talkies (D&T), an MCP server that powers an AI Dungeon Master for RPG sessions.
> Read order: brainstorm -> architecture -> data-model -> mcp-interface -> docs/mvp/system-overview.md (scoped deliverables).

## Design Phase

| File | Purpose | When to read |
|------|---------|--------------|
| [brainstorm.md](brainstorm.md) | Origin session: the problem, the solution, technology stack decisions, long-term feature list, open questions. | First. Gives the "why" and the big-picture constraints. |
| [architecture.md](architecture.md) | High-level architecture, core engine modules (World/Session/Dice/Template/Persistence/Event Log), the `SystemAdapter` protocol, full tool/resource tables, planned directory tree. | When you need to understand how the engine is structured and how systems plug in. |
| [data-model.md](data-model.md) | Full schema for all six entities (World, Session, Character, NPC, Adventure, Encounter), the generic key-value attribute system, event log, template data model, file naming. | When you need exact fields, types, required/optional markers, or on-disk layout. |
| [mcp-interface.md](mcp-interface.md) | Complete MCP spec: every Tool (arguments + responses), Resource URIs, error codes, transport. | When implementing or consuming the MCP contract. |

## MVP Deliverables

Folder `mvp/` holds the scoped deliverables for the first version. Each is a self-contained slice of the design.

| File | Status | Purpose |
|------|--------|---------|
| [scope.md](mvp/scope.md) | LOCKED | Engine MVP: the 16-tool vertical slice (world/session/character/NPC + minimal encounter + dice), in/out of scope, and the model-discipline risk it mitigates. This is the deliverable the harness drives against. |
| [harness.md](mvp/harness.md) | LOCKED | Interface/harness MVP: the chat app contract (registration/identity, room model, session-kickoff states, event loop, context payload, approval tiers, DM steer channel, narration layer, character visibility) plus the frontend <-> backend wire contract. This is what drives the engine. |
| [system-overview.md](mvp/system-overview.md) | LOCKED | High-level architecture of the whole MVP: the three pieces (engine, backend+harness, frontend), the harness/engine boundary, the bounded LLM loop, transport/process model, and safety constraints. Read this to see how all pieces fit together. |
| [frontend-api.md](mvp/frontend-api.md) | IMPLEMENTED | Standalone, code-free API reference for the FRONTEND chat app: HTTP/SSE connection lifecycle, all 12 client messages and 7 server events with exact wire shapes, seq/anchoring rules, a verified happy-path frame sequence, and known limitations. Generated from the shipped code at `48b2aa7`; any wire/backend change must update this doc in the same unit. |
| [frontend-web.md](mvp/frontend-web.md) | DESIGN | Web frontend design spec: multi-player browser app (DM + up to 4 players, one room, invite-code join). Stack React+Vite+TS+Tailwind+Radix+framer-motion; separate static origin over SSE+POST; dumb-pipe boundary; encodes the GAP-1 backend DM-gate ruling (run_turn/approval DM-only) as a separate backend unit. Design ratified; implementation Units 1-5 pending. |

### Harness Implementation Specs

Design specs that provide raw material for coding the harness. Status reflects implementation progress against these specs.

| File | Status | Purpose |
|------|--------|---------|
| [prompt-strategy.md](mvp/prompt-strategy.md) | NOT IMPLEMENTED | The configurable system prompt (role, tool-vs-narration discipline, few-shot flow, output envelope). Prompt-as-data: approaches (strict/balanced/guided) selectable via config with hot-reload, so you can test driving strategies without code changes. System-prompt wiring lives in `backend/harness/turn_graph.py`; config-selectable approaches are pending per the doc's open v1 questions. |
| [tool-contract.md](mvp/tool-contract.md) | PARTIAL | Per-tool contract for LangGraph: when-to-use guidance, JSON schema, return shape, error codes, and approval tier. Bridges mcp-interface.md to executable tool calling. Approval tiers are implemented in `backend/harness/tiers.py`; per-tool JSON schema and binding in the graph follow this spec. |
| [langgraph-design.md](mvp/langgraph-design.md) | IMPLEMENTED | The graph itself: shared State schema (with reducers), nodes, conditional edges, the loop topology, and the DM-approval/interrupt flow. Implemented as `backend/harness/turn_graph.py`. Closes the harness design with all raw material ready. |
| [room-player.md](mvp/room-player.md) | NOT IMPLEMENTED | Target-state spec for the Player and Room objects (token identity, ownership, uniqueness rulings, durable event shape, failure flows). Design CLOSED (GAP-2); consumed by the host-bridge, connection-registry, and dispatch-reaper specs. |
| [connection-registry.md](mvp/connection-registry.md) | NOT IMPLEMENTED | Target-state spec for the connection registry and token identity: reduced Connection record, frozen registry interface, auth handshake, teardown semantics, security failure flows. Design CLOSED (GAP-2). |
| [host-bridge.md](mvp/host-bridge.md) | NOT IMPLEMENTED | Target-state spec for the host bridge handler flows (create/join/auth/resume/leave) under token identity, emission discipline, and the wire-contract deltas for the `frontend-api.md` truth-up. Design CLOSED (GAP-2). |
| [dispatch-reaper.md](mvp/dispatch-reaper.md) | NOT IMPLEMENTED | Target-state spec for the dispatch-layer residual contract (auth gate ladder, is_dm resolver, inbound 400) and the DM-absent gate semantics (30 s auto-decline reaper, Option A ruled). Design CLOSED (GAP-2). |

## Implementation Status

| Piece | Status | Where |
|-------|--------|-------|
| Engine (MCP server) | COMPLETE | branch `feature/mcp-engine-v1`, merged at `0f57b3a`; 16 v1 tools, state machine + persistence + event log, stdio transport. |
| Backend state machine (Units 1-2) | COMPLETE | `backend/room_session.py`, `backend/turn_buffer.py`, ... |
| Wire layer (Unit 3, WS/SSE) | COMPLETE | `backend/wire/` (`dispatch.py`, `ws_transport.py`, `sse_transport.py`, ...). |
| [wire-endpoints.md](mvp/wire-endpoints.md) | IMPLEMENTED | Authoritative endpoint reference for every wire message/event as implemented in `backend/wire/` (schemas, routing, gate/role guards, transport framing). Code-derived; the producer layer (host bridge control path merged at `a68b0f6` + graph-output emission seam HB1 at `0105dbf`). Read this to build a client against the protocol.
| Harness loop (Unit 4) | COMPLETE | `backend/harness/turn_graph.py` plus checkpoint store, LLM adapter, and tiers. |
| Mid-turn CANCEL flow (Unit 5) | COMPLETE | `backend/harness/turn_bookkeeping.py`, `abort.py`, `cancel.py`, and the `__canceled__` terminal routing in `turn_graph.should_continue`. |
| Host / dispatcher (Unit 6 / H2) | COMPLETE | `backend/harness/dispatcher.py` plus `host_run_handle.py`. Merged at `cf8a7ca`. |
| Host bridge control path (HB0) | COMPLETE | `backend/host_bridge.py` - registers a real handler per DispatchAction on each WebSocketSession (RUN_TURN, APPROVAL, CANCEL, CHAT_APPEND, UNKNOWN); sync handlers schedule async dispatcher primitives as tasks. Merged at `a68b0f6`. The graph-output emission seam (HB1) is implemented and merged at `0105dbf`. |
| Host bridge output emitter (HB1) | COMPLETE | `backend/host_bridge.py` + `backend/harness/turn_graph.py` + `backend/harness/dispatcher.py`. Injects a wire-free emitter sink into the turn graph so graph-produced narration/events reach the transport. llm_node emits narration incrementally; dispatcher emits one pending_approval per held approval on gate-open before parking; publish emits turn_complete. HostBridge.emit() owns all event_type->WireMessage mapping and seq assignment; harness code never imports `backend.wire`. Merged at `0105dbf`. |
| Frontend (chat app) | CLI SHIPPED; WEB DESIGNED | CLI frontend shipped at `frontend/cli/` (Python REPL over SSE+POST); web frontend designed per `docs/mvp/frontend-web.md`, implementation pending. |

## Adversarial Review

| File | Status | Purpose |
|------|--------|---------|
| [scope.md](mvp/scope.md) | COMPLETE | Engine MVP scope (what the engine builds, what it does not). |

## Status

- Design phase: complete.
- Engine: implemented and merged (`0f57b3a`); 16 v1 tools, state machine + persistence + event log, stdio transport.
- Harness: built from scratch in ordered Units (1-6), all merged to `master` at `cf8a7ca`. The LangGraph loop, mid-turn cancel flow, and host dispatcher are complete. The host bridge control path (HB0) is merged at `a68b0f6`; the graph-output emission seam (HB1) is next.
- Wire layer (WebSocket/SSE): complete.
- Frontend (chat app): CLI frontend shipped at `frontend/cli/` (Python REPL over SSE+POST); web frontend designed (`docs/mvp/frontend-web.md`), implementation pending.
- Full suite green (328 passed), ruff clean, ASCII clean. See `CONTINUATION_PROMPT.md` for per-unit history and the next immediate step.
