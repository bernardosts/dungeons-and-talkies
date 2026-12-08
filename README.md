# Dungeons & Talkies

A chat app where a **human DM** runs a 3-4 player D&D 5e session. Players type
what their characters do in the chat; an **LLM rules-engine** adjudicates those
actions per the rules (rolls, damage, success/fail) and narrates the
consequences; a persistent **MCP game engine** tracks every state change and
persists it. The rules-engine LLM is NOT the DM in V1: the human DM narrates the
scene, keeps the pace, and referees gated state changes (docs/mvp/harness.md
section 6). Reconnecting clients replay the persisted events they missed, and
the engine's event log is immutable.

## What it looks like in use

- The DM creates a room and gets an invite code; players join with just a name
  plus that code (identity lives in browser local storage -- no auth).
- Players create characters and type lines like "I attack the goblin" or "I
  search the room". Players never call tools directly -- only the rules-engine
  LLM drives engine state.
- Player chat accumulates in a per-room turn buffer. The DM says "run turn" --
  the only trigger -- which flushes the whole buffer into ONE adjudicated round.
- Gated state changes wait for DM approval (approve / reject / edit) during the
  turn. The DM can steer, or CANCEL, which aborts the running turn and rolls
  back every gated state change.
- Between turns, the DM can also issue direct engine edits (`dm_tool_call`).
- Narration streams back live over the wire (SSE) as the round resolves;
  consequences reach players through that narration; direct `dm_tool_call`
  results come back to the DM as events between turns.

## Architecture at a glance

| Piece       | Role                                                                  | Status                    |
|-------------|-----------------------------------------------------------------------|---------------------------|
| `engine/`   | MCP game server: 16 v1 tools, stdio transport, filesystem store        | Complete                  |
| `backend/`  | Harness: LangGraph turn loop, room/session state, wire layer (HTTP/SSE) | Complete, integration-tested |
| `frontend/` | Dumb-pipe chat UI: renders wire messages, sends them back, no game logic | NOT built yet; this is the next work surface |

```
frontend -> backend harness -> MCP engine (stdio) -> filesystem store
```

The backend never imports the engine package; it spawns `python -m engine.main`
as a subprocess and talks MCP JSON over stdio (`backend/engine_client.py`). The
backend owns chronicle state (room phases, turn buffer, LangGraph checkpoints);
the engine owns world/entity state. The backend IS the product carrier; any
frontend is just one interchangeable dumb pipe against the wire contract.

## Project status

- **Engine: complete.** 16 locked v1 MCP tools across six modules (world,
  session, character, npc, encounter, dice); every mutating tool auto-appends
  an immutable event to the session log.
- **Backend: complete and integration-tested (693 tests).** The
  differentiators, one line each:
  - Turn buffer -- chat accumulates per room; "run turn" flushes one
    adjudicated round; a per-room lock serializes turns without dropping input.
  - Approval tiers -- gated state changes hold for DM approve/reject/edit;
    notify-tier changes commit immediately.
  - Cancel/rollback -- CANCEL aborts the running graph mid-turn and rolls back
    every gated change (held at the interrupt, never committed).
  - Reaper -- a stuck approval gate is auto-declined after a timeout, so one
    absent DM does not block 3-4 async players.
  - Resume/replay -- reconnect with your last-seen `seq` and get everything you
    missed replayed (works on CLOSED rooms too, read-only).
  - `dm_tool_call` -- direct DM engine edits, only between turns; the result
    comes back to the DM as one sender-only event.
- **Frontend: NOT built.** It is the next work surface against the wire
  contract (12 client message types, 7 server event types, round-trip
  verified). Entry point: `docs/mvp/frontend-api.md`, generated from the
  shipped code and kept in sync in the same unit as any wire change.

## Quickstart

Requires Python >= 3.11.

```bash
pip install -e .        # runtime deps
pip install -e ".[dev]" # + pytest, pytest-asyncio, ruff, mypy
```

The project virtualenv (`.venv/`) is NOT auto-activated: every command below
assumes you either activate it or call `.venv/bin/...` explicitly.

Run the engine standalone (normally the backend spawns it as a subprocess):

```bash
.venv/bin/python -m engine.main
```

Run the backend (single-process entry point; it spawns the engine itself):

```bash
.venv/bin/python -m backend.main
```

This serves `/sse` (server events), `/inbound` (client messages, HTTP POST) and
`/health` on `DNT_HOST` (default `0.0.0.0`) and `DNT_PORT` (default `8000`).

The LLM is an OpenRouter-compatible endpoint configured via environment
variables (`backend/harness/llm_adapter.py`): `OPENROUTER_BASE_URL`,
`OPENROUTER_API_KEY`, `LLM_MODEL`. If any is missing, the backend still boots
with a no-env fallback adapter; a turn then fails gracefully at LLM-call time
instead of crashing boot.

## Repository layout

- `engine/` - MCP game server (core store/persistence + MCP tool layer).
- `backend/` - harness backend (engine client, room state, wire layer, LangGraph harness, host server).
- `frontend/` - reserved for the chat UI; not yet implemented.
- `tests/` - pytest suite (engine unit/integration + backend harness/wire tests).
- `docs/` - design docs; `docs/INDEX.md` is the map, `docs/mvp/` the scoped specs.
  Start frontend work at `docs/mvp/frontend-api.md` (the wire contract).
- `pyproject.toml` - single installable package (packages: `engine`, `backend`).
- `secrets/` - gitignored local material (LLM key etc.); never read by code directly.

## Engine tools (v1)

The engine exposes 16 v1 MCP tools across six modules (world, session,
character, npc, encounter, dice). Each takes a flat JSON object and returns a
plain-dict envelope (`{status, ...}` or `{error: {code, message}}`). The full
argument/response spec is in `docs/mcp-interface.md`; the tool modules live in
`engine/mcp/tools/`.

## What V1 is NOT

- **No multiple rooms.** One room only; multi-room/multi-world is a
  post-validation problem (docs/mvp/harness.md section 2).
- **No auth.** Identity is one name per browser, stored in browser local
  storage (docs/mvp/harness.md section 2).
- **No LLM-DM.** The DM is human in V1; an LLM scene-narrator DM is a post-MVP
  extension (docs/mvp/harness.md section 6).
- **No session-scoped NPC listing.** NPCs are world entities, reachable via the
  world path or `npc.get` (docs/mvp/tool-contract.md).
- **No character-sheet editing in the UI.** The sheet-fetch wire message is
  deferred to the frontend slice; no wire frame carries sheet data
  (docs/mvp/harness.md section 11; docs/mvp/frontend-api.md "Known limitations").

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