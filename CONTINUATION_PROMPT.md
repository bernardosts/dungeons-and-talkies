# CONTINUATION_PROMPT -- Dungeons & Talkies session handoff

Purpose: compact session-continuation artifact for D&T, a Python MCP server that is the engine
for an AI Dungeon Master during RPG sessions. Architecture is LOCKED: frontend (dumb pipe) ->
backend (room/session state machine + LangGraph harness) -> MCP engine (atomic tools,
persistence, event log) -> persistence. Backend-first strategy: the backend DoD is achieved,
the wire contract is frozen, FRONTEND SLICE-1 (CLI v1) and GAP-2 units 1-6 are shipped; the encounter seam (Seam-A/B/C) is
merged and scope.md:76 is true. This file is a handoff artifact only: current state, TODO,
last-task tail, compressed Done archive.
It is deliberately NOT a log; per-milestone history lives in git and in docs.

## Reading order

Start from `docs/INDEX.md` for the full map, then read the relevant doc. All docs are in
English. GAP-2 target-state specs live in `docs/mvp/` (room-player.md, connection-registry.md,
host-bridge.md, dispatch-reaper.md) and are registered UNCONDITIONALLY in AGENTS.md as
harness/wire source-of-truth; where a spec describes target state not yet in code, reviewers
judge the unit against the spec.

## Hard constraints

- ASCII-only files, extended ASCII (Latin-1) at most (AGENTS.md): no Unicode, no emoji, no
  arrows, no em-dashes, no box-art. Verify every edited file (exclude __pycache__):
  `LC_ALL=C grep -RP '[^\x00-\xFF]' --exclude-dir=__pycache__ <files>` must print nothing.
- Interpreter: `.venv/bin/python` only (bare python lacks deps). Lint: `.venv/bin/ruff`.
- pytest: NEVER pipe into tail/head -- a pipe swallows the summary line and `$?` becomes the
  pipe's exit code. Redirect to a file and read the summary. Run /tmp break-tests with
  `.venv/bin/python -m pytest <file> -q`, never bare python.
- Commits: English or Portuguese (infer from context); focus on WHAT+WHY, not HOW. Co-author
  line embedded via a FINAL `-m` (NEVER `--trailer` -- broken in this env, yields an empty
  placeholder); commit non-interactively with `</dev/null`. Read `$PI_PROVIDER`/`$PI_MODEL`;
  fall back to `Co-authored-by: pi (unknown)` when unset.
- Adversarial review invariant: every handover unit (<= 1 source file + its tests) is reviewed
  by an INDEPENDENT agent against the source-of-truth docs (docs/mcp-interface.md,
  docs/data-model.md, docs/mvp/*), never against the author's tests. The reviewer writes its
  own throwaway break-tests under /tmp and runs them. Wire/error-string changes require
  same-unit doc ratification (D1 precedent: host-bridge.md 6.2 + frontend-api.md).
- Operational note: the local 4B implementer model is slow and thrash-prone; keep briefs
  surgical, with verbatim OLD/NEW text and a stop-and-report rule (if checks still fail after
  all edits, STOP and report verbatim output -- never improvise). The coordinator re-verifies
  independently (re-runs tests, reproduces reviewer claims) before committing.

## Status

- Master tip: `a63d041` (docs: describe live encounter context seam), on top of `3a6a771`
  (Seam-B encounter feed), `d9b8a55` (Seam-A active_encounter), `7cd08de` (R-6b title
  enforcement), `06d22d9` (R-6a CLI title), `a28cea3` (R-4 OQ-R3 ruling). Test baseline:
  **897 passed**. `master` is 6 commits AHEAD of `origin/master` -- NOT pushed (repo is
  PUBLIC at github.com/bernardosts/dungeons-and-talkies; push needs a go-ahead). Working
  tree: clean.
- GAP-2 implementation units 1-6 ALL merged. All four fragility gaps CLOSED (gap 1 proven
  live 2026-12-14, verdict PASS). Encounter seam (Seam-A/B/C) merged: scope.md:76 is now TRUE.
- Single immediate next action: FRONTEND DESIGN (starting next session).

## TODO

### (a) Stakeholder decisions needed

- **R-4**: RESOLVED (`a28cea3`) -- OQ-R3 ruling: the resume owner_player_id sub-clause is
  NOT NEEDED (docs only, no code). Identity requires holding a secret; only the player token
  proves it; resume carries no token. The colliding label was renumbered to OQ-R3.
- **R-6**: PARTIALLY RESOLVED -- R-6a (`06d22d9`, CLI sends title=name) + R-6b (`7cd08de`,
  wire parse enforces non-null title) merged. R-6c (retire the host_bridge.py:572 title
  fallback) DEFERRED: dead in production, alive only in 31+ test constructions -- test
  cleanup, not correctness (Layer 2).
- **Stale unmerged branches**: DELETED at session start (feature/harness-doc-fixes `95ef00f`,
  feature/u4-3-checkpoint-store `f92aee9`/`6fed02a`/`4c69ade`); no remote counterparts.
- **scope.md:76 encounter claim**: RESOLVED -- the encounter seam (Seam-A/B/C) is merged; the
  DM context now carries the active encounter; scope.md:76 is TRUE and stays untouched (LOCKED).

### (b) Deferred frontend slice backlog (out of the shipped v1 CLI slice)

- Join / multi-client demos.
- `edit` approval decisions (v1 approval verbs are approve/reject with an explicit id only).
- Full history rendering (v1 history is roster-only for /status).
- Token disk persistence (v1 is an in-memory TokenStore; spec section D).
- Triage item 6: deferred `character.sheet` frame + player sheet-EDIT path (frozen contract
  recorded in harness.md; canonical allowlist at data-model.md:235).
- Opening approval / `/go` to players: currently DM-gated client-side only (the server does
  not DM-gate approval routing); a client-gate-only change when wanted.

### (c) Deferred by ruling

- **U2b retry/backoff**: the wire Error frame shipped (`9f334ad`); retry/backoff remains
  deferred by ruling.
- **Triage item 2**: steer veto-only revisit (no ruling landed during the wire-freeze sweep).
- **Post-MVP #1**: full section-H theatrical CLI rendering (~18 frame kinds). v1 ships only
  the minimal subset in `__main__.py` `_drain_replay`/`_render_replay_frame` (narration print,
  pending_approval re-prompt hint, error display, note_seq anchor); all other kinds skipped.
- **Post-MVP #2**: uniform/juggling frame loop (select over stdin + client frames). v1 ships a
  bounded LISTEN-then-SPEAK drain: after reconnect, `_drain_replay` consumes frames with
  frame_timeout=10.0s, stops on TimeoutError (accepted 10s tail-pause) or StreamEndedError.
  Replay truncation on a slow server is an accepted MVP tradeoff.

### (d) Recorded flags / accepted risks (keep refs; do not re-litigate without new evidence)

- Triage items 12 / 15 / 17 ACCEPTED for V1: 12 = B2 flags (poll->acquire "room busy" race;
  inline-await head-of-line blocking up to 30s; non-dict result passthrough); 15 = U4
  decline-blindness (declined gated tools leave no trace; re-proposal bounded only by the
  recursion cap); 17 = NEW-2 verdict (model embellishment against a pathologically empty
  context).
- Triage item 16: DEF-6 error capture (`LLMAdapter.describe_error`) is unit-tested only --
  unproven against a live provider 400.
- B7 flags: `EngineClient.active_encounter` seam NOW EXISTS (Seam-A `d9b8a55`) -- the "lacks
  encounter_get / encounter refresh write-only-absent" part is CLOSED; engine `character.list`
  scan covers npcs/ only with world_id -- verify PC coverage when the frontend needs it;
  mid-fanout sink failure = partial delivery.
- S1 review flags: `gate_resolved` emits while run_state is still PAUSED_AT_GATE -- documented
  deliberate; keep listed until confirmed closed. (`_run_until_complete` abnormal-exit reset
  landed in A5 `64c0e19`.)
- U3 `_DEPS` module-global last-build-wins hazard -- pre-existing and worse than documented
  (two-dispatcher probe: A's turn ran on B's adapter).
- U5: `describe_error` 500-char cap is pre-escape; `build_wire_map` collision ValueError
  crashes the node (not an error record).
- harness.md:36 `world.create` reconciliation: B1-U6 folded the flag in (ROOM_CREATE awaits
  engine world.create before the room exists), but `world.create` is still called with
  `description=msg.name` because the wire RoomCreate carries no description field (wire change
  deferred).
- `cancel-flow.md` section 7 pseudocode diverges from shipped `handle_cancel` (later doc debt).
- Unit 6 residue nits: SU-3 reviewer nit #12 (auth failure leaves `self.client` set); SU-4b-i
  nit 1 + SU-4b-ii 7 nits; vacuous test `test_controller_none_falls_back_to_store`.
- U4 residue: a stream end inside the approval gate arrives WRAPPED as ApprovalError
  (approval.py:105-108), bypassing the R2 loud warning; follow-up candidate (check
  `exc.__cause__`).
- B6 recorded limitation: CLOSED-terminal tension with langgraph-design.md:73 documented in
  harness.md section 12 (not edited -- out of scope).
- B3 note: `last_seq_for` in store mode replays the room log per call (O(n) + file re-read);
  fine for MVP, revisit if history grows.

## Last task (backlog-resolution + encounter-seam session, 2026-12-15)

Resolved the active TODO/stakeholder backlog and implemented the encounter seam. Six commits
on master (`a28cea3`..`a63d041`), each independently adversarially reviewed (PASS) with
throwaway break-tests under /tmp; suite 891 -> 897.

- `a28cea3` (docs, R-4): OQ-R3 ruling -- resume owner_player_id sub-clause NOT NEEDED. Cited
  connection-registry.md 3.5/IA-C1/3.7, host-bridge.md 4(a)/4(d)/6.1, dispatch-reaper.md FF-3,
  room-player.md 4.3. Renumbered the colliding label (dispatch-reaper.md:683, wire/dispatch.py:167).
- `06d22d9` (feat, R-6a): frontend/cli/session.py create_room sends {"title": name} alongside
  name; pinned test updated (test_cli_session.py:207).
- `7cd08de` (feat, R-6b): backend/wire/messages.py from_json rejects room.create with a
  missing/null title ("room.create requires a non-null 'title'"); stale R-6 class comment
  replaced. Layer 1 (parse-time) chosen over Layer 2 (dataclass field required + fallback
  retirement + 31+ test sweep, deferred). Blast radius: 7 incidental name-only integration
  frames fixed (test_cli_client.py x2, test_host_server.py x5) by adding title. 891 -> 895.
- `d9b8a55` (feat, Seam-A): backend/engine_client.py active_encounter(session_id) typed sync
  seam (session.get -> current_encounter_id -> encounter.get; returns the view iff
  status=="active" else None; EngineError on error envelopes/bad shapes). Mirrors
  character_list. The 16-tool pin is unchanged. +4 tests.
- `3a6a771` (feat, Seam-B): backend/harness/turn_graph.py assemble_context feeds
  context["encounter"] = engine.active_encounter(session_id) inside the roster try block; on
  engine error keeps the seeded roster+encounter and records context["error"]. Stale V1
  docstring fixed. +2 tests. 895 -> 897. The prompt Encounter slot is now live.
- `a63d041` (docs, Seam-C): struck 13 stale "no encounter seam / V1 limitation" statements
  across 6 docs/mvp files (harness, prompt-strategy, langgraph-design, host-design,
  request-lifecycle, system-overview). scope.md:76 untouched (now TRUE); the B7 History-frame
  encounter={} placeholder is left as-is (a separate deferred wire-contract item).

## Done (compressed archive -- one line per milestone; hashes are the record)

- Engine complete: branch `feature/mcp-engine-v1` merged at `0f57b3a` (README ref `7d671b9`);
  16 v1 tools, state machine + persistence + event log, stdio transport, 80 tests.
- Backend DoD core: state machine U1-U3; harness `77735ba`; cancel `cf8a7ca`; host dispatcher
  `cf8a7ca`; HB0 `a68b0f6`; HB1 `0105dbf`; HB2 `7d8353d` (branch commit `6a8ac83`).
- HB3 room handlers: `6882435` / `e09a28a` / `07dc132` / `a2bcc3a` / `9cf19f0` / `4ee5d0c`;
  HB3-9 `9a3c5d3`; HB3-10 `2d9cc05`; S1 resume-state fix `1f492fd`; W1 absorbed in
  integration pass `660e591`.
- Backend DoD arc B1-B7 + E2E integration: B1 `d63454e`; B2 `0605d7f`; B3 `d661877`;
  B4 `4050bf7`; B5 `61a718b`; B6 `c0415ee`; B7 `f964f90`; E2E-U1..U5 merged `8105f68`.
- GAP-2 target-state specs promoted: `74be93d` (promotion) + `b798579` (governance fixes).
- GAP-2 units 1-6: 1 Room+Player `d60e176`; 2 Connection/Registry `fd7ab79`; 3 bridge
  handlers `da9d2e5`; 4 dispatch/reaper `dba31dd`; 5 wire truth-up `49c6234`; 6 richer CLI
  `e51a96d`.
- Fragility gaps 1/3/4 closed: gap 1 live proof `c9a8292`/`679dd1d` (verdict PASS
  2026-12-14); gap 3 single-room docs `17f0745`/`604d424`/`038ede9`; gap 4 recent_events
  `79dc105`/`8316832`/`4ed24eb`/`c82891d`.
- Wire-freeze sweep merged at `410c78e` (18 commits from `a5c9b35`, baseline 693); carry list
  worked down; `docs/mvp/frontend-api.md` (`79f1921`) is the standalone code-free wire
  reference; maintenance rule: any wire/backend change updates it in the same unit.
- Docs truth-up arc: `a9d893c` / `bf46530` / `676028b` / `f774e22` / `04128e8` / `7ff026b` /
  `bc87d63`.
- FRONTEND SLICE-1 U1-U4 (CLI dumb pipe over the frozen wire): U1 `bf67376`; U2 `caf053f`;
  U3 `8996987`; U4 `9ad2db9`.
- Push-state housekeeping: `a3b2851`.
- Backlog-resolution + encounter-seam session: R-4 `a28cea3`; R-6a `06d22d9`; R-6b `7cd08de`;
  Seam-A `d9b8a55`; Seam-B `3a6a771`; Seam-C `a63d041`. Suite 891 -> 897. scope.md:76 TRUE.

Workflow per unit (AGENTS.md): branch -> small unit -> independent adversarial review (small
focused brief; review against the harness/engine docs, never the author's tests) -> commit on
PASS -> merge to `master`.
