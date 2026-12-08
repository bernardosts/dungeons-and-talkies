# Dungeons & Talkies

A three-piece AI Dungeon Master platform. The **engine** is an MCP game
server exposing 16 v1 tools (world, session, character, NPC, encounter, dice)
over a filesystem-backed store. The **backend** is a harness that runs the
LLM turn loop (LangGraph), owns room/session state, and serves a wire protocol
to clients; it drives the engine strictly as an MCP client over stdio. The
**frontend** is a dumb-pipe chat UI planned on top of that wire protocol.

## Architecture and status

| Piece       | Role                                                                  | Status                    |
|-------------|-----------------------------------------------------------------------|---------------------------|
| `engine/`   | MCP game server: 16 v1 tools, stdio transport, filesystem store        | Complete                  |
| `backend/`  | Harness: LangGraph turn loop, room/session state, wire layer (HTTP/SSE + WS) | Complete, integration-tested |
| `frontend/` | Dumb-pipe chat UI: renders wire messages, sends them back, no game logic | NOT built yet (folder holds only a README); this is the next work surface |

Locked flow:

```
frontend -> backend harness -> MCP engine (stdio) -> filesystem store
```

The backend never imports the engine package; it spawns
`python -m engine.main` as a subprocess and talks MCP JSON over stdio
(`backend/engine_client.py`). The backend owns chronicle state (room phases,
turn buffer, LangGraph checkpoints); the engine owns world/entity state.

## Repository layout

- `engine/` - MCP game server (core store/persistence + MCP tool layer).
- `backend/` - harness backend (engine client, room state, wire layer, LangGraph harness, host server).
- `frontend/` - reserved for the chat UI; not yet implemented.
- `tests/` - pytest suite (engine unit/integration + backend harness/wire tests).
- `docs/` - design docs; `docs/INDEX.md` is the map, `docs/mvp/` the scoped specs.
- `pyproject.toml` - single installable package (packages: `engine`, `backend`).
- `secrets/` - gitignored local material (LLM key etc.); never read by code directly.

## Install

Requires Python >= 3.11.

```bash
pip install -e .        # runtime deps
pip install -e ".[dev]" # + pytest, pytest-asyncio, ruff, mypy
```

The project virtualenv (`.venv/`) is NOT auto-activated: every command below
assumes you either activate it or call `.venv/bin/...` explicitly.

## Run the engine

The engine is a stdio MCP server; it is normally launched as a subprocess by
the backend. To run it standalone:

```bash
.venv/bin/python -m engine.main
```

It reads/writes entity files under the data directory (see "Data directory"
below, default `./dnt-data/`, overridable via `DNT_DATA_DIR`). Being a stdio
server, it exits when its stdin closes.

## Run the backend

There is a single-process entry point:

```bash
.venv/bin/python -m backend.main
```

This starts the uvicorn-served app with routes `/sse` (server events),
`/inbound` (client messages, HTTP POST) and `/health`, on `DNT_HOST`
(default `0.0.0.0`) and `DNT_PORT` (default `8000`). It spawns the engine
subprocess itself over stdio.

The LLM is an OpenRouter-compatible endpoint configured through environment
variables (`backend/harness/llm_adapter.py`): `OPENROUTER_BASE_URL`,
`OPENROUTER_API_KEY`, `LLM_MODEL`. If any is missing, the backend still boots
with a no-env fallback adapter; a turn then fails gracefully at LLM-call time
instead of crashing boot.

## Wire contract / docs

- `docs/mvp/frontend-api.md` - the frontend entry point: standalone,
  code-free reference for the wire protocol (connection lifecycle, all client
  messages and server events, exact wire shapes). Generated from shipped code
  and round-trip verified; keep it updated in the same unit as any wire change.
- `docs/INDEX.md` - documentation map and reading order.
- `docs/mvp/` - the scoped design specs (scope, harness, host bootstrap,
  wire endpoints, tool contract, and others).

## Engine tools (v1)

The engine exposes 16 v1 MCP tools across six modules (world, session,
character, npc, encounter, dice). Each takes a flat JSON object and returns a
plain-dict envelope (`{status, ...}` or `{error: {code, message}}`). The full
argument/response spec is in `docs/mcp-interface.md`; the tool modules live in
`engine/mcp/tools/`.

## Tests and lint

Run from the repo root, using the project venv explicitly:

```bash
.venv/bin/python -m pytest        # 693 tests (engine + backend)
.venv/bin/ruff check backend/ tests/
```

Note: the venv is not auto-activated. Ruff has no config file in the repo;
it is invoked ad hoc with the dev extra installed (it currently passes).

## Data directory

The engine keeps state in a filesystem-backed store rooted at `DNT_DATA_DIR`
(default `./dnt-data/`, created on demand; the backend passes its own resolved
root down to the spawned engine via the environment). Each entity writes to
its own subdirectory:

```
<data-dir>/
  worlds/*.md        # world definitions
  characters/*.md    # character definitions
  npcs/*.md          # NPC definitions
  sessions/*.json    # session state
  sessions/encounters/*.json   # active encounter state
```