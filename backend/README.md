# Harness backend

The harness is the backend layer of Dungeons & Talkies. It owns room/session
state and drives the engine (the MCP game server in `../engine`) strictly over
MCP stdio - it never imports the engine and never keeps its own game state.

Responsibilities (see `docs/mvp/harness.md`):

- Run the LangGraph loop (`assemble_context` -> `llm_node` -> `execute_tools`
  -> `should_continue` -> `publish`) for one turn at a time.
- Hold the per-room lock so exactly one graph drives engine state at a time.
- Own the per-room turn BUFFER: player `chat` lines accumulate here and a DM
  `run_turn` flushes them as one round.
- Serve the frontend over the wire contract (WebSocket / SSE).

Layout (built one unit at a time per the localdev pipeline; all merged to `master`).

State + engine client (`backend/`):

- `engine_client.py` - spawn the engine subprocess and drive it over MCP stdio.
- `room_session.py` - room/session state machine (phases, buffer; source of truth for the chronicle).
- `turn_buffer.py` - per-room turn buffer: player `chat` lines accumulate; a DM `run_turn` flushes one round.
- `session_state.py`, `room_lock.py` - session state and the per-room thinking lock.

Wire layer (`wire/`, Unit 3, WebSocket / SSE):

- `dispatch.py` - routes an inbound message to a `DispatchAction` (e.g. `CANCEL`, `RUN_TURN`) and returns a `RouteResult`.
- `ws_transport.py`, `sse_transport.py` - WebSocket and SSE transports serving the frontend over the wire contract.
- `messages.py`, `seq.py`, `session_registry.py`, `replay.py` - additional wire-layer support modules.

Harness (`harness/`, Units 4-6):

- `turn_graph.py` - Unit 4: the LangGraph graph (State with reducers, nodes, conditional edges, `should_continue`, DM-approval/interrupt flow).
- `checkpoint_store.py`, `llm_adapter.py`, `tiers.py` - Unit 4: checkpoint persistence, LLM endpoint abstraction, approval tiers.
- `turn_bookkeeping.py` - Unit 5: tracks canceled / non-replayable turn seqs per room.
- `abort.py`, `cancel.py` - Unit 5: abort seams (cooperative `request_drain`, gate-pause `mark_canceled`) and cancel orchestration (`handle_cancel`).
- `dispatcher.py`, `host_run_handle.py` - Unit 6 / H2: the host dispatcher (turn locks, per-turn bookkeeping + control, interrupt-resume via RunControl drain, reaper auto-decline on stuck gates, cooperative cancel) and the `RunHandle` that maps the dispatcher-owned `RunState` into the cancel contract.
