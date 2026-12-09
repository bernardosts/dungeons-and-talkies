# AGENTS.md

This file provides context for AI agents working on this project.

## Continuation Artifact

When starting a new session, read `CONTINUATION_PROMPT.md` first for full context.

- **CONTINUATION_PROMPT.md** - Continuation prompt to resume the project in a new session

## Adversarial Review (Cross-Session Invariant)

Every handover unit -- at most one source file plus its own tests -- must be reviewed by an **independent agent** before it is merged. The unit's author must NOT be the reviewer.

The reviewer:

- Reviews **against the requirements for the unit under review** -- never against the author's tests. The source of truth depends on the subsystem:
  - **Engine** (MCP server, `backend/engine_client.py`, tools): `docs/mcp-interface.md` (tool + resource contracts), `docs/data-model.md` (entity schemas), `docs/mcp-handover.md` (module layout + conventions).
  - **Harness** (`backend/harness/*`, host/dispatcher, cancel flow, turn graph): `docs/mvp/host-design.md`, `docs/mvp/cancel-flow.md`, `docs/mvp/harness.md`, `docs/mvp/langgraph-design.md`, `docs/mvp/request-lifecycle.md`, `docs/mvp/tool-contract.md`, `docs/mvp/prompt-strategy.md`, `docs/mvp/system-overview.md`. The four GAP-2 target-state specs -- `docs/mvp/room-player.md`, `docs/mvp/connection-registry.md`, `docs/mvp/host-bridge.md`, `docs/mvp/dispatch-reaper.md` -- are part of this source-of-truth list NOW, unconditionally, for the gap-2 implementation units: where a spec describes target state not yet in code, reviewers judge the unit against the spec (the specs were deliberately promoted before implementation).
  - The three engine docs above do NOT specify the harness subsystem -- searching them for host/dispatcher/drain/bookkeeping returns nothing. Judge harness units against the `docs/mvp/` specs, not against the engine docs.
- Writes **its own throwaway break-tests** under `/tmp/` and runs them; it does not trust the author's tests (a small author model can produce tests that pass without proving the contract).
- Judges code correctness, author-test quality (vacuous or biased tests), and ASCII-only compliance.
- Returns **PASS** (proceed) or **BLOCK** (fix required; state the defect).

Mechanics (branch -> delegate -> review -> commit -> merge) live in the `localdev` skill. This rule states the invariant; the skill states the workflow.

## MVP Status

Design phase is complete. Current state on `master`:

- **Engine (MCP server):** done, merged at `feature/mcp-engine-v1` (`0f57b3a`). 16 v1 tools, state machine + persistence + event log, stdio transport.
- **Backend state machine (Units 1-2):** done. Room/session/turn-buffer (`backend/room_session.py`, `backend/turn_buffer.py`, ...).
- **Wire layer (Unit 3, WS/SSE):** done. `backend/wire/` routes messages to `DispatchAction`.
- **Harness loop (Unit 4):** done. `backend/harness/turn_graph.py` plus checkpoint store, LLM adapter, and tiers.
- **Mid-turn CANCEL flow (Unit 5):** done. `turn_bookkeeping.py`, `abort.py`, `cancel.py`, and the `__canceled__` terminal routing in `turn_graph.should_continue`.
- **Host / dispatcher (Unit 6 / H2):** done. `backend/harness/dispatcher.py` plus `host_run_handle.py`. Owns room turn locks, per-turn bookkeeping + control, interrupt-resume via RunControl drain, reaper auto-decline on stuck gates, and cooperative cancel.
- **Frontend (chat app):** PENDING. Comes last: registration/identity, room model, session-kickoff, event loop, context payload, approval tiers, DM steer channel, narration, character visibility (per `docs/mvp/harness.md`).

The GAP-2 design session CLOSED four target-state specs, promoted to `docs/mvp/` on branch `docs/gap2-target-state-specs` (NOT merged): `room-player.md` (Player/Room objects, token identity), `connection-registry.md` (reduced Connection record, frozen registry interface, auth handshake), `host-bridge.md` (bridge handler flows + wire-contract deltas), `dispatch-reaper.md` (auth gate ladder, is_dm resolver, 30 s auto-decline reaper -- Option A kept). All four are NOT IMPLEMENTED; implementation is the next work surface (Room + Player unit first, via the localdev pipeline).

The harness is the active work surface until the frontend begins. Per-unit history and the next immediate step live in `CONTINUATION_PROMPT.md`.

## Character Encoding

No Unicode characters. ASCII only, extended ASCII (Latin-1) at most. No emoji, no decorative symbols.

## Environment & Operational Gotchas

These are environment-specific facts that cost real time across sessions. They are NOT harness defaults -- treat them as ground truth:

- **Interpreter:** always use `.venv/bin/python`. The bare `python` command resolves to `/usr/bin/python` (system) and LACKS the project dependencies. The venv is NOT activated -- never rely on it being active.
- **ruff:** ruff is NOT on PATH. Invoke it as `.venv/bin/ruff`.
- **Git co-author trailer:** the `--trailer` config mechanism is BROKEN in this environment -- it produces an empty `coauthor:` placeholder instead of the configured line. Do NOT use `--trailer`. Instead embed the co-author line in the commit body with a final `-m`:
  `git commit -m "subject" -m "body" -m "Co-authored-by: pi ($PI_PROVIDER/$PI_MODEL)" </dev/null`
  Always commit non-interactively (`</dev/null`, and wrap long ops in `timeout`). Kill any lingering editor (e.g. `pkill -9 -f vim`) before retrying an edit -- a stray `--trailer` amend has hung this session for hours by launching Vim.
