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

Design phase complete. The engine (MCP server) and the backend DoD (state machine, wire layer, harness, host/dispatcher, host bridge) are done and merged to `master`. The GAP-2 design specs are PROMOTED and MERGED into `docs/mvp/`: `room-player.md`, `connection-registry.md`, `host-bridge.md`, `dispatch-reaper.md`, plus the unit-6 frontend spec `frontend-cli.md` and the wire contract `frontend-api.md`.

The GAP-2 IMPLEMENTATION units 1-6 are ALL DONE and merged to `master`: (1) Room + Player, (2) Connection/Registry, (3) bridge handlers, (4) dispatch/reaper, (5) wire contract truth-up, (6) the richer CLI frontend (reconnect/resume/auth + steer + dm_tool_call + approval; single-client/single-room only). The richer CLI is the shipped frontend for v1. Out of its slice (still deferred): join/multi-client demos, `edit` approval decisions, full history rendering, token disk persistence.

All four fragility gaps are CLOSED. Gap 1 (live-LLM gate proof) is PROVEN LIVE (2026-12-14): a throwaway harness ran the real DM loop against model Swift-Qwen4-35B-A3B-Basalt at `http://localhost:8080/v1`; the gate fired on `character.create` (+6.00s), inline approve resolved it (`gate_resolved` +6.06s), a second gate on `character.update` (+13.86s) approved inline, terminal `harness_state=complete` at +15.52s -- verdict PASS (a companion run exercised the 30 s reaper auto-decline on an abandoned gate; evidence under /tmp, harness throwaway, never enters the repo). Gap 3 (single-room documentation) merged to `master` (`17f0745`); gap 4 (recent_events population) merged to `master` (`79dc105`); gap 2 was the GAP-2 unit sequence (units 1-6, all merged). Test baseline is **891 passed**. Current tip, TODO, last-task tail, compressed Done archive, and push state live in `CONTINUATION_PROMPT.md`.

## Character Encoding

No Unicode characters. ASCII only, extended ASCII (Latin-1) at most. No emoji, no decorative symbols.

## Environment & Operational Gotchas

These are environment-specific facts that cost real time across sessions. They are NOT harness defaults -- treat them as ground truth:

- **Interpreter:** always use `.venv/bin/python`. The bare `python` command resolves to `/usr/bin/python` (system) and LACKS the project dependencies. The venv is NOT activated -- never rely on it being active.
- **ruff:** ruff is NOT on PATH. Invoke it as `.venv/bin/ruff`.
- **Git co-author trailer:** the `--trailer` config mechanism is BROKEN in this environment -- it produces an empty `coauthor:` placeholder instead of the configured line. Do NOT use `--trailer`. Instead embed the co-author line in the commit body with a final `-m`:
  `git commit -m "subject" -m "body" -m "Co-authored-by: pi ($PI_PROVIDER/$PI_MODEL)" </dev/null`
  Always commit non-interactively (`</dev/null`, and wrap long ops in `timeout`). Kill any lingering editor (e.g. `pkill -9 -f vim`) before retrying an edit -- a stray `--trailer` amend has hung this session for hours by launching Vim.
