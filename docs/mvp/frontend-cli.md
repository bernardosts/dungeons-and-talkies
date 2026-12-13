# Frontend CLI Slice-2 (GAP-2 Unit 6) -- Target-State Design Spec

> Status: DESIGN RATIFIED -- unit 6 richer CLI; promote to docs/mvp/frontend-cli.md.
> Contract source of truth: docs/mvp/frontend-api.md (frozen; generated from shipped code at
> commit 48b2aa7; 13 client / 8 server wire types per backend/wire/messages.py:340-371).
> Existing code base: frontend/cli/ Slice-1 (client.py, session.py, approval.py, __main__.py).

## 0. Strategic rationale (locked)

"a richer CLI will provide us the input we need to build the more robust clients later" -- this
spec therefore pins the wire-contract -> CLI-UX mapping cleanly and REUSABLY (section H): the CLI
is one of several plural/interchangeable dumb pipes (CONTINUATION_PROMPT.md "Architecture (LOCKED)"
+ "Backend-first"); the backend does not change per frontend. Every mapping in section H is stated
in platform-neutral terms (wire frame in -> user-visible behavior out) so a future web/bot client
can follow the same blueprint without reading CLI code.

Scope (locked): the GAP-2 reconnect/resume/auth CORE + steer + dm_tool_call, single client, one
room. Out of this slice: join/multi-client, edit-approval decisions, history rendering.

---

## A. STRUCTURE: reuse and extend frontend/cli/

Decision (RATIFIED): EXTEND frontend/cli/ IN PLACE. No new top-level directory, no new entry
point; the REPL stays `python -m frontend.cli` (frontend/cli/__main__.py:170-202). In-place keeps
ONE golden-rule surface and lets Slice-2 tests live beside Slice-1 tests.

What is reused UNCHANGED:

- frontend/cli/client.py -- the WireClient transport (stdlib-only SSE + POST; never imports
  backend/engine; sticky StreamEndedError; start()-before-send discipline; client.py:1-23).
  WireClient is per-connection: conn_id is fixed at construction (client.py:67-80), so a reconnect
  MINTS A NEW WireClient instance with a fresh conn_id rather than mutating the old one. This is
  exactly the contract's "fresh conn per attempt" rule (frontend-api.md:81-98) and needs no change
  to the transport. Its documented non-goals (no reconnect, no auth, no seq anchoring) remain
  true: those responsibilities live ABOVE the transport, in the new modules.
- frontend/cli/approval.py -- ApprovalGate (approval.py:44-191), reused verbatim (section F).
- frontend/cli/session.py -- CliSession lifecycle helpers (session.py:40-282), extended, not
  replaced: room.create / session_start / chat / run_turn flows stay as-is.

New modules (stdlib only, same golden rules):

1. frontend/cli/identity.py -- TokenStore: an in-memory store of the single issued token
   (owner_token or player_token) + room_id + is_dm + player_id + invite_code for the running CLI
   process. Issued exactly once, never re-sent (frontend-api.md:92-98); stored immediately on
   receipt (section D).
2. frontend/cli/reconnect.py -- ReconnectController: owns the CURRENT WireClient and implements
   the frozen reconnect recipe (section C): fresh conn_id -> GET /sse/{new} -> auth -> auth_ok ->
   resume. Exposes connect()/reconnect()/close() and the last-seen seq anchor. On success it
   hands a healthy (client, is_dm, last_seq) tuple back to the REPL.
3. frontend/cli/commands.py -- role-gated command dispatch (section B): parses REPL lines,
   enforces DM/PLAYER gating client-side from is_dm, and routes to CliSession / ReconnectController /
   ApprovalGate / steer / dm_tool_call handlers. __main__.py shrinks to: build controller + store,
   run the REPL loop, delegate each line to commands.py.

