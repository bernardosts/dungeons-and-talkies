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

Layout (TBD, built one unit at a time per the localdev pipeline):

- `engine_client.py` - Unit 1: spawn the engine subprocess and drive the tools.
- `room.py` - room session state machine (phases, buffer, lock).
- `wire.py` - WebSocket / SSE dispatcher.
- `loop.py` - the LangGraph graph.
