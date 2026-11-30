You are continuing development of the Dungeons & Talkies (D&T) project, an MCP server in Python that serves as the engine for an AI Dungeon Master during RPG sessions.

## Reading Order

Start with `docs/INDEX.md` for the full map, then read the relevant doc. All docs are in English.

## Encoding Rule (HARD CONSTRAINT)

All new/edited files must be ASCII or extended-ASCII only. No emoji, no decorative Unicode symbols (em-dashes, arrows, box-art). Enforce with:

```
grep -qP '[^\x00-\xFF]' <file> && echo VIOLATION || echo OK
```

Fix violations before committing. This has been violated in older design docs (`architecture.md`, `brainstorm.md`, `data-model.md`, `mcp-interface.md`) but must hold for all new work.

## Architecture (LOCKED)

Three pieces, one responsibility each:

```
Frontend (chat app) -> Backend (room/session state machine + harness) -> MCP Server (engine) -> Persistence
```

- **MCP server = engine.** Executes tools atomically, persists state, keeps the event log. Deterministic. No orchestration. Do NOT put the LLM loop inside it.
- **Backend = state machine + harness.** Owns room/session state (source of truth for the chronicle) and runs the graph execution harness on top of it. Talks to the engine over MCP protocol, never by importing it.
- **Frontend = dumb pipe.** Player text in, narration/UI out, DM steer captured. No graph logic.

### Harness placement
The graph execution harness lives inside the backend, on top of the state machine, as a distinct module (not the backend itself). It is the behavioral layer on top of the state machine.

### Key decisions
- **LLM = abstracted endpoint.** Base URL + token + model only. Provider/model/key/cost/latency out of scope; the DM hosts it in v1. LangGraph drives it via standard calls.
- **Harness = LangGraph state machine** over a shared State (nodes, edges, conditional branches, interrupts for approvals).
- **MCP transport = stdio subprocess.** Engine runs as a subprocess driven over stdio by the backend's MCP client. SSE deferred.
- **Single room at a time, no parallel requests.** v1 serves exactly one room in a controlled test setting. This removes the concurrency guard as a concern for now; revisit only when scaling to multiple rooms.
- **Room = chronicle boundary + state machine** (OPEN -> ACTIVE -> CLOSED). Creator = DM.
- **Session kickoff:** DM starts session (world.create + session.create) -> each player creates a character -> first turn.
- **Approval tiers:** Default presented / Auto-execute / Gated (DM decides). Gated changes use LangGraph `interrupt()` before committing.
- **Event loop:** chat -> harness assembles context -> calls LLM -> LLM classifies intent and drives state via tools -> engine executes/persists -> results narrated back. Players never call tools directly.
- **Conversation feeding:** sliding window + incremental summary; never raw full history.
- **Safety:** bounded loop (max_iterations) + concurrency guard (one active harness run per room) + gated DM-approval changes.

## Design Phase: COMPLETE

Design phase is done. The **engine (MCP server) is implemented and merged to `master`** (branch `feature/mcp-engine-v1`, merged at `0f57b3a`, README reference `7d671b9`): all 16 v1 tools, state machine + persistence + event log, stdio transport, 80 tests green, `ruff`/`mypy`/ASCII clean, runnable via `python -m engine.main`. All MVP design docs are in `docs/mvp/`, listed in `docs/INDEX.md`:

### Core design
- **scope.md** - LOCKED. Engine MVP: the 16-tool vertical slice (world/session/character/NPC + minimal encounter + dice). In/out of scope, and the model-discipline risk it mitigates. This is the deliverable the harness drives against.

### Harness / interface
- **harness.md** - IN DESIGN. Interface MVP: the chat app (registration/identity, room model, session-kickoff states, event loop, context payload, approval tiers, DM steer channel, narration layer, character visibility). This is what drives the engine.
- **system-overview.md** - IN DESIGN. High-level architecture of all three pieces, harness/engine boundary, bounded LLM loop, transport/process model, safety constraints. Read this to see how all pieces fit together.

### Harness implementation specs (raw material for coding)
- **prompt-strategy.md** - The configurable system prompt (role, tool-vs-narration discipline, few-shot flow, output envelope). Prompt-as-data: approaches (strict/balanced/guided) selectable via config with hot-reload, so driving strategies can be tested without code changes.
- **tool-contract.md** - Per-tool contract for LangGraph: when-to-use guidance, JSON schema, return shape, error codes, and approval tier. Bridges the MCP spec to executable tool calling.
- **langgraph-design.md** - The graph itself: shared State schema (with reducers), nodes, conditional edges, loop topology, and the DM-approval/interrupt flow. Closes the harness design with all raw material ready.

## Status: engine done; backend wire layer in progress; harness + frontend pending

The engine (MCP server) is complete (see above). The backend is being built from
scratch in ordered Units (see `CONTINUATION_PROMPT.md` history + `/tmp/dnt_unit3_decomposition.md`):

- **Unit 1 (shared helpers)** and **Unit 2 (state machine: room/session/turn-buffer)** - DONE, committed, reviewed.
- **Unit 3 (wire layer - WebSocket/SSE)** - IN PROGRESS.
  - **U3-1** (pure wire message protocol, `backend/wire/messages.py`) - DONE, committed (`0a8fca6`), reviewed PASS-WITH-FIXES (fixes applied).
  - **U3-2** (event sequencing + replay store, `backend/wire/seq.py` + `replay.py`) - DONE, committed (`b33afc0`), reviewed PASS-WITH-FIXES (findings #1/#2/#3/#4 applied).
  - **U3-3** (connection registry, `backend/wire/session_registry.py`) - DONE, committed (`b38b0e1`), reviewed PASS-WITH-FIXES.
  - **U3-4** (dispatch/routing core, `backend/wire/dispatch.py`) - DONE, committed (`5c32495`), reviewed PASS-WITH-FIXES (findings applied).
  - **U3-5** (WebSocket transport, `backend/wire/ws_transport.py`) - DONE, committed (`9dc083e`), reviewed PASS-WITH-FIXES (findings applied).
  - **U3-6** (SSE transport, `backend/wire/sse_transport.py`) - DONE, committed (`1b72a20`), reviewed PASS-WITH-FIXES (F1 live-stream + F2 subscription applied; F3 docstring nit applied). Wire layer complete.
- **Unit 4 (LangGraph harness loop)** and **Unit 5 (snapshot/restore rollback F-01)** - PENDING.

The remaining work is the **harness** (per `docs/harness.md` + `docs/mvp/langgraph-design.md`) and the **frontend** (per `harness.md`).

## Next Session Focus (NEXT SESSION)

The **backend wire layer (Unit 3) is complete** (U3-1..U3-6). Build the **harness (Unit 4)** next, per the localdev pipeline (implement -> self-test -> independent read-only adversarial review -> commit). The wire decomposition is in `/tmp/dnt_unit3_decomposition.md`; the harness design is in `docs/harness.md` + `docs/mvp/langgraph-design.md` + `docs/mvp/system-overview.md`.

After the wire layer, the harness work (mechanisms of how the LLM interacts with the chat session), key threads:


- **Harness = LangGraph state machine** over a shared State (nodes, edges, conditional branches, interrupts for DM approvals). How the chat loop is driven.
- **LLM-chat interaction model**: chat text -> harness assembles context -> calls LLM -> LLM classifies intent and drives state via MCP tools -> engine executes/persists -> results narrated back. Players never call tools directly.
- **Prompt strategy** (`prompt-strategy.md`): system prompt as data (role, tool-vs-narration discipline, few-shot flow, output envelope), configurable with hot-reload.
- **Tool contract** (`tool-contract.md`): per-tool when-to-use guidance, JSON schema, return shape, error codes, approval tier.
- **Graph topology** (`langgraph-design.md`): shared State schema with reducers, nodes, conditional edges, loop topology, DM-approval/interrupt flow.
- **Context feeding**: sliding window + incremental summary (never raw full history).
- **Safety**: bounded loop (max_iterations), one active harness run per room, gated DM-approval changes via LangGraph `interrupt()`.

Before coding the harness, run an **adversarial review of the harness/interface design docs** (`harness.md`, `system-overview.md`, `prompt-strategy.md`, `tool-contract.md`, `langgraph-design.md`) -- one file/aspect at a time -- against the engine's actual 16-tool surface and against real-world 3-4 player session needs, surfacing gaps, inconsistencies, and risks.

## Git Conventions

- Commit messages in English or Portuguese (infer from context). Focus on WHAT and WHY, not HOW.
- Use the trailer flag: `--trailer "Co-authored-by: pi ($PI_PROVIDER/$PI_MODEL)"`
- Read environment variables `PI_PROVIDER` and `PI_MODEL` for the current provider/model.
- Latest commit at time of handoff: `1b72a20` (backend wire layer: U3-6 SSE transport DONE; wire layer complete; next Unit 4 harness). Branch `feature/u3-6-sse-transport` (unpushed); `feature/harness-v1` at `5c32495` (U3-4); `master` at `432a76f`.
