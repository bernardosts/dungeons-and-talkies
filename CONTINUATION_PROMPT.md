# CONTINUATION_PROMPT -- Dungeons & Talkies session handoff

Purpose: compact session-continuation artifact for D&T, a Python MCP server that is the engine
for an AI Dungeon Master during RPG sessions. Architecture is LOCKED: frontend (dumb pipe) ->
backend (room/session state machine + LangGraph harness) -> MCP engine (atomic tools,
persistence, event log) -> persistence. Backend-first strategy: the backend DoD is achieved,
the wire contract is frozen, FRONTEND SLICE-1 (CLI v1) and GAP-2 units 1-6 are shipped. This
file is a handoff artifact only: current state, TODO, last-task tail, compressed Done archive.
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

- Master tip: the handoff housekeeping commit (this record, CONTINUATION_PROMPT.md compacted
  from ~1180 lines to a handoff artifact), on top of `fec4da9`, `2fbfb26` and `69458aa`.
  Test baseline: **891 passed**. `master` is 4 commits ahead of `origin/master` (NOT pushed;
  repo is PUBLIC at github.com/bernardosts/dungeons-and-talkies). Working tree: clean.
- GAP-2 implementation units 1-6 ALL merged. All four fragility gaps CLOSED (gap 1 proven
  live 2026-12-14, verdict PASS).
- Single immediate next action: **NONE** -- pick an item from the TODO below.

## TODO

### (a) Stakeholder decisions needed

- **R-4**: the T-2 `owner_player_id` sub-clause (leg-2 resume room-match) is separate debt,
  out of unit 5. Its spec home in `docs/mvp/dispatch-reaper.md` must be ratified FIRST before
  implementing.
- **R-6**: RoomCreate `title` required-enforcement was DEFERRED -- the wire class is optional
  with a name-fallback (unit 5 SU-D2 effective values: title else name). The CLI
  `/room <name>` title/name semantics ride with it.
- **Stale unmerged branches**: `feature/harness-doc-fixes` (1 commit) and
  `feature/u4-3-checkpoint-store` (3 commits) -- pre-existing, outside the gap arc;
  disposition is a stakeholder call.
- **`scope.md:76`** encounter claim: owner call (stale-claim reconciliation).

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
- B7 flags: `EngineClient` lacks `encounter_get` (encounter refresh write-only/absent); engine
  `character.list` scan covers npcs/ only with world_id -- verify PC coverage when the frontend
  needs it; mid-fanout sink failure = partial delivery.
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

## Last task (post-handoff cleanup session, 2026-12-16)

Concise record of the three commits at the tip; nothing else happened in this session.

- `69458aa` (fix): rpg_system whitelist enforced bridge-side in `_on_room_create` BEFORE
  world.create; formal sender-only Error
  `"invalid rpg_system: {value!r} not in {sorted(RPG_SYSTEMS)}"`. The frozen string was
  ratified same-unit in host-bridge.md 6.2 + frontend-api.md (D1 precedent). Review BLOCK on
  the doc ratification -> fixed -> re-review PASS. Suite 890 -> 891.
- `2fbfb26` (docs): struck adjacent stale encounter claims in prompt-strategy.md:18/:29 and
  host-design.md:167. Review BLOCK on the :18 placeholder-list contradiction -> fixed ->
  re-review PASS.
- `fec4da9` (docs): handoff record sync. NB-2 (stale "refresh roster/encounter" claims)
  verified ALREADY DONE by `a9d893c`/`f774e22` -- the carry list was stale; no unit needed.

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

Workflow per unit (AGENTS.md): branch -> small unit -> independent adversarial review (small
focused brief; review against the harness/engine docs, never the author's tests) -> commit on
PASS -> merge to `master`.