The _STREAM_END_WARNING in __main__.py:27 ("the DM role is dead... a stream drop forces a new
room") is OBSOLETE once reconnect lands and is REPLACED by the reconnect flow's messaging
(section C). This is the one Slice-1 behavior the unit deliberately reverses.

Golden rules (unchanged, LOCKED for this unit): stdlib-only transport and new modules; ZERO
backend/ or engine/ imports in frontend/cli/ source (grep-enforced done-gate); ruff clean;
pytest green (baseline 813 passed); ASCII clean.

---

## B. REPL UX / COMMAND SET (role-gated)

Command set (RATIFIED): /room /join /session /go /say /steer /cancel /dmtool /approval /close
/leave /reconnect /status /help /quit /exit. One verb per wire type; NO aliases in v1.
/dmtool syntax: "<tool> <json-object>".

Role source of truth: the is_dm flag from auth_ok (frontend-api.md:586-601) after auth on
reconnect; for the INITIAL connection the CLI knows its role from what it did:
room.create success -> DM; room.join success -> PLAYER. There is no roster read needed to light
up DM-gated UI ("auth_ok ... carrying is_dm -- your role, so DM-gated UI can light up without a
roster read", frontend-api.md:391-419). Before any room action the CLI is role-less: only
/room, /join, /quit, /exit, /status, /help, /reconnect are accepted (/status is a local dump;
/exit is shutdown).

DM commands (after /room create):

- /session [title]   -- session_start (Slice-1 behavior, session.py:70-92).
- /go [text]         -- chat (optional) + run_turn + narration printing + parked-approval prompt
                        (Slice-1 _handle_go, __main__.py:86-119), unchanged. The run lifecycle may
                        begin with an optional `queued` harness_state frame before `started`
                        (frontend-api.md:269-284, queued note at :280); queued.turn_seq is a
                        best-effort PREDICTION, never authoritative -- harness_state is the
                        lifecycle truth (4.4, frontend-api.md:506-508; limitation 8 at :705).
                        Note: the server does NOT DM-gate run_turn (3.7 carries no DM-only
                        marker) -- /go DM-gating is a CLIENT-SIDE UX choice for this single-client
                        slice (the server is the enforcement point); a future multi-client slice
                        may open /go to players (client-gate-only change, mirroring decision 5).
- /steer <text>      -- steer frame (frontend-api.md:244-267). Zero frames on success (no ack);
                        print "steer sent" locally. If the room is parked at a gate, steer is
                        ALWAYS a decline (limitation 4) -- the CLI prints a one-line reminder when
                        it sends a steer while a gate is held (section E).
- /cancel            -- cancel frame (frontend-api.md:286-303). The idle-room "no active turn"
                        error frame is an ACK, printed as info, not as a failure.
- /dmtool <tool> <json-object>  -- dm_tool_call frame (frontend-api.md:305-326); await the
                        sender-only dm_tool_result event (4.2) and print payload.result verbatim.
                        Bounded: lock-serialized behind a live turn with a 30 s deadline; on
                        timeout one error frame arrives -- print and return (section E).
- /approval <approve|reject> [approval-id]  -- decide a held gate (frontend-api.md:328-352).
- /close             -- room.close (frontend-api.md:368-389). The ack IS the room-wide
                        room_status CLOSED fan-out; there is no dedicated close frame to wait for.

Player commands (after /join <invite_code> <name>):

- /say <text> (and plain-text shorthand)  -- chat frame; echo LOCALLY only (limitation 1: chat
                        has no ack and no live echo; the line surfaces only on resume replay).
- /approval <approve|reject>  -- DM-gated client-side in v1 (RATIFIED): the contract says the DM
                        resolves it with approval or steer (frontend-api.md:540), so the client
                        refuses this command for players with a local message. Note: the server
                        does NOT DM-gate approval routing -- opening approval to players later is
                        a client-gate-only change.
- /leave             -- room.leave (idempotent; membership preserved).

Common commands (any role / any state):

- /room <name>       -- create room (DM bootstrap; Slice-1). Persist owner_token + invite_code
                        from the room_created payload (frontend-api.md:111-140) into TokenStore.
- /join <invite_code> [name]  -- room.join (frontend-api.md:142-172). Consume the join frame
                        order (history, room_joined, room_status, live snapshot); persist
                        player_token from room_joined; anchor last_seq on the room_joined seq
                        (frontend-api.md:603-620: the join-time event carries a seq; it is the
                        first-resume anchor). History frame: parse roster ONLY for /status; full
                        history rendering is OUT of scope. Note: the room-wide membership_changed
                        event is observed BEFORE the history frame (frontend-api.md:165-168);
                        both carry the same roster data.
- /reconnect         -- manual reconnect (section C). Always available.
- /status            -- local state dump: role (is_dm), room_id, room phase (last room_status),
                        last-seen seq, token held (yes/no, never printed in full).
- /help              -- role-aware help text.
- /quit, /exit       -- clean shutdown (close controller; idempotent).

---

## C. RECONNECT / RESUME / AUTH FLOW

Implements frontend-api.md:81-98 (section 2.3) verbatim; "never a parallel stream" (409 rule,
frontend-api.md:71-79): the old WireClient is closed (client.py close(), idempotent, never
raises) BEFORE a new one is started, so the CLI never holds two live streams for itself.

Algorithm (ReconnectController.reconnect()):

1. Record state: room_id, token (from TokenStore), last_seq (highest event seq seen; section C.1).
2. Mint a FRESH conn_id (env prefix + monotonic counter, e.g. "cli-2", "cli-3" -- never reuse a
   dropped conn_id; a reused id risks the 409 and the dropped record is gone anyway).
3. WireClient(base_url, new_conn_id).start() -- GET /sse/{new_conn_id} (SUBSCRIBE-BEFORE-SEND).
4. Send auth {room_id, token} (frontend-api.md:391-419). Await auth_ok; capture is_dm,
   room_id, player_id. On error frame ("authentication failed" / "unknown room") -> reconnect
   FAILS; the identity is unrecoverable (no v1 recovery path, frontend-api.md:92-98): print the
   failure, drop the token from TokenStore, return to role-less command state.
5. Send resume {room_id, seq: last_seq} (frontend-api.md:174-198). Consume the replay: every
   durable event with seq > last_seq is rendered per section H (narration events, room_status
   transitions, the live run-state snapshot: harness_state started / pending_approval frames).
6. Hand control back: the REPL loop now reads frames from the NEW WireClient; is_dm gating is
   refreshed (a DM stays DM; a conn is never demoted, frontend-api.md:63-64).

Triggers (RATIFIED, decided behavior):

- AUTOMATIC on StreamEndedError anywhere in the frame loop (REPL idle wait, run_turn consume,
  approval tail, dm_tool_result wait): print "stream ended -- reconnecting", run reconnect()
  with bounded retries (3 attempts, 1s/2s/4s backoff). After exhaustion: print the failure, DROP
  the token from TokenStore, and return to role-less command state (the identity may be stale;
  a dead room cannot be resurrected -- no v1 recovery). The user can still /room (new) or /join.
  Manual /reconnect is ALWAYS available for the running session.
- MANUAL via /reconnect at any time (also useful before a known server restart).
- Stream end DURING a parked-approval wait: reconnect may re-deliver the held pending_approval in
  the resume snapshot (frontend-api.md:486-540 join/resume snapshot rule); the REPL re-prompts the
  approval decision from the replayed frame. Stream end during a plain run: the resumed run-state
  snapshot re-anchors the run; no re-send of run_turn (that would violate single-flight and the
  gate rule "run_turn requires no open gate").

C.1 last-seen seq tracking: ReconnectController owns the anchor. Rule (frontend-api.md:603-620):
last-seen = highest seq received on ANY event frame, live or replayed, last-wins; never from
history/narration/room_status/harness_state (no seq). Slice-1 already records event seqs in
CliSession._await_frame (session.py:184-198) and ApprovalGate tail (approval.py:173-177); the
controller centralizes this: every event frame passing through ANY consume loop updates
controller.last_seq. The replayed events themselves keep advancing the anchor, so a second drop
resumes correctly from the highest point ever seen.

---

## D. TOKEN PERSISTENCE (v1 = in-memory; DECIDED)

Facts: owner_token (room.create) / player_token (room.join) are issued EXACTLY ONCE and NEVER
re-sent (frontend-api.md:92-98). Lost token = lost identity; no recovery path in v1.

Design: TokenStore (frontend/cli/identity.py) holds, for the running CLI PROCESS only: room_id,
token, role (is_dm), player_id, invite_code. Write-once on receipt from the room_created /
room_joined payloads; read on every auth during reconnect. The token is NEVER printed (no
full-token echo in /status, logs, or error messages).

Consequence (stated, accepted): the token lives and dies with the CLI process. A dropped stream
WITHIN a running CLI reconnects from memory; RESTARTING the CLI loses the identity and requires a
new room.create (DM) or a fresh join (player). This is consistent with "no v1 recovery" and is
the ratified v1 boundary: v1 persistence is IN-MEMORY ONLY (TokenStore, process lifetime).

DEFERRED (not v1, flagged): disk persistence of the token (survive CLI restart; e.g. a gitignored
state file keyed by room_id). Any future frontend needs this the moment it outlives one process;
recorded in the Out-of-scope list so it is not lost.

---

## E. STEER + DM_TOOL_CALL (DM-only)

steer (frontend-api.md:244-267, limitation 4 at 681-708):

- DM-gated client-side: refused with a local message for players. The server also rejects
  non-DM senders ("only the DM may steer") -- the CLI gate is UX, the server gate is truth.
- Two server behaviors, both ZERO-FRAME (no ack): open-gate steer is consumed as a veto/decline
  of ALL held approvals (steer at a gate ALWAYS declines; no intent classification); closed-gate
  steer is buffered as a dm_steer line. The CLI prints a local confirmation only.
- Anti-blocking rule: the CLI NEVER blocks waiting for a steer ack (there is none). If a steer is
  sent while the REPL is holding a parked gate, the decline surfaces as the gate resolving
  (reaped/declined lifecycle) inside the existing ApprovalGate tail -- ApprovalGate already
  tolerates a reaped state and keeps consuming to terminal (approval.py:139-176). The 30 s reaper
  auto-decline (limitation 4) likewise arrives as harness_state reaped + one narration line +
  continued run; the CLI renders it and does not hang.
- Decline-blindness (limitation 5): declined/reaped gates leave no durable trace; if the CLI
  shows "gate X declined", that record is client-side from live frames only.

dm_tool_call (frontend-api.md:305-326):

- DM-gated client-side; /dmtool <tool> <json-args> parses args as a JSON object (parse failure =
  local error, no frame sent).
- Commits directly (no approval gate), lock-serialized: while a turn runs the call waits, bounded
  by a 30 s deadline; on timeout ONE error frame arrives ("room busy: ..." family) and the engine
  is not called. CLI behavior: wait for dm_tool_result OR error with the standard frame timeout;
  print result verbatim on success; print the error on timeout/failure. Never block the REPL
  indefinitely (frame timeout, not an infinite wait).
- Result visibility: sender-only to the DM; players never see it live and never in resume replay
  (limitation 6 -- no sheet UI may be designed on server frames).

---

## F. APPROVAL

Reuse frontend/cli/approval.py ApprovalGate UNCHANGED for the decision flow: one approval frame
(approve/reject), consume the resumed tail (gate_resolved / narration / terminal harness_state),
ApprovalError on deadline/stream-end (approval.py:44-191). Gating is DM-gated client-side in v1
(RATIFIED): the contract states the DM resolves it with approval or steer
(frontend-api.md:540). The server does NOT DM-gate approval routing, so if the stakeholder later
wants player-decidable gates, that is a client-gate-only change. Changes in this slice:

- The approval PROMPT may now originate from a RESUME replay (a held pending_approval re-delivered
  in the resume snapshot, section C) instead of only from a live run_turn -- same gate, same
  consume logic; the ApprovalGate tail after the decision is identical.
- `gate_resolved` may fire MORE THAN ONCE for the same turn_seq (once per gate resolution plus a
  run-exit close; frontend-api.md:509-510): the ApprovalGate tail treats repeats as idempotent
  and keeps consuming to terminal (approval.py already tolerates non-terminal harness states).
- decision "edit" and the edits field (frontend-api.md:328-352) are OUT of this slice: the CLI
  sends only approve | reject (Slice-1 already does, approval.py:81-90).
- run_turn while a gate is held is rejected by routing ("run_turn requires no open gate"); the
  CLI surfaces the error frame and does not retry automatically.

---

## G. ROLE GATING + SINGLE-ROOM

- Client-side gating from is_dm (section B): DM-only commands (/session, /go, /steer, /cancel,
  /dmtool, /approval-as-decision-maker, /close) are refused locally for players, with a message
  naming the role rule. Server error frames ("only the DM may steer", "authentication required",
  "connection bound to a different room") are still displayed when they arrive -- the client gate
  is UX hygiene, the server is the enforcement point.
- Role refresh: is_dm is re-captured from auth_ok on EVERY reconnect; a stale is_dm never survives
  a reconnect cycle.
- Single-client assumption (stated): exactly one CLI instance, one room, one live stream at a
  time. This respects the v1 hard constraint "exactly one room, no parallel requests" and the
  409 rule (one concurrent stream per conn_id; and per-room single-flight). Multi-client / join
  fan-out demos are OUT of scope.
- No parallel streams: one WireClient alive at any moment; reconnect closes the old client before
  opening the new one (section C).

---

## H. BLUEPRINT: wire type -> CLI UX behavior (platform-neutral)

This table is the reusable mapping. A future web/bot client re-derives its UX from the same
column; the wire side is frozen and identical.

| Wire type (dir) | CLI behavior (blueprint) |
|---|---|
| room.create (C) | /room <name>; persist room_id + invite_code + owner_token (once); role becomes DM |
| room.join (C) | /join <code> [name]; consume history/room_joined/room_status/snapshot; persist player_token; anchor seq on room_joined; role becomes PLAYER |
| auth (C) | sent ONLY by the reconnect recipe (section C step 4); never by user commands |
| resume (C) | sent ONLY by the reconnect recipe (step 5) with highest-seen event seq |
| chat (C) | /say (player) or optional lead-in to /go (DM); echo LOCALLY (no ack, limitation 1) |
| steer (C) | /steer <text> (DM); zero-frame; at-gate steer = decline reminder printed locally |
| run_turn (C) | /go: send, then render the pushed lifecycle (queued (optional) -> started -> narration/events -> terminal); queued.turn_seq is a PREDICTION (4.4) -- harness_state is authoritative |
| cancel (C) | /cancel (DM); idle-room "no active turn" error is an info ack |
| dm_tool_call (C) | /dmtool <tool> <json> (DM); print sender-only dm_tool_result verbatim; 30 s deadline surfaced as an error |
| approval (C) | approve/reject decision on a held gate (live or resume-replayed); edit OUT of slice |
| room.leave (C) | /leave; idempotent; roster unchanged (membership preserved) |
| room.close (C) | /close (DM); ack IS the room-wide room_status CLOSED fan-out |
| session_start (C) | /session [title] (DM); idempotent path echoes session_started, no room_status |
| narration (S) | print text (+ speaker when present); TWO shapes: live frame (no seq) and replay event kind=narration (with seq) -- render both (limitation 2) |
| event (S) | seq anchor update (last-wins); kind-specific rendering: room_created (persist token/invite), world_bound (render world-bound confirmation; durable, arrives on room.create), room_joined (persist token, anchor), room_left (render leave ack / membership note; live-only, excluded from replay), membership_changed (roster for /status; BOTH live-snapshot and replay-fold shapes), session_started (session_id), dm_tool_result (DM result print), chat_appended (replayed lines; dm_steer role never arrives), turn_complete (publish marker, NOT success), room_closed (read-only mode) |
| room_status (S) | phase tracker for /status: OPEN/ACTIVE/CLOSED; CLOSED => resume-only read-only rendering (limitation 3) |
| auth_ok (S) | reconnect step-4 ack: capture is_dm + refresh role gating; never user-visible as data |
| harness_state (S) | authoritative run lifecycle (4.4): drive run UI from this, not turn_complete; canceled stays truth even if a later complete arrives; reaped => auto-decline rendering; failed => pair with the immediately-following error frame |
| pending_approval (S) | render tool/summary/approval_id; prompt the decision; may arrive live OR in a resume snapshot |
| error (S) | display always; scope-aware (sender-only guard/routing/handler errors vs the room-wide failed-run companion); errors are events, never HTTP codes (limitation 9) |
| history (S) | join-only snapshot: roster parsed for /status ONLY; full history rendering OUT of scope; carries no seq -- never an anchor |

---

## Out of scope / deferred (this slice)

- join / multi-client demos (single-client, single-room only; v1 constraint).
- approval decision "edit" + edits field.
- history rendering beyond roster-for-/status.
- Token disk persistence (survive CLI restart) -- DEFERRED future item (section D).
- TLS, WebSocket transport (not mounted by the server anyway), async I/O.
- Any backend change: this unit is frontend-only; a backend gap found is backend debt.

---

## Ratified design decisions (coordinator, this session)

1. Reconnect on stream end is AUTOMATIC: on StreamEndedError anywhere in the frame loop, run
   reconnect() with bounded retries (3 attempts, 1s/2s/4s backoff), then print the failure and
   offer manual /reconnect; manual /reconnect is ALWAYS available. Rationale: the whole point of
   unit 6 is that a stream drop no longer kills the role; making recovery automatic is the
   user-visible proof. Retry policy is observable UX, and it deliberately reverses the Slice-1
   precedent (LOUD warning, hard exit, __main__.py:27).
2. Token persistence v1 is IN-MEMORY ONLY (TokenStore, process lifetime); disk persistence is
   DEFERRED. Rationale: the contract mandates "persist immediately" (frontend-api.md:92-98) but
   says nothing about WHERE; in-memory satisfies "persist" within process lifetime.
3. Command verbs ratified exactly: /room /join /session /go /say /steer /cancel /dmtool /approval
   /close /leave /reconnect /status /help /quit /exit; /dmtool syntax "<tool> <json-object>";
   one verb per wire type; NO aliases in v1. Rationale: keep the blueprint mapping
   one-verb-per-wire-type; aliases (e.g. /s for /steer) deliberately omitted.
4. Structure: extend frontend/cli/ IN PLACE (section A) -- no new directory, no new entry point;
   REPL stays `python -m frontend.cli`; reuse client.py WireClient + approval.py ApprovalGate;
   new modules identity.py / reconnect.py / commands.py. Rationale: in-place keeps ONE
   golden-rule surface and lets Slice-2 tests live beside Slice-1 tests; a new dir would preserve
   Slice-1 byte-for-byte but duplicate the transport.
5. Approval gating is DM-gated client-side in v1. Rationale: the contract states the DM resolves
   gates (frontend-api.md:540 "The DM resolves it with approval or steer"). The server does NOT
   DM-gate approval routing, so if the stakeholder wants player-decidable gates later, that is a
   client-gate-only change.
6. Reconnect retry exhaustion: after 3 failed attempts, DROP the token and return to role-less
   command state. Rationale: a dead room cannot be resurrected by retry (no v1 recovery); keeping
   the token to retry forever would imply a resurrection path that does not exist. The user can
   still /room (new) or /join.
