# CONTINUATION_PROMPT -- Dungeons & Talkies session handoff

Purpose: compact session-continuation artifact for D&T, a Python MCP server that is the engine
for an AI Dungeon Master during RPG sessions. Architecture is LOCKED: frontend (dumb pipe) ->
backend (room/session state machine + LangGraph harness) -> MCP engine (atomic tools,
persistence, event log) -> persistence. Backend-first strategy: the backend DoD is achieved,
the wire contract is frozen, FRONTEND SLICE-1 (CLI v1) and GAP-2 units 1-6 are shipped; the encounter seam (Seam-A/B/C) is
merged and scope.md:76 is true. The web frontend design spec (`docs/mvp/frontend-web.md`) is
merged; Units 1-5 are ALL DONE and merged -- the web frontend plan is COMPLETE; the web UX
program (Units 6-9) is ALL DONE and merged as well. This file is a handoff
artifact only: current state, TODO, last-task tail, compressed Done archive.
It is deliberately NOT a log; per-milestone history lives in git and in docs.

## Reading order

Start from `docs/INDEX.md` for the full map, then read the relevant doc. All docs are in
English. GAP-2 target-state specs live in `docs/mvp/` (room-player.md, connection-registry.md,
host-bridge.md, dispatch-reaper.md) and are registered UNCONDITIONALLY in AGENTS.md as
harness/wire source-of-truth; where a spec describes target state not yet in code, reviewers
judge the unit against the spec. The web frontend design spec is `docs/mvp/frontend-web.md`
(approved stack + Units 1-5 plan); it governs the frontend implementation units.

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
  all edits, STOP and report verbatim output -- never improvise). Re-emphasize the DIRTY-TREE
  rule: an implementer that finds the working tree dirty at start must STOP and report -- never
  build on a dirty tree (unit 9c deviation: implementer worked on the dirty 9b tree; coordinator
  had to recover via a stash-dance split). The coordinator re-verifies
  independently (re-runs tests, reproduces reviewer claims) before committing.
- Operational note: frontend lane commands run inside frontend/web (`npm run build/lint/test`);
  node v26.14.0 via nvm.
- Operational note: frontend review convention -- reviewer break-tests go in
  `frontend/web/tests/__review_break.test.ts` temporarily, then deleted (git status verified
  clean).
- Operational note: keep review delegations SLICE-SCOPED (2 reviewers on disjoint file sets,
  serialized) with TARGETED reads (git diff -- <file>, spec line ranges) -- an omnivore
  reviewer loading the whole diff + all specs at once died on context bloat (unit 5).
- STAKEHOLDER COMMUNICATION CONTRACT (global rule, stakeholder-directed, lives in
  ~/.pi/agent/APPEND_SYSTEM.md, effective next session): the stakeholder does NOT share
  session context -- every report must be self-contained (explain terms on first use, spell
  out abbreviations, never present bare internal IDs/paths/artifacts as if the reader has
  seen them; plain terms before technical detail). Honor this in this artifact's tone too.

## Status

- Master tip: `44c39b7` (continuation refresh), PUSHED. Branch `feature/bots-design`
  (`ca5b348`, docs-only bots design brief) PUSHED, NOT merged -- awaiting stakeholder
  ratification. Test baseline unchanged (bots branch is docs-only): pytest **935 passing**
  (repo lane) + vitest **197 passing** (frontend/web lane, `npm run test`). Working tree:
  clean.
- GAP-2 implementation units 1-6 ALL merged. All four fragility gaps CLOSED (gap 1 proven
  live 2026-12-14, verdict PASS). Encounter seam (Seam-A/B/C) merged: scope.md:76 is now TRUE.
- Web frontend plan (`docs/mvp/frontend-web.md`, Units 1-5): ALL DONE. The web frontend
  slice is complete end-to-end (scaffold -> transport -> join/lobby -> game table).
- Web UX program (Units 6-9): COMPLETE -- all merged; nothing remaining.
- Immediate next action: present the 7 bots open questions to the stakeholder (or get
  "defaults are fine"); on ratification merge `feature/bots-design` to master and implement
  the bot process (TODO section (f)). Pending manual checks by the stakeholder: chat fan-out
  + character picker flows (IN PROGRESS at session end); A1 action-button manual browser
  check -- if the stakeholder reports action buttons working manually, A1 closes as a
  test-harness artifact. Docker: stakeholder directed WIPE at session end
  (`make -C docker wipe` -- destroys all game data); next session start fresh via
  `make -C docker start` if needed.

## TODO

### (e) Web UX program (COMPLETE -- units 6-9 all merged; remaining NONE)

Stakeholder tested the docker build manually and ruled on four workstreams (in order):

- **UNIT 6 -- markdown rendering, ALL stage lines** -- DONE, merged `77c2b37`
  (react-markdown 10.1.0 + rehype-sanitize 6.0.0, MarkdownLine house-token mapping,
  narration + player/steer chat bodies; review PASS B1-B5; vitest baseline 168).
- **UNIT 7 -- controls clarity** -- 7a DONE merged `5b950d6` (stage empty state + roster
  "You" badge + "no character" wording) + 7b DONE merged `13f4c68` (disabled-reason
  captions, close-room cancel, full invite URL, mode captions, "turn: " ribbon prefix,
  deck scroll, collapsible DM tools). Vision critique at /tmp/dnt_vision_critique.md;
  triage rejected: RPG-system selector, kick/promote, turn indicator, timestamps, removing
  the honest no-ack note (stays until unit 8). Vitest baseline 181.
- **UNIT 8 -- chat as a real chat** -- DONE, merged `2acea34` (live fan-out as
  `chat_appended` event incl. sender = ack; steer frame-free; closed-room Error; echo +
  chip removed; stale-chip fix; frontend-api.md updated IN-UNIT). Review BLOCK->fix->PASS;
  pytest 902, vitest 184. Ratified defaults: no rate limit v1; DM sees chat live; one
  round-trip for sender; web-only scope (CLI /say untouched). LESSON: frontend-api.md is a
  SHIPPED-STATE doc ("code wins") -- doc touchpoints land WITH the code, never before it;
  D1 ratification = stakeholder approval, recorded in commit message, not a pre-merged doc.
- **UNIT 9 -- character flow at join** -- DONE, merged in three commits: 9a `c09267f`
  (backend: character_select/character_create verbs; room-lock serialization (TOCTOU closed);
  one-shot binding; unassigned-set validation (other-bound/ghost -> Error "character not
  available..."); engine character.create call; _require_bound_character chat guard;
  characters_available fan-out (unassigned-only, claimed-id-excluded); resume re-push for
  unbound only; docs 3.14/3.15/4.2 in-unit; review BLOCK(4)->fix->BLOCK(1 N1 pre-bind
  list)->fix->verified; pytest 933) + 9c `53a89b8` (bind fans membership_changed room-wide
  FIRST then characters_available re-fan-out -- live roster/gating, join-path seq convention;
  review PASS; pytest 935) + 9b `a2fc5ec` (frontend: picker (list name/class/level +
  create form name-required), composer gated with visible reason while unbound, bind facts
  (myCharacter/roster/gating) from folded membership_changed snapshot -- no optimistic HTTP
  capture, null-name dropped; review BLOCK(D1 backend gap->9c, D2)->fix->PASS; vitest 197).
  DEVIATION: the 9c implementer worked on the dirty 9b tree; coordinator recovered via a
  stash-dance split (9c committed backend-only, 9b rebased) -- dirty tree -> STOP and report.
  Ratified defaults (stakeholder 2026-12-16): name-required create; unassigned-only available
  list; one-shot binding (rebind -> Error); DM character cosmetic; 1:1 binding; unbound
  blocked from chat only; observers out of scope.
- **Env facts from the walkthrough**: OpenRouter free-tier quota EXHAUSTED until
  2026-12-21T00:00Z -- docker LLM turns fail with a 429 banner until reset (external,
  not an app defect). ANOMALY A1 (open): action POSTs inert under headless scripted flows
  (ERR_ABORTED, reproduced 4x; instrumented probes complete 200 -- script/probe difference
  not isolated; real-user impact UNVERIFIED -- manual browser check pending; see
  /tmp/dnt_vision_session.md "Anomalies"). A2: DM tool form never opens a gate (by design,
  no self-gating, host_bridge _on_dm_tool_call).
- Manual UI testing by the stakeholder IN PROGRESS at session end: chat fan-out + character
  picker flows (units 8-9 behavior); also the pending A1 manual browser check -- A1 closes as
  a test-harness artifact if the stakeholder verifies action buttons work manually.

### (f) AI player bots -- design recorded, AWAITING RATIFICATION

Stakeholder asked for AI-controlled player bots ("think about it"). Design investigation done:
`docs/mvp/bots-design.md` committed `ca5b348` on branch `feature/bots-design` (PUSHED, NOT
merged -- do not assume it is on master). Recommendation: EXTERNAL bot clients over the
frozen wire -- zero backend/wire changes; bots are ordinary clients that join, auto-bind a
character, and chat on a cooldown; one JSON config; stdlib process mirroring
`frontend/cli/client.py` (WireClient pattern). Edge flows formalized in doc section 7; 7
open questions with proposed defaults + rationale in doc section 8:
(1) human DM always present -- YES (`run_turn` is DM-only);
(2) no roster bot marker for v1 (wire freeze; naming-convention fallback; marker = future
ratification item);
(3) host script now, docker sidecar later;
(4) persist bot tokens per-bot (token issued once; re-join under a taken name is refused --
persistence is the only resume path);
(5) auto-create character on join (fallback: select);
(6) respect the 5-player cap;
(7) no DM-bot in v1.

NEXT SESSION ACTION: present the 7 open questions to the stakeholder (or get "defaults are
fine"); on ratification: merge `feature/bots-design` to master, implement the bot process +
launcher + config as new units (localdev lane: implement -> adversarial review -> merge);
docker sidecar optional.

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
- **FRONTEND DIRECTION** (newest session): the next frontend is a NEW WEB APP, MULTI-PLAYER --
  all players join by accessing the web app. One room, up to 5 players, join via invite code.
  Multi-room/lobbies OUT OF SCOPE (future expansion).
- **Backend multi-client recon** (read-only, 2026 newest session; report was at
  /tmp/dnt_multiplayer_backend_recon.md): verdict = multi-client play in ONE room is
  BACKEND-READY (no backend change needed for fan-out). Verified: fan-out to all conns in a
  room (`backend/host_bridge.py:311-316` `_emit_to_room`); `room.join` mints a player +
  broadcasts `membership_changed` to all incl. joiner (`host_bridge.py:633-709`); player cap =
  5 (`backend/room_session.py:66-67` `_MAX_PLAYERS`, RoomFullError on 6th); the 409 guard is
  per-conn_id only (`backend/host_server.py:203-209`) so different players stream concurrently;
  multiple rooms structurally supported (the "one room" rule is docs-only v1 scope). GAP-1
  (key gap found in recon) is now CLOSED: `run_turn` + `approval` added to `_DM_ONLY_VERBS`
  in unit 1 (`6961124`). Also: backend serves NO static files (only /health, /sse/{conn_id},
  /inbound) -> the web app is a separate origin; CORS/proxy is a deployment concern.
- **Frontend design session wrap-up**: COMPLETE (past tense) -- plan recorded and spec
  registered in `efaeeb1` (docs: wrap up frontend design session).
- **Stakeholder rulings** (authoritative, newest session): (a) DM-only routes MUST be enforced
  AT THE BACKEND -- "code defensively, make the necessary arrangements no matter what" ->
  GAP-1 fix = add `run_turn` + `approval` to `_DM_ONLY_VERBS` (a BACKEND unit, governed by
  dispatch-reaper.md + connection-registry.md). (b) Use a PROPER FRAMEWORK with a RICH UX/UI.
  (c) DESIGN FIRST, THEN CODE.
- **Design spec**: `docs/mvp/frontend-web.md` (NEW, 876 lines) -- technical + UX/UI passes,
  adversarially reviewed (PASS), citation nits fixed, committed `4ea4fa1`, MERGED. STACK
  (approved): React 18 + Vite + TypeScript + Tailwind CSS, Radix headless primitives
  (shadcn-style local layer), framer-motion (theatrical narration), TanStack Query + Zustand
  (seq-keyed reducer over the SSE event log), native EventSource + fetch POST /inbound. Served
  from a separate static origin with a dev proxy. Dumb-pipe boundary honored (no game logic
  client-side). Token persisted in localStorage.

### (b) Deferred frontend slice backlog (out of the shipped v1 CLI slice)

- ~~Join / multi-client demos.~~ SUPERSEDED by the web-frontend plan (Units 1-5 below).
- `edit` approval decisions (v1 approval verbs are approve/reject with an explicit id only).
- Full history rendering (v1 history is roster-only for /status).
- Token DISK persistence server-side (v1 is an in-memory TokenStore; spec section D; the
  frontend persists its token in localStorage per the approved spec).
- Triage item 6: deferred `character.sheet` frame + player sheet-EDIT path (frozen contract
  recorded in harness.md; canonical allowlist at data-model.md:235).
- Opening approval / `/go` to players: GAP-1 CLOSED -- the server now DM-gates
  run_turn/approval (unit 1, `6961124`).

### (a2) Frontend implementation plan (units 1-5 ALL DONE)

- Unit 1: BACKEND GATE -- DONE, merged `6961124` (`run_turn` + `approval` in
  `_DM_ONLY_VERBS`, backend/wire/dispatch.py + coupled tests/docs).
- Unit 2: FRONTEND SCAFFOLD -- DONE, merged `16cb427` (Vite+React+TS+Tailwind+Radix+motion
  scaffold under frontend/web/, build/lint/test wired).
- Unit 3: TRANSPORT + CONNECTION -- DONE, merged `0590f1b` (conn_id lifecycle, SSE
  (EventSource), POST /inbound (X-Conn-Id), auth/resume, token persistence localStorage;
  vitest baseline 39).
- Unit 4: JOIN/LOBBY + MULTI-PLAYER FLOW -- DONE, merged `d295d32` (JoinScreen, GameTable
  shell/lobby, InviteCard, RosterPanel, ReconnectBanner, ErrorToast, roomStore fold, per-room
  token keying, reconnect-on-load; vitest baseline 93).
- Unit 5: GAME TABLE + NARRATION + APPROVAL/DM CONTROLS -- DONE, merged `6574376`
  (RunStore machine + ribbon, narration stage, composer, approval gate, DM deck, settings
  drawer + GateLedger; vitest baseline 161). All carried-over AMBIGUOUS items resolved
  (room_closed empty payload; edits stays wire-typed but unsurfaced per R3; chat_appended
  dual key shape).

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

## Vision walkthrough Phase 1 (simulated session + screenshots) -- record, don't re-run

- Headless Firefox (playwright, /tmp/dnt_vision scratch), 3 browser contexts (DM Ada +
  players Bob/Cleo), 10-step script; 14 screenshots /tmp/dnt_vision_shots/ + log
  /tmp/dnt_vision_session.md. Flow verified end-to-end: create/join/invite/roster/session
  start/chat/steer/tool-form/player-view all work; console clean.
- LLM turns blocked by OpenRouter free-tier quota (429, reset 2026-12-21T00:00Z) -- external.
- A1 anomaly OPEN (POSTs inert under scripted headless flow; probes fine; manual check pending).

## Last task (docker deployment + DEPLOY.md, merged `ccbabb0`) -- record, don't re-run

- Stakeholder asked for: docker/ folder, compose env, Makefile (start/stop/tear-down/
  status), caddy reverse proxy, DEPLOY.md, review, live start + smoke + tear-down, commit
  AND PUSH (push authorized this time -- all history pushed).
- Topology per frontend-web.md sec 9.2 option A (recon: /tmp/dnt_docker_recon.md): caddy
  serves built SPA (node:22-alpine build stage -> /srv) AND proxies /sse, /inbound, /health
  to backend :8000 (python:3.11-slim, `python -m backend.main`, engine subprocess same
  image). One-origin => relative URLs work, no CORS. Edge port 8090 (8080 occupied by the
  LLM server). Volume dnt-data survives tear-down. Makefile targets: start/stop/tear-down/
  status/smoke/logs; .env optional (ENV_FILE wildcard guard).
- DEPLOY.md (116 lines) reviewed by independent agent: PASS, 42/42 mechanical checks
  (/tmp/dnt_deploy_review.md).
- LIVE RUN: start -> both containers healthy; smoke -> health PASS / index PASS / SSE PASS
  (stream stayed open); tear-down -> clean, volume preserved. Logs: /tmp/dnt_docker_*.txt.

Immediate next actions: present the 7 bots open questions to the stakeholder (TODO section
(f)); on ratification merge `feature/bots-design` to master and implement the bot units.
Master tip `44c39b7` (pushed). Docker: containers were RUNNING at http://localhost:8090;
stakeholder directed WIPE at session end (`make -C docker wipe` destroys all game data);
start fresh via `make -C docker start` next session if needed. Manual UI testing (chat
fan-out + character picker flows; A1 action-button browser check) is in the stakeholder's
hands. Remaining backlog is the deferred list in sections (b)/(c) below; nothing else is
queued.

## Unit 5 record (game table, merged `6574376`) -- compressed

- Digest-first: /tmp/dnt_u5_digest.md (12 sections, 3 carried-over unknowns resolved with
  backend evidence, 8 rulings R1-R8, 4-way implementer split D1-D4). All digest anchors
  spot-verified against spec/backend before delegating.
- 4 sequential implementer delegations (D1 runStore+ribbon; D2 stage+composer; D3 approval
  gate+DM deck; D4 composition+routing) -> 144 tests. Then TWO independent reviewers
  (A: contract+lifecycle, B: composition+regressions) after the first omnivore reviewer died
  on context bloat (lesson: keep review briefs slice-scoped with targeted reads).
- Review A: BLOCK -- D1 BLOCKER (backend emits gate_resolved at park dispatcher.py:369 AND
  at EVERY run exit ~250-256, same turn_seq; guard missed the exit close -> terminal states
  flipped to "gate resolved"), D2 MAJOR (R7 reopen affordance dead: ApprovalGate dismissed
  was internal state, no seam), M1 (ledger recorded before send confirmed). Review B:
  BLOCK -- D1 MEDIUM (desktop roster not persistent, web:860-861), D2 LOW (lint dep), O1
  (settings drawer + GateLedger absent -- in scope per web:651/717/775, NOT deferred).
- Coordinator fix pass (5 defects) + settings-drawer delegation -> 161 tests. All fixes
  PROVEN by coordinator throwaway repros (terminal-flip guard, reopen seam, desktop roster).
- runStore gate-ledger now records all four "how" values (approve/reject after send resolves,
  steer-veto after steer send, reaped on watchdog frame while gate open).

## Done (compressed archive -- one line per milestone; hashes are the record)

- Unit 9 character flow: 9a backend verbs + one-shot binding + characters_available fan-out
  `c09267f` (review BLOCK(4)->fix->BLOCK(1)->fix->verified; pytest 933); 9c bind fan-out
  ordering (membership_changed room-wide first, then re-fan) `53a89b8` (PASS; pytest 935);
  9b picker + composer gating `a2fc5ec` (BLOCK(D1->9c, D2)->fix->PASS; vitest 197).
  Dirty-tree deviation (9c on 9b tree) recovered via coordinator stash-dance split.
- Unit 8 chat fan-out + delivered ack (event chat_appended to all conns incl. sender; steer
  frame-free; closed-room Error; echo/chip removed; api doc in-unit) -- merged 2acea34;
  pytest 902, vitest 184.
- Unit 7a/7b controls clarity: stage empty state, roster You-badge + "no character",
  disabled-reason captions, close-room cancel, full invite URL, mode captions, "turn: "
  ribbon prefix, deck scroll, collapsible DM tools -- merged 5b950d6 + 13f4c68; vitest 181.
- Unit 6 markdown rendering (all stage lines): react-markdown + rehype-sanitize, house-token
  mapping, review PASS -- merged 77c2b37; vitest 168.
- Docker deployment + DEPLOY.md: caddy one-origin edge (SPA + /sse,/inbound,/health proxy),
  backend image (uvicorn + engine subprocess), volume-backed data, Makefile start/stop/
  tear-down/status/smoke/logs -- merged ccbabb0; doc review PASS 42/42; live smoke all PASS.
- Web-frontend unit 5 (game table + narration + approval/DM controls): RunStore machine,
  ribbon/banner, stage, composer, approval gate, DM deck, settings drawer + GateLedger --
  merged 6574376; reviews A+B BLOCK -> all defects fixed + proven; 161 vitest tests.
- Web-frontend unit 4 (join/lobby + multiplayer): JoinScreen, GameTable shell/lobby, roster,
  errors, reconnect-on-load, per-room token keying -- merged d295d32; review BLOCK -> D1/D2
  fixed + proven; 93 vitest tests.
- Web-frontend unit 3 (transport + connection): 13/8 typed frames + strict parser, SSE +
  inbound, auth/resume + reconnect, token localStorage -- merged 0590f1b; review PASS
  (19/19 break-tests).
- Web-frontend unit 2 (scaffold): Vite+React+TS+Tailwind+Radix+motion wired, build/lint/test
  green, U1 tokens + AA contrast -- merged 16cb427; review PASS.
- Web-frontend unit 1 (backend DM gate): GAP-1 closed, run_turn/approval DM-only at leg-3,
  docs ratified same-unit -- merged 6961124; review PASS.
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
- Frontend design session: continuation refresh `3f5270c`; web frontend design spec
  `docs/mvp/frontend-web.md` `4ea4fa1` (merged, review PASS). Docs-only; suite 897 unchanged.

Workflow per unit (AGENTS.md): branch -> small unit -> independent adversarial review (small
focused brief; review against the harness/engine docs, never the author's tests) -> commit on
PASS -> merge to `master`.
