# Frontend

The dumb-pipe frontend. It renders wire messages and sends wire messages
back. It has no game logic, no game state, and cannot call engine tools.

Current state:

- The CLI frontend is shipped at `frontend/cli/` (a stdlib-only Python REPL
  dumb pipe).
- The web frontend is designed (see `docs/mvp/frontend-web.md`) and pending
  implementation.

Transport: SSE (GET /sse/{conn_id}) + POST /inbound, per
`docs/mvp/frontend-api.md` (the wire contract). The WebSocket transport
exists in code but is not mounted.

This folder marks the three-piece layout:

- `engine/` - MCP game server (the 16 tools).
- `backend/` - harness (drives the engine, runs the loop, owns room state).
- `frontend/` - dumb-pipe UI.