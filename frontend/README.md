# Frontend

The dumb-pipe frontend (future). It renders wire messages and sends wire
messages back. It has no game logic, no game state, and cannot call engine
tools. It sits in front of the wire contract (WebSocket / SSE) described in
`docs/mvp/harness.md`.

Not yet implemented. This folder marks the three-piece layout:

- `engine/` - MCP game server (the 16 tools).
- `backend/` - harness (drives the engine, runs the loop, owns room state).
- `frontend/` - dumb-pipe UI.
