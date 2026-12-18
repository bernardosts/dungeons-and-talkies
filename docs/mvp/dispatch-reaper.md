# Dispatch gates, reaper & transport residual -- target-state spec

> Status: NOT IMPLEMENTED -- design CLOSED (GAP-2 design session;
> Option A confirmed -- keep the 30 s auto-decline for v1; OQ-R1
> ratified "connection bound to a different room"; OQ-R2 DEFER -- all
> ruled by the coordinator under stakeholder delegation, see section 5.3).
> ASCII only.
> Scope: the dispatch-layer residual contract (backend/wire/dispatch.py +
> backend/host_server.py inbound seam) and the DM-absent gate semantics
> (backend/harness/dispatcher.py reaper). All line numbers verified
> against the working tree at design time.
>
> Feeds and is fed by: room-player.md, connection-registry.md,
> host-bridge.md (all CLOSED; this unit consumes their frozen
> interfaces).

---

## 0. VERIFIED CURRENT-STATE LINE MAP

### 0.1 Gate sites today (all role-based, none Player.is_dm) -- backend/wire/dispatch.py

- :59-60   `class DispatchError(WireValidationError)` -- message is what the sender sees.
- :64-73   `RouteInput` carries exactly: `message`, `conn: Connection | None`, `registry`.
- :119     `def route(input: RouteInput) -> RouteResult`.
- :154-155 steer gate:        `if conn is None or conn.role != Role.DM` -> "only the DM may steer".
- :157-159 run_turn gate:     open-gate check -> "run_turn requires no open gate".
- :162-163 cancel gate:       "only the DM may cancel".
- :165-167 approval gate:     open-gate check only -> "approval requires an open gate". NO role gate.
- :170-171 dm_tool_call gate: "only the DM may call tools".
- :176-177 session_start gate:"only the DM may start a session".
- :182-183 room.close gate:   "only the DM may close the room".

The module docstring (dispatch.py:1-25 region) promises purity: imports only the wire
protocol and session-registry units; stdlib only; no engine/game/disk deps.

### 0.2 Transport / inbound seam -- backend/host_server.py

- :12-17   module docstring: documents the 409 (W-SSE409) rationale -- WirePushSink keeps ONE
           queue + subscribed-flag per conn_id; two streams on one conn_id split-brain frames.
- :128     `active_sse: set[str]` on app.state.
- :151-154 SSE teardown: discard active_sse mark, `registry.remove(conn_id)` (teardown-driven
           drop; Starlette closes promptly even on idle streams).
- :170     `active_sse = app.state.active_sse_streams` (409 guard state read).
- :173-177 409 guard: `if conn_id in active_sse:` -> JSONResponse 409
           {"error": "sse stream already active for this connection"}.
- :181-182 register-if-absent at GET: `registry.register(conn_id, identity=None, role=Role.PLAYER)`
           when `registry.get(conn_id) is None`.
- :183     `active_sse.add(conn_id)` (after successful register; register failure must not leak a mark).
- :199-200 missing X-Conn-Id -> JSONResponse 400 {"error": "missing or unknown connection id (X-Conn-Id)"}.
- :202-210 register-if-absent at POST: `conn = registry.get(conn_id)` (:208); if None,
           `registry.register(conn_id, identity=None, role=Role.PLAYER)` (:210). THIS IS THE BLOCK
           the transport contract calls :208-212; it self-registers ANY conn_id at inbound,
           bypassing the 400 that the same function already has for a missing header.
- :211     `session = _HttpInboundSession(conn=conn, registry=app.state.registry, sink=app.state.sink)`.
- :98      `result = route(RouteInput(msg, self._conn, self._registry))`.
- :100-101 DispatchError/WireValidationError -> `self._emit_error(str(exc))` (verbatim).
- :119-122 `_emit_error` pushes an Error event to the sender conn only.

Second route() call site (not used in the v1 SSE deployment, but compiled/tested):
backend/wire/ws_transport.py:174 -- `route(RouteInput(msg, self._conn, self._registry))` inside
WebSocketSession.run(); same DispatchError -> _emit_error pattern (:175-177).

### 0.3 The reaper -- backend/harness/dispatcher.py

- :29-34   comment block (Unit H4 / request-lifecycle.md section 12) + `REAPER_NARRATION_TEXT =
           "the DM is slow to respond; nothing happens"` (:34).
- :85      `_decision_waiters: dict[str, asyncio.Future]` (per-room parked waiter).
- :87-88   `self._reaper_timeout = 30.0` -- set in `__init__` (:40); NOT a constructor parameter,
           NOT env-configurable, NOT a module constant. Hard-coded. The "30 s" figure is
           CONFIRMED.
- :336-380 gate-open branch of the graph loop:
    - :354 `self._held_approvals[room_id] = held` (snapshot memory, H3).
    - :358 comment: "Gate open: interrupt is HELD; park and wait for the DM decision
      (reaped on timeout)".
    - :360 `decision = await self._wait_for_decision(room_id)`.
    - :361-365 on decision: close gate, emit `gate_resolved` (:365).
    - :369   clear held approvals.
    - :375-380 set RUNNING; `aupdate_state(..., dm_decision=decision)` -- the graph RESUMES
      from the decision; the run is NOT terminal at the gate.
- :446-450 `set_room_decision` (SYNC): looks up `_decision_waiters[room_id]`; no-op if absent
           or already resolved. Safe to call from any thread context.
- :453-481 `_wait_for_decision` -- THE reaper mechanism:
    - :456-457 creates a future per park, stores it in `_decision_waiters`.
    - :459    `asyncio.wait_for(future, timeout=self._reaper_timeout)` -- THE ONLY TRIGGER.
      There is no timer task, no scheduler, no watchdog. The reaper is a per-park deadline
      armed when the run parks at a gate.
    - On timeout (:466-480): emit `harness_state("reaped", turn_seq)` (:471, LIVE-ONLY);
      clear held approvals (:474); emit the narration `REAPER_NARRATION_TEXT` (:476-478);
      return `{"action": "decline", "approval_id": None}` (:480).
    - finally: pop the waiter (:481) -- a late `set_room_decision` after the pop is a no-op.
- :248-254 `run_turn` finally-block: emits `gate_resolved` (:250) and clears held approvals
           (:254) if the run ends while a gate is held.
- :484-510 `on_cancel`: resolves a parked future with the SAME decline shape
           (`future.set_result({"action": "decline", "approval_id": None})` at :505).

Key structural fact: HarnessDispatcher has NO reference to ConnectionRegistry or to anything
wire-layer except the injected emitter (ctor :40-90). The dispatcher cannot today know
whether the DM is connected.

### 0.4 Emit seam -- backend/host_bridge.py

- :135-137 `_EMIT_PERSISTABLE_KINDS = frozenset({"turn_complete", "dm_tool_result",
           "room_joined", "room_left", "membership_changed"})`.
- :223     `def emit(...)`. Unknown kinds -> ValueError (host-bridge.md emission discipline,
           guard at host_bridge.py:281-285).
- :255-269 `gate_resolved` branch: `registry.close_gate(room_id)` (:259-260) then
           `_build_event("harness_state", {"state": "gate_resolved", ...})` (:261-266) --
           LIVE-ONLY, no record_event, no seq. `pending_approval` branch: `registry.open_gate`
           (:269-270) then falls through to room fan-out.
- :292-317 narration branch: PERSISTS via `record_event` (store kind "narration", gets a seq)
           BEFORE fanning the live frame out. => THE REAPER NARRATION IS DURABLE.
- :213-218 `_emit_to_room`: fan-out to every conn bound to room_id via the sink.
- :382-390 `_build_event` for harness_state / gate_resolved lifecycle frames: LIVE-ONLY.
- :326-360 `_run_snapshot` (H3): a reconnecting client re-receives held `pending_approval`
           payloads while PAUSED_AT_GATE.

### 0.5 Spec sources (docs, read-only)

- docs/mvp/harness.md:293 -- reaper spec: "auto-declining the gated tool with a narrated
  'the DM is slow to respond; nothing happens' and continues, so 3-4 async players are not
  blocked by one absent DM."
- docs/mvp/host-design.md:188-195 -- section 3.7 "Reaper (auto-decline of an undecided gate)".
- docs/mvp/frontend-api.md:645-646 -- limitation 5: reaper auto-declines after 30 s.
- docs/mvp/frontend-api.md:647-648 -- limitation 6 "Decline-blindness": a declined gate
  (steer / cancel / reaper) leaves NO durable event; `pending_approval` and `gate_resolved`
  are live-only.
- docs/mvp/frontend-api.md limitation 9 (:706 region) -- "POST /inbound answers 200 except
  for the HTTP-level exceptions: a missing X-Conn-Id header is a 400, an UNKNOWN X-Conn-Id is
  also a 400 (no record is created -- records are born ONLY by GET /sse/{conn_id}), and a
  second concurrent stream is a 409". NOTE: the unknown-conn_id 400 (section A.2.1) is now
  covered above -- wire-unit doc debt CLOSED.

### 0.6 Registry facts (connection-registry.md, re-confirmed against backend/wire/session_registry.py)

- `Connection` dataclass at :35 region carries `player_id`, `room_id`, `role`, `display_name`.
- `register` at :80; `Role` enum at :23. connection-registry.md (CLOSED) changes register to a
  plain `register(conn_id)` (unauthenticated record) plus atomic `authenticate(...)`; that is
  the WIRE unit's implementation scope -- this unit designs ONLY what dispatch/host_server
  consume.

---

## 1. PART A: DISPATCHER RESIDUAL CONTRACT

### A.1 How dispatch reaches Player.is_dm

Gates to convert (all in backend/wire/dispatch.py, messages verbatim unchanged):

    site            today's predicate                    message (verbatim, unchanged)
    :154-155        conn.role != Role.DM                 "only the DM may steer"
    :162-163        conn.role != Role.DM                 "only the DM may cancel"
    :170-171        conn.role != Role.DM                 "only the DM may call tools"
    :176-177        conn.role != Role.DM                 "only the DM may start a session"
    :182-183        conn.role != Role.DM                 "only the DM may close the room"

The authoritative predicate is the chain ruled in connection-registry.md 5.1 (and
host-bridge.md 6.1 step 4):

    authenticated conn -> manager.get_room(conn.room_id) -> room.find_player(conn.player_id)
                        -> player.is_dm

NOTE: the Room unit (Player, is_dm, find_player_by_token, token hashing) is DESIGN-CLOSED but
NOT YET IMPLEMENTED (verified: zero hits for is_dm/find_player/token in backend/room_session.py
and session_state.py). This contract therefore specifies against the Room unit's frozen
interface, to be consumed once that unit's implementation lands.

#### Chosen mechanism: a REQUIRED resolver callable on RouteInput (the boring option)

    RouteInput gains one field:

        resolve_is_dm: Callable[[Connection | None], bool]

    It is REQUIRED (no default). route() replaces the five `conn.role != Role.DM` checks with
    `not input.resolve_is_dm(conn)` (the gated set is now seven: run_turn/approval added per
    the GAP-1 ruling, frontend-web.md section 7). The auth gate (A.2) guarantees conn is not None and
    conn.player_id is not None before any DM gate is reachable; the `Connection | None`
    parameter type exists only for defense in depth (the ws_transport call site).

#### Why a callable and NOT room-manager-on-RouteInput (the argument)

1. dispatch.py's module contract is explicit purity: "imports only the wire protocol and
   session-registry units", "stdlib only ... no engine/game dependencies". Injecting
   RoomSessionManager drags backend.room_session (event store, phase machine, locks) into a
   pure routing module and into its test suite. Both CLOSED designs protect this seam; the
   cheapest way to keep it protected is to not widen dispatch.py's imports at all.
2. A callable is a one-field diff to RouteInput, zero new imports, and trivially
   testable (a lambda in tests; a real closure in production).
3. Fail-loud beats fail-silent: a REQUIRED field means the ws_transport call site
   (ws_transport.py:174) and the HTTP call site (host_server.py:98) are forced by the type
   checker to supply a resolver. An optional field defaulting to "deny everything" would
   recreate exactly the silent-veto failure class this unit exists to kill.

#### Where the resolver lives (implementation placement contract)

- NOT in dispatch.py (purity). Boring placement: a module-level factory in
  backend/host_server.py, built once in the lifespan:

      def make_is_dm_resolver(room_manager) -> Callable[[Connection | None], bool]:
          def resolve(conn: Connection | None) -> bool:
              if conn is None or conn.player_id is None or conn.room_id is None:
                  return False
              try:
                  room = room_manager.get_room(conn.room_id)
              except Exception:            # RoomNotFoundError etc.
                  return False            # FAIL-CLOSED
              player = room.find_player(conn.player_id)   # Room unit interface
              return bool(player is not None and player.is_dm)
          return resolve

- FAIL-CLOSED rule (invariant R-I-4): anything unresolvable -- no conn, no player_id,
  unknown room, missing player -- resolves to NOT DM. The gated sender gets its verbatim
  "only the DM may ..." error. A closed room is still in the manager (close_room at
  room_session.py:237-251 flips phase, never removes the session), so the repeat-`room.close`
  idempotent-ack path still resolves the DM correctly.
- ws_transport.py (:174) supplies the same factory result injected at construction, or a
  fail-closed `lambda conn: False` if the WS transport is left unused in v1; it must not
  crash at import time. (WS transport is outside v1 deployment scope; this is a compile
  hygiene requirement only.)

### A.2 Authentication gate ordering + HTTP 400 at inbound

#### A.2.1 What happens at transport (host_server.py)

1. GET /sse (_sse_endpoint):
   - The 409 guard (:170-177) STAYS EXACTLY AS IS (see A.2.3).
   - The register-if-absent block (:181-182) becomes the plain unauthenticated register
     from connection-registry.md 3.2 step 1: `registry.register(conn_id)` -- no identity,
     no role. Order is preserved: register BEFORE `active_sse.add(conn_id)` (:183); a
     failing register must not leak a mark (existing comment at :179-180 already encodes
     this).
   - The GET does NOT authenticate. Identity arrives only via a subsequent `auth` inbound
     frame (connection-registry.md 3.2 step 2). No new HTTP surface.

2. POST /inbound (_inbound_endpoint):
   - Missing X-Conn-Id header -> 400 (:199-200), unchanged.
   - The register-if-absent block (:202-210) is REPLACED by a bare lookup + 400:

         conn = app.state.registry.get(conn_id)
         if conn is None:
             return JSONResponse(
                 {"error": "missing or unknown connection id (X-Conn-Id)"},
                 status_code=400,
             )

     The 400 body string is REUSED VERBATIM from :200 (boring: one unknown-conn vocabulary
     entry for both the missing-header and unknown-id cases; both are "this conn_id is not
     yours to speak with"). No record is ever created by POST -- records are created by GET
     only. This closes the self-registration bypass where POST accepts any conn_id.

   - Ordering inside the endpoint is fixed: (1) header check -> 400; (2) conn lookup ->
     400; (3) parse frame (WireValidationError still becomes a 200 + error frame via
     _emit_error, host_server.py:96-101 region); (4) route(). The 400s must precede parsing
     because the error frame needs a bound conn to be pushed to; a 400 has no stream.

#### A.2.2 What happens in route() -- the new gate ladder (order is normative)

    1. extract mtype / room_id (unchanged code paths);
    2. AUTH GATE (single new site, placed immediately before the per-type branching):
         if mtype not in {"room.create", "room.join", "auth"}
            and (conn is None or conn.player_id is None):
             raise DispatchError("authentication required")
       - The exemption set is exactly {room.create, room.join, auth} per
         connection-registry.md 3.5 / host-bridge.md 6.1 step 2.
       - "authentication required" is the verbatim host-bridge.md 6.2-table string.
    3. resume binding check (new, resume-only): the authenticated conn must be bound to
       msg.room_id (host-bridge.md 6.1 step 3). On mismatch: raise DispatchError with
       the string "connection bound to a different room" -- a RATIFIED 6.2 row
       (OQ-R1, section 5.3). The check lives in dispatch.py (it is a pure field comparison;
       the bridge handler never sees the mismatched frame).
    4. the five original DM gates, each now `not input.resolve_is_dm(conn)`, messages verbatim (A.1).
    5. run_turn / approval: now ALSO carry the leg-3 DM gate (stakeholder ruling,
       frontend-web.md section 7, GAP-1 closure: "only the DM may run a turn" /
       "only the DM may approve"); their open-gate checks remain and are now
       reachable only by the DM.

PRECEDENCE RULING (order is normative for combined cases):
    (1) TRANSPORT-LEVEL PARSE ERRORS WIN -- from_json runs BEFORE route()
        (ws_transport.py:172-178, re-verified: from_json at :173, route at
        :174, both inside the same try; HTTP inbound parses at
        host_server.py:215-220 before process()/route()), so a frame that
        does not parse never reaches any gate below.
    (2) UNKNOWN CONN_ID = HTTP 400 AT INBOUND (A.2.1) -- before any gate.
    (3) AUTHENTICATION GATE (step 2 above).
    (4) PER-TYPE BRANCHING -- including route()'s UNKNOWN outcome
        (dispatch.py:189) and the "not implemented: {action}" path
        (host_server.py:103-111, re-verified).
    CONSEQUENCE (host-bridge.md B-I-7): an UNAUTHENTICATED conn sending
    an action TYPE that passes wire parsing but routes nowhere (UNKNOWN /
    not-implemented) gets "authentication required" -- (3) precedes (4).
    A truly unparsable frame from an unauthenticated conn still yields
    the transport parse error -- (1) precedes (3).

Note on approval (dispatch.py:175-176): approval IS role-gated -- DM-only ("only the DM
may approve") per the stakeholder ruling (frontend-web.md section 7; GAP-1 closure).
NG-C8 is CLOSED. The reaper-relevant consequence (section 2.2, A3) correspondingly no
longer includes approval by non-DM players.

#### A.2.3 What the 409 becomes under fresh-conn_id-per-stream (OQ-C1(a), RULED)

The 409 guard STAYS, unchanged in behavior:

- OQ-C1(a) ruled fresh conn_id per stream: the client never re-GETs a live or half-dead
  conn_id. A stale `active_sse` mark left by a silently-dropped stream can therefore only
  ever block a duplicate GET on the SAME conn_id -- which a well-behaved client never
  issues. The concern ("stale mark blocks the DM's reconnect") is void by construction
  under rule (a), because the reconnect uses a NEW conn_id and a NEW mark.
- The guard keeps its original purpose (host_server.py:12-17 docstring): WirePushSink keeps
  one queue per conn_id; two concurrent streams on one conn_id split-brain frames. That
  failure mode is conn_id-local and survives the Connection design untouched.
- Remaining 409 cases in v1: exactly one -- a second concurrent GET (or, if the wire unit
  keeps one, second concurrent inbound stream per the 409 note at frontend-api.md limitation
  10) on a conn_id already marked. No other 409s are introduced or removed anywhere in this
  unit's scope.

Summary: the 400 at inbound replaces the register-if-absent block; the 409 guard is
confirmed retained; no NEW 409 semantics exist; no other status codes change.

### A.3 Error-vocabulary wiring (host-bridge.md 6.2 -> dispatch layer verbatim)

Channel already exists and needs no change: route() raises DispatchError;
host_server.py:100-101 catches and calls `_emit_error(str(exc))` (:119-122) which pushes the
message as an Error event to the sender conn; ws_transport.py:175-177 identical. Nothing
between route() and the wire rewrites the string.

Dispatch layer OWNS (must be verbatim):

    "authentication required"            (new auth gate, A.2.2 step 2)
    "connection bound to a different room" (resume binding mismatch, A.2.2 step 3;
                                            OQ-R1 RATIFIED -- ratified 6.2 row in
                                            host-bridge.md)
    "only the DM may steer"              (unchanged)
    "only the DM may cancel"             (unchanged)
    "only the DM may call tools"         (unchanged)
    "only the DM may start a session"    (unchanged)
    "only the DM may close the room"     (unchanged)
    "only the DM may run a turn"         (leg-3 DM gate, GAP-1 ruling,
                                          frontend-web.md section 7)
    "only the DM may approve"            (leg-3 DM gate, GAP-1 ruling,
                                          frontend-web.md section 7)
    "run_turn requires no open gate"     (unchanged; DM-reachable only)
    "approval requires an open gate"     (unchanged; DM-reachable only)

Transport layer OWNS:

    "missing or unknown connection id (X-Conn-Id)"  (both 400 cases, host_server.py:200 reused)
    "sse stream already active for this connection" (409, unchanged)

Bridge/handler layer OWNS (listed for completeness -- NOT this unit's strings, but the same
verbatim discipline; host-bridge.md's contract):

    "authentication failed", "connection already authenticated", "unknown room: {room_id}",
    "room is full: {room_id}", "name already taken: {display_name}", "invalid engine_config:
    {detail}" (host-bridge.md 6.2).

VOCABULARY GAP -- CLOSED: the resume-room-mismatch string (A.2.2 step 3) was missing from
the host-bridge.md 6.2 table when this unit was drafted; OQ-R1 has since been RATIFIED
("connection bound to a different room") and the ratified row now EXISTS in host-bridge.md
6.2 (dispatch-layer source). The hole is plugged by the coordinator ruling, not by this
unit.

---

## 2. PART B: GATE SEMANTICS WHILE THE DM IS ABSENT

### 2.1 The reaper mechanism, re-verified

- ACTUAL CONSTANT: 30.0 seconds, `self._reaper_timeout` at backend/harness/dispatcher.py:88.
  Set in __init__; hard-coded; not a constructor parameter; not env-configurable. The
  "30 s" is confirmed, but note the doc fragility: frontend-api.md:645 and harness.md:293
  state 30 s as spec while the code holds it as an inline literal (fix: D-1 below).
- WHAT FIRES IT: no timer, no task, no scheduler. It is `asyncio.wait_for(future, timeout)`
  at dispatcher.py:459, inside `_wait_for_decision` (:453-481), awaited by the parked run
  itself at :360. The deadline is armed per-gate-open: every gate a turn crosses re-arms a
  fresh 30 s. Consequences: (1) the reaper ONLY fires while a run is parked at a gate -- a
  DM absent from an IDLE room triggers nothing; (2) the clock starts at gate open, NOT at
  DM disconnect -- a DM who drops at gate open has, worst case, the full 30 s minus
  elapsed wait; (3) no reaper exists for "gate open but no run parked" because that state
  cannot occur (open gates exist only inside a parked run).
- EFFECT ON THE RUN: decline is NON-TERMINAL. Sequence on timeout (:466-480):
    1. emit harness_state("reaped", turn_seq) -- live-only, no persist, no seq;
    2. clear held-approval snapshot memory (:474);
    3. emit the fixed narration "the DM is slow to respond; nothing happens" (:476-478) --
       the bridge narration branch (host_bridge.py:292-317) PERSISTS this as store kind
       "narration" with a seq BEFORE the live fan-out. THE ONLY DURABLE TRACE OF THE DECLINE;
    4. return {"action": "decline", "approval_id": None} (:480);
  then the loop resumes: gate_resolved emit (:365, live-only; bridge closes the registry
  gate at :259-260), held memory cleared (:369), state RUNNING, `aupdate_state(dm_decision)`
  (:378-380). The graph continues from apply_dm_decision: the LLM sees the declined tool
  call and the turn runs to its normal terminal (harness_state complete|failed live-only +
  turn_complete event persisted). The run RESUMES AND COMPLETES -- it is not abandoned.
- DOES THE DM EVER LEARN? Only if still connected, via live frames. After a reconnect +
  resume replay, the durable record contains: (a) the fixed narration line (replayed as an
  event with a seq); (b) the turn_complete event. There is NO structured "declined" event;
  distinguishing a reaper decline from a steer/cancel decline on replay requires string-
  matching the fixed narration text. This is frontend-api.md limitation 6
  ("Decline-blindness", :647-648), verified as still true.
- WHAT THE ROOM RECEIVES DURING A DECLINE (DM absent, players possibly present):
    live:  pending_approval (room-wide, host_bridge fall-through fan-out)
           -> up to 30 s of silence
           -> harness_state(reaped) -> Narration(reaper text) -> turn narration frames
           -> harness_state(complete|failed), gate_resolved
    durable (replayable): reaper narration line, subsequent narration lines, turn_complete.
  Empty room (DM alone): every live frame is lost; the persisted set above is what a later
  resume shows.

### 2.2 OPTION A -- keep the 30 s auto-decline (status quo)

Code sites: ZERO. dispatcher.py:88 stays; :453-481 stays; bridge emit branches stay.

Costs / consequences (all verified, none hypothetical):
- A1. While a gate is parked, the room lock is held and `run_turn` is rejected
      ("run_turn requires no open gate", dispatch.py:157-159). Players can wait out at most
      30 s PER GATE, and a turn with N gates can stall up to 30N seconds across its life.
      The stall is bounded, not eliminated.
- A2. Decline is invisible in structured form on replay (limitation 6). A reconnecting DM
      reconstructs "what happened while I was gone" only from narration text and the absence
      of their own decision.
- A3. Escape hatches while the DM is absent: none. Approval is DM-only (stakeholder
      ruling, GAP-1 closure, frontend-web.md section 7), cancel is DM-gated (:162-163) and
      room.close is DM-gated (:182-183), so with the DM absent the 30 s reaper auto-decline
      is the ONLY guaranteed unblock. This matches harness.md:293's stated design intent
      ("so 3-4 async players are not blocked by one absent DM").
- A4. The Connection design makes "DM absent" recoverable, which shrinks the problem:
      token auth + fresh conn_id (C-I-5/C-I-8) means the DM can drop, reconnect, re-auth,
      and resume INSIDE the window; the resume snapshot re-emits the held pending_approval
      payloads (host_bridge.py:326-360), so the reconnecting DM sees exactly the gate it
      missed and can decide via `approval` or `steer`. The permanent-dead-end half of the
      DM-absence failure is fixed by the Connection unit, not here.
- A5. Race at the boundary: an approval arriving concurrently with the timeout is safe --
      wait_for cancels the future on timeout and the finally-pop (:481) removes the waiter,
      so a late `set_room_decision` (:446) is a no-op, never a crash.

Frontend UX line (for the frontend unit, verbatim): "If the DM is not present and does not
re-authenticate before the gate's 30 s window expires, the tool call is auto-declined and
the run continues to completion. The client will not receive a durable 'declined' event;
the only durable trace is the narration line 'the DM is slow to respond; nothing happens'.
A DM who reconnects and re-authenticates before the window can still decide; resume
replays the held approval prompt."

### 2.3 OPTION B -- reconnect-aware parking with a ceiling (REJECTED for v1)

Sketch: on timeout, instead of declining, check whether the DM is still absent; while
absent, park (re-arm or extend); when the DM returns, accept their decision; enforce a
total-wait ceiling, after which fall back to A's decline.

Mapped to code sites (what it would take):

- B-1. ABSENCE DETECTION. HarnessDispatcher has no registry/room knowledge (ctor :40-90,
      verified). Two implementations, both costly:
      (i) inject ConnectionRegistry + an is_dm resolver into the dispatcher -- a NEW
          dependency direction (harness -> wire + room) that inverts the emitter-seam
          discipline (dispatcher emits through an injected callable TODAY and nothing else
          host-shaped);
      (ii) bridge-side watchdog: the bridge (which owns registry + dispatcher) would have
          to re-arm or veto the dispatcher's park, which requires the dispatcher's park
          primitive to become settable/resumable -- an API change to :453-481 plus new
          state (parked-with-absent-DM vs parked-with-present-DM), plus a timer task (the
          reaper is today trigger-free; B needs a real scheduler to notice DM return if
          the future path is restructured).
- B-2. CEILING SEMANTICS. Without a ceiling the run hangs forever holding the room lock --
      exactly the failure the reaper's comment block cites (dispatcher.py:461-462 region:
      a hung gate blocks the async players). So the ceiling is mandatory, and after it,
      the outcome is A's decline. Therefore in the common absent case B = A + delay:
      same final state (declined, run continues), strictly longer lock hold, strictly
      longer player block. B is better ONLY for a DM who returns after the old 30 s but
      before the ceiling -- a population whose existence depends entirely on client
      reconnect behavior, and which the Connection unit already serves via fast reconnect
      inside A's window.
- B-3. NEW RACES AND STATES: DM returning exactly at ceiling expiry (decision vs decline
      in flight; today's no-op-late-decision safety at :446-450/:481 would need re-derivation);
      presence flapping while parked; snapshot semantics (held_approvals retained longer --
      _run_snapshot must keep re-emitting); a new narration variant or conditional text for
      the ceiling decline (REAPER_NARRATION_TEXT is a fixed string today, :34); test matrix
      for timer manipulation, ceiling boundary, cancel-during-parked.
- B-4. NOTHING GAINED WHERE IT HURTS MOST. The worst experience A has is A2 (decline
      invisible). B does not fix that at all; the fix is the persistence option in 2.5.

Verdict on B: NOT absorbable in v1. It adds cross-layer machinery (B-1), new state and
races (B-3), and pays a strictly-worse common-case latency (B-2) to fix a problem the
Connection unit already addresses (A4).

### 2.4 DECISION: KEEP OPTION A (the 30 s auto-decline) FOR V1

Ruled on evidence:

1. The mechanism is spec'd, documented, and implemented (harness.md:293, host-design.md
   section 3.7, frontend-api.md limitation 5, dispatcher.py:88/:453-481). Zero code delta.
2. Its failure is bounded and non-terminal: bounded stall per gate (<= 30 s), decline
   continues the run to completion, and the decline narration is persisted.
3. The reason it exists -- one absent DM must not block 3-4 async players -- is the stated
   design intent, and the Connection unit removes the permanent form of "absent"
   (token-authenticated reconnect restores DM authority inside the window; resume
   re-emits the held approval).
4. Option B is strictly worse for the run in the common case (same decline, longer lock),
   needs a dependency direction both CLOSED designs carefully avoid, and still ends in A's
   outcome after its ceiling.
5. The real weakness (decline-blindness, limitation 6) is orthogonal to A-vs-B and is
   scoped separately as option D1 in 2.5 -- deferring the decision does not force us to
   ship the blindness; the persistence option is independent of the parking option.

Deltas this decision DOES require (small; Part A already carries the bulk):
- D-1: the reaper constant should be lifted from an inline literal (:88) to a named module
  constant (e.g. REAPER_TIMEOUT_SECONDS = 30.0) in the same change that touches the
  dispatcher, so the spec figure (frontend-api.md, harness.md) and the code share one
  source. Value stays 30.0. Not a behavior change.
- D-2: documentation accuracy: frontend-api.md limitation 9 must be amended when the
  unknown-conn_id 400 lands (wire unit); the UX line in 2.2 must reach the frontend unit.

### 2.5 Scoped design option D1 -- persist gate outcomes (OPTION, DEFERRED)

Today: decline-blindness is real (verified: gate_resolved and harness_state are
live-only; _EMIT_PERSISTABLE_KINDS at host_bridge.py:135-137 has no gate-outcome kind).

Proposed shape (NOT v1; kept here so a future unit does not re-derive it): a persisted
event kind `gate_resolved` (or a distinct `gate_outcome`) with payload
{"turn_seq": int, "outcome": "approved"|"declined"|"reaped"|"canceled",
"approval_ids": [str]}:

- Emission sites that must change (all in dispatcher.py): the post-decision emit (:365)
  must carry the decision's outcome; the reaper decline (:466-480) must mark "reaped";
  on_cancel (:484-510) must mark "canceled"; the run_turn-finally emit (:250) likewise.
- Payload capture reorder: approval_ids/summaries live in _held_approvals, which is
  CLEARED at each resolve site (:369, :474, :508 region, :254). Capture must happen
  BEFORE the clear at all four sites -- this reorder is the actual cost; a missed site
  persists an empty outcome silently.
- Bridge: add the kind to _EMIT_PERSISTABLE_KINDS (host_bridge.py:135-137) and persist
  before fan-out; the live frame keeps existing.
- RoomSessionManager: the emit guard (host_bridge.py:281-285) REQUIRES a fold arm first
  (closed-design contract host-bridge.md B-I-3). A no-op fold (like room_left's wire-only
  fold, room_session.py fold region) suffices; the event exists for replay, not state.
- Replay decision: INCLUDE in resume replay (otherwise it is write-only and pointless),
  which means host-bridge.md 4(b)'s exclusion set must NOT exclude it -- cross-unit
  coordination required.
- Docs: frontend-api.md limitation 6 is DELETED/replaced; wire schema grows one event
  shape.

Cost estimate: MEDIUM. Four dispatcher sites + payload capture reorder + bridge branch +
fold arm + two frozen-doc amendments + replay-set coordination. Touches the live-vs-
persisted split that the RESUME unit owns and two frozen wire contracts.

DISPOSITION: DEFER from v1 (ruled; OQ-R2). Ship limitation 6 with the explicit UX line
from 2.2; D1 is the FIRST candidate follow-up because (a) it fixes documented limitation
6, (b) it is a prerequisite for any future OPTION B (parking decisions are unobservable
today), and (c) it can be ruled in or out without touching anything in this unit's v1
scope. If a future coordinator rules D1 IN, invariant R-I-9 flips accordingly -- that is
why R-I-9 is written as a conditional.

---

## 3. INVARIANTS (numbered, testable)

R-I-1  (gate ladder order). In route(): the auth gate is evaluated before any per-type
       branching; exemption set is exactly {"room.create", "room.join", "auth"}; a frame
       of any other type with conn is None or conn.player_id is None raises DispatchError
       with the EXACT string "authentication required" and no handler runs.
R-I-2  (no new dispatch imports). backend/wire/dispatch.py imports no module outside the
       wire package and stdlib after this unit's changes (grep-enforced); RoomSessionManager
       is never referenced from dispatch.py.
R-I-3  (required resolver). RouteInput.resolve_is_dm is a required field; every route()
       call site (host_server.py, ws_transport.py) supplies it; the type checker fails the
       build if any is missing. No default value exists on the field.
R-I-4  (fail-closed resolver). For any of: conn is None, conn.player_id is None,
       conn.room_id is None, unknown room_id, missing player -- resolve_is_dm returns
       False, and the gated sender receives its verbatim "only the DM may ..." error.
       A closed room still resolves (rooms are never removed from the manager on close).
R-I-5  (verbatim DM messages). The seven gate messages ("only the DM may steer",
       "only the DM may cancel", "only the DM may call tools", "only the DM may start a
       session", "only the DM may close the room", "only the DM may run a turn",
       "only the DM may approve") are byte-identical pre- and post-change.
R-I-6  (inbound 400). POST /inbound with a header value absent from the registry returns
       HTTP 400 with body {"error": "missing or unknown connection id (X-Conn-Id)"} and
       creates NO registry record; a valid conn_id that is unauthenticated still passes
       the transport and is rejected only by the in-route auth gate (200 + error frame).
R-I-7  (409 retention). The concurrent-stream 409 guard is retained unchanged in behavior;
       under fresh-conn_id-per-stream it can only fire for a duplicate stream on the SAME
       conn_id. No other endpoint changes status codes.
R-I-8  (reaper semantics unchanged). _reaper_timeout remains 30.0 (now a named constant);
       the reaper fires only via asyncio.wait_for at gate park; a reaper decline is
       non-terminal: the run resumes and reaches exactly one terminal outcome.
R-I-9  (no new persisted kinds in v1). _EMIT_PERSISTABLE_KINDS is unchanged in v1; the
       durable record of a decline is exactly the reaper narration line plus
       turn_complete. (CONDITIONAL: if a future coordinator rules D1 IN, this inverts to
       "gate outcome is persisted with a fold arm and is included in resume replay".)
R-I-10 (late decision safety). A set_room_decision arriving after a reaper timeout or
       after run end is a no-op: never an exception, never a frame for the resolved gate.
R-I-11 (approval role-gated). approval requires authentication AND the DM role: the auth
       gate from R-I-1 plus the leg-3 DM gate ("only the DM may approve"). SUPERSEDES the
       prior auth-only posture (stakeholder ruling, frontend-web.md section 7; GAP-1
       closure; connection-registry.md NG-C8 CLOSED).
R-I-12 (resume binding). resume with conn.room_id != msg.room_id raises DispatchError and
       no handler runs; the mismatch string is the ratified OQ-R1 string (verbatim).

---

## 4. FAILURE FLOWS

FF-1  DM absent, gate opens, DM never reconnects:
       pending_approval (live) -> 30 s -> harness_state(reaped) (live) -> narration
       persisted+live -> graph resumes with decline -> turn completes (turn_complete
       persisted, terminal harness_state live). Durable trace for later replay: narration
       line + turn_complete. No crash path; all frames through the existing emit seam.

FF-2  DM drops at gate open, reconnects within 30 s:
       fresh conn_id -> GET /sse (plain register) -> auth (token) -> resume -> snapshot
       re-emits held pending_approval -> DM approves/steers -> decision resolves the parked
       future -> normal post-decision path (:361-380). No reaper fire.

FF-3  Non-DM player reconnects and sends approval inside the window:
       REFUSED at the leg-3 DM gate -- verbatim "only the DM may approve" (R-I-11 as
       amended; GAP-1 ruling, frontend-web.md section 7). The refusal touches no state:
       the gate keeps its reaper deadline (cf. FF-4); the 30 s auto-decline remains the
       only guaranteed unblock while the DM is absent (see A3).

FF-4  Resolver cannot resolve a DM gate (stale player_id, room missing):
       fail-closed (R-I-4) -> verbatim "only the DM may ..." error to sender; run state
       untouched; the gate keeps its existing reaper deadline.

FF-5  Approval races the reaper timeout:
       wait_for cancels the future; finally-pop removes the waiter; a concurrent or late
       set_room_decision finds no waiter and no-ops (R-I-10). The run declines once,
       exactly. No double-decline frame.

FF-6  run_turn during a parked gate (DM absent or not):
       rejected "run_turn requires no open gate" (dispatch.py:157-159) until the gate
       resolves by decision, reaper, cancel, or close. Unchanged behavior; the stall is
       bounded by the reaper (A1).

FF-7  POST /inbound with unknown X-Conn-Id (conn died and was torn down, or never opened):
       HTTP 400 with the reused string (R-I-6); no record created; client must re-GET with
       a fresh conn_id (connection-registry.md flow).

FF-8  Re-GET on a stale conn_id whose stream dropped silently (teardown not yet detected):
       409 until teardown lands. Under OQ-C1(a) the client uses a fresh conn_id and never
       meets this; if it does (buggy client), the 409 message is unchanged and the client
       must not retry the same id in a loop.

FF-9  room.close repeat by DM after first close:
       room is still in the manager (close_room flips phase only), so the resolver still
       returns True for the DM; bridge idempotent-ack path (host_bridge.py :849 region)
       returns []. No regression from the resolver switch.

---

## 5. NON-GOALS, INTERFACE ASSUMPTIONS, RECORDED RULINGS

### 5.1 Non-goals (explicit)

- NG-R1: Implementing OPTION B (reconnect-aware parking). Analyzed, rejected for v1.
- NG-R2: Making the reaper timeout configurable (env/ctor). Named-constant lift only (D-1);
  value stays 30.0. Configurable knobs are a later, separately justified change.
- NG-R3: Role-gating `approval`: CLOSED by the stakeholder ruling (GAP-1,
  frontend-web.md section 7) -- approval is DM-only (R-I-11 as amended); see FF-3.
- NG-R4: Any keepalive/ping protocol to detect "DM absent" faster. Absence detection for
  the DM is a Room/Connection concern; the reaper does not consume it in v1.
- NG-R5: Changing the live-vs-persisted split beyond what A already implies. D1 is scoped
  but not mandated (2.5); this unit ships no new event kinds (R-I-9).
- NG-R6: The auth implementation itself (token verification, find_player_by_token,
  RoomSession changes). This unit CONSUMES connection-registry.md's frozen interfaces;
  the wire unit implements them.
- NG-R7: Frontend behavior beyond the UX line in 2.2. No UI contracts are invented here.

### 5.2 Interface assumptions (what other units must deliver / expect)

- WIRE UNIT assumes/delivers:
  * registry.register(conn_id) plain form + atomic authenticate per
    connection-registry.md (dispatch consumes conn.player_id/room_id fields only; no other
    registry API change reaches dispatch.py);
  * inbound 400 vocabulary: this unit REUSES the :200 string; the wire unit updated
    frontend-api.md limitation 9 (currently says "a 400 for missing header, an UNKNOWN
    X-Conn-Id also a 400, and a 409 for a second concurrent stream") to cover unknown
    conn_id;
  * ratification of the OQ-R1 resume-mismatch string before docs freeze (DONE -- ratified).
- FRONTEND UNIT assumes:
  * the verbatim UX line in 2.2 (auto-decline at 30 s; no durable declined event;
    reconnect-and-decide flow via resume snapshot);
  * fresh conn_id per stream is client-mandatory (already ruled, OQ-C1(a)); a 409 on the
    same conn_id means "open a NEW stream with a new id", never retry-loop the old one.
- RESUME UNIT assumes:
  * D1 disposition ruling; if D1 lands, gate-outcome events are INSIDE the replay set
    (exclusion-set amendment per host-bridge.md 4(b)).
- ROOM UNIT interface assumed (design-closed, unimplemented): room.find_player(player_id)
  -> Player | None; Player.is_dm: bool. If the Room unit renames these, R-I-3/R-I-4 break
  at the resolver factory -- flagged here so the break is loud at integration, not silent.
- COORDINATOR: D-1 (named constant) is safe to bundle with any dispatcher-touching change.

### 5.3 Recorded rulings (closed -- do not re-litigate)

OQ-R1. Resume-room-mismatch error string. RULED: RATIFIED -- the string is
       "connection bound to a different room" (coordinator ruling under
       stakeholder delegation; matches the 6.2 vocabulary style). The wire unit may
       freeze docs/tests against it. The gate is required by host-bridge.md 6.1 step 3,
       and the ratified string HAS a 6.2 row (host-bridge.md 6.2 -- dispatch-layer
       source).

OQ-R3 (owner_player_id sub-clause). RULED: NOT NEEDED -- close as redundant.
Fundamentals: identity is proven by possession of a secret; the protocol's only
secret is the player token, presented at auth time (the auth frame carries
room_id + token; the server binds conn.player_id from the token-resolved
player). The resume frame carries NO token -- it proves nothing about identity
and can only verify the already-established binding (room-match, ratified in
OQ-R1). An owner_player_id check at the resume gate would be an authorization
policy ("owner-only resume"), contradicted by every ratified gate:
connection-registry.md 3.5/IA-C1/3.7 (resume = auth + room-binding; role only
shapes replay filtering), host-bridge.md 4(a)/4(d)/6.1 (resume is not among the
seven DM gates; fail-closed "treat as player" presupposes player connections),
dispatch-reaper.md FF-3 (non-DM player reconnect succeeds in v1), room-player.md
4.3 ("possession of the token is identity"). The room-match half IS the
entirety of leg-2. No code change; the dispatch.py debt comment is retired by
this ruling.

OQ-R2. D1 disposition: DEFER -- v1 ships without gate-outcome persistence; D1 stays a
       scoped option for a post-v1 unit. Rationale: it amends two frozen contracts for a
       bounded, non-terminal weakness (the decline narration IS persisted; only the
       structured outcome frame is not), and the Connection unit removes the permanent
       form of DM absence anyway. Revisit only if the frontend unit evidences real
       decline-blindness harm. R-I-9 is written conditionally so either ruling leaves a
       consistent invariant set.