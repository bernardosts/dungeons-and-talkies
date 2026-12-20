"""Host bridge (Units HB0 + HB1): inbound wire message -> dispatcher/room-machine control path (HB0), plus the
output emitter sink that pushes graph-produced narration/events to the transport (HB1).

This is the first unit of the host bridge. It wires the transport handler seam to the harness
dispatcher primitives and the room session machine so an inbound wire message reaches real logic
instead of a stub. It also owns the output emitter sink (Unit HB1) wired into the harness
dispatcher, so graph-produced narration/events reach the transport through this class; the emitter
is registered via dispatcher.register_emitter() - see docs/mvp/host-bridge-design.md.

What this unit covers (control path, harness-independent):

- ROOM_CREATE-> create an OPEN room and return room_id + invite_code to the creator.
- ROOM_JOIN  -> resolve the room (room_id-first, then invite_code), register the joiner's
                identity, bind the connection to the room, and return the History snapshot
                followed by the room_joined event and a room_status frame with the room's
                current phase (B6-U1: [History, Event(room_joined), RoomStatus], sender-only).
- RESUME     -> replay the room's durable log after the last-seen wire seq (exclusive),
                excluding log-only and connection-lifecycle kinds, to the sender only.
- SESSION_START -> per-room lock + engine session.create + start_session flip (OPEN -> ACTIVE)
                and a session_started event to the sender (U7 / D2 / D5); on success a
                room-wide RoomStatus("ACTIVE") is fanned out to every bound connection
                (B6-U1, LIVE-ONLY: never persisted, no seq).
- RUN_TURN   -> schedule HarnessDispatcher.run_turn as a task; a non-ACTIVE room is refused
                with an Error event (D7: session_start SOLELY owns the OPEN -> ACTIVE flip).
- APPROVAL   -> resolve a held gate via HarnessDispatcher.set_room_decision (SYNC primitive).
- CANCEL     -> schedule HarnessDispatcher.on_cancel as a task.
- ROOM_CLOSE -> close the room (DM-only): decline any parked gate waiter, cancel a live run
                through the dispatcher (awaited BEFORE close_room), then manager.close_room
                (force-close + room_closed store event) and fan a room-wide, LIVE-ONLY
                RoomStatus("CLOSED") out (B6-U2; the fan-out IS the ack, handler returns []).
- CHAT_APPEND-> append the chat line to the room buffer (ROOM_MANAGER.add_chat, not a turn).
- UNKNOWN    -> emit an error event to the room.

Handlers are ASYNCHRONOUS (the transport loop awaits ``handler(msg, registry, conn)``), so the
async primitives (run_turn, on_cancel) are still scheduled with asyncio.create_task and run in the
event loop; the handler returns immediately. The graph's produced output (narration, event,
pending_approval, room_status, history) is emitted by a later unit once the emitter seam exists.

Imports: stdlib + harness dispatcher + room machine + wire dispatch/messages/registry. ASCII only.
Modern type syntax. No emoji/arrows/box-drawing anywhere."""

from __future__ import annotations

import asyncio
import os
import secrets
import uuid
from collections.abc import Awaitable, Callable
from typing import Protocol

from backend.engine_client import EngineClient, EngineError
from backend.harness.cancel import RunState
from backend.harness.dispatcher import HarnessDispatcher
from backend.room_session import (
    DuplicatePlayerNameError,
    RoomClosedError,
    RoomFullError,
    RoomNotFoundError,
    RoomSessionManager,
)
from backend.session_state import RPG_SYSTEMS, Phase
from backend.wire.dispatch import DispatchAction
from backend.wire.messages import (
    AuthOk,
    DmToolCall,
    Error,
    Event,
    HarnessState,
    History,
    Narration,
    PendingApproval,
    Resume,
    RoomClose,
    RoomCreate,
    RoomJoin,
    RoomLeave,
    RoomStatus,
    SessionStart,
    Steer,
    WireMessage,
)
from backend.wire.session_registry import Connection, ConnectionRegistry
from backend.wire.ws_transport import WirePushSink

# A handler maps (message, registry, sender connection) -> awaitable server events to push. Matches the transport seam.
Handler = Callable[[WireMessage, ConnectionRegistry, Connection], Awaitable[list[WireMessage]]]


def _is_dm_steer_chat(kind: str, payload: object) -> bool:
    """DEF-1 (B3-U3): True iff this stored event is a DM steer line.

    Production steers are persisted by _on_steer via RoomSessionManager.add_chat,
    which stores kind "chat_appended" with payload
    {"turn_request": {"role": "dm_steer", "text": ...}}; kind "steer" (the
    record_steer shape) has no production caller. Resume must NOT replay DM
    steer text to players, so the replay filter drops chat_appended events
    whose payload dict carries role "dm_steer" -- checked at the top level and
    inside "turn_request" (the actual add_chat shape). Exact, not fail-open:
    non-dict payloads never match."""
    if kind != "chat_appended" or not isinstance(payload, dict):
        return False
    if payload.get("role") == "dm_steer":
        return True
    turn_request = payload.get("turn_request")
    return isinstance(turn_request, dict) and turn_request.get("role") == "dm_steer"


# GAP-2 SU-2 / RULE D1 (host-bridge.md 1.2): engine_config seeding for room.create.
# The bridge reads the env seed EXACTLY ONCE per create request (B-I-8: os.environ
# appears nowhere else in this module). Env names match harness llm_adapter's
# default_adapter: OPENROUTER_BASE_URL -> llm.base_url, LLM_MODEL -> llm.model_id,
# OPENROUTER_API_KEY -> llm.api_token.
# MERGE RULE: client-supplied fields win; a client field counts as supplied ONLY
# when it is a non-empty string (the manager requires non-empty strings, so an
# empty/non-string client value is not a usable field and falls through to the
# env seed).
# Failure posture (D1, failure flow 1):
# - client_config None + env seed incomplete (missing/empty): return None -- the
#   room is created anyway (engine_config=None is legal state; the harness-wiring
#   unit owns the None fallback).
# - client_config supplied + post-merge incomplete: raise ValueError naming the
#   missing llm keys -- the handler maps it to Error "invalid engine_config:
#   {detail}" BEFORE world.create / create_room (a shape error never orphans an
#   engine world).
# - client_config supplied: the full spec 5.2 shape is validated here (messages
#   mirror RoomSessionManager._engine_config_payload) so EVERY shape error fails
#   before world.create, not just the missing-key case.
def _seed_engine_config(client_config: object) -> dict | None:
    env_seed = {
        "base_url": os.environ.get("OPENROUTER_BASE_URL"),
        "model_id": os.environ.get("LLM_MODEL"),
        "api_token": os.environ.get("OPENROUTER_API_KEY"),
    }
    if client_config is None:
        # No client config: the env seed alone decides. Incomplete env -> None
        # (room created anyway, D1); complete env -> seeded config.
        if any(not value for value in env_seed.values()):
            return None
        return {
            "llm": {
                "base_url": env_seed["base_url"],
                "model_id": env_seed["model_id"],
                "api_token": env_seed["api_token"],
                "headers": {},
            },
            "system_prompt": None,
            "tool_schema": None,
        }
    config_is_dict = isinstance(client_config, dict)
    if not config_is_dict:
        raise ValueError("engine_config must be a dict")
    client_llm = client_config.get("llm")
    llm_is_dict = isinstance(client_llm, dict)
    if not llm_is_dict:
        raise ValueError("engine_config.llm is required and must be a dict")
    merged: dict[str, str] = {}
    missing: list[str] = []
    for key in ("base_url", "model_id", "api_token"):
        client_value = client_llm.get(key)
        if isinstance(client_value, str) and client_value:
            merged[key] = client_value
        elif env_seed[key]:
            merged[key] = env_seed[key]
        else:
            missing.append(f"llm.{key}")
    if missing:
        raise ValueError(", ".join(missing) + " missing")
    headers = client_llm.get("headers")
    if headers is None:
        headers = {}
    if not isinstance(headers, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in headers.items()
    ):
        raise ValueError("engine_config.llm.headers must be a dict[str, str]")
    system_prompt = client_config.get("system_prompt")
    if system_prompt is not None and not isinstance(system_prompt, str):
        raise ValueError("engine_config.system_prompt must be a string or null")
    tool_schema = client_config.get("tool_schema")
    if tool_schema is not None and (
        not isinstance(tool_schema, list)
        or not all(isinstance(item, str) for item in tool_schema)
    ):
        raise ValueError("engine_config.tool_schema must be a list[str] or null")
    return {
        "llm": {
            "base_url": merged["base_url"],
            "model_id": merged["model_id"],
            "api_token": merged["api_token"],
            "headers": dict(headers),
        },
        "system_prompt": system_prompt,
        "tool_schema": list(tool_schema) if tool_schema is not None else None,
    }


# HB3-8 (dm_tool_call, spec 3.5): the call waits for the per-room lock to free (a running
# graph turn holds the SAME RoomLock) but must never block the event loop, so the wait is a
# non-blocking poll (DM_TOOL_LOCK_POLL_SECONDS) bounded by this module-level deadline
# (monkeypatchable in tests). On timeout the engine is NOT called and one Error is returned.
# Unit 9a D1: the character verbs (character_select / character_create) share this wait
# pattern via _wait_room_lock, so binding serializes under the SAME per-room lock.
DM_TOOL_LOCK_TIMEOUT_SECONDS = 30.0
DM_TOOL_LOCK_POLL_SECONDS = 0.05

# B4-U2: tail bound for the join-time History snapshot -- History.narration carries
# at MOST the NARRATION_HISTORY_TAIL most recent stored "narration" lines (in seq
# order); older lines are dropped from the snapshot (they remain in the durable
# log). Module constant, monkeypatchable in tests.
NARRATION_HISTORY_TAIL = 100

# B3-U2 follow-up (D1): the ONLY event kinds emit("event", ...) may persist through
# RoomSessionManager.record_event. This must stay in sync with the wire-only no-op fold
# arms in RoomSessionManager._fold_event (room_session.py): a kind WITHOUT a fold arm
# persisted here would raise ValueError on EVERY future rebuild (_rebuild iterates all
# rooms), bricking host boot. Kinds outside this set are a PROGRAMMER error (a graph
# node shipping a new kind without adding a fold arm), so emit() fails loud with a
# ValueError BEFORE anything is persisted or pushed -- see the emit() docstring.
#
# B4-U1 (RISK 10): kind "narration" is ALSO persisted, but OUTSIDE this guard, via
# its own dedicated branch in emit() (the "event" branch never sees event_type
# "narration", so adding it here would be inert). It is deliberately NOT in this
# set -- but the guard's INTENT applies to it all the same: the "narration" fold
# arm in RoomSessionManager._fold_event MUST stay, or a durable log containing
# narration would brick every rebuild (_rebuild iterates all rooms).
#
# B7-U2 (ruling 2): "membership_changed" joins the set so the D1 guard stays in sync
# with its fold arm (RoomSessionManager._fold_event already folds it -- no duplication).
# CAVEAT: production membership fan-out does NOT go through emit() -- the membership
# mutations (mark_pending / set_character) append the store event themselves, and a
# second append via emit() would double the seq space. Through the generic emit seam
# this kind carries the FOLD shape {"identity", "character_id"}; the LIVE join fan-out
# in _on_room_join instead pushes the roster snapshot {"roster": {...}} on the wire
# while REUSING the mutation's store seq (no append of its own).
_EMIT_PERSISTABLE_KINDS = frozenset(
    {"turn_complete", "dm_tool_result", "room_joined", "room_left", "membership_changed"}
)


class _RegistrableSession(Protocol):
    """The transport seam: a session that accepts (action, handler) registration."""

    def register_handler(self, action: DispatchAction, fn: Handler) -> None: ...


class HostBridge:
    """Producer layer: registers a real handler per DispatchAction on each WebSocketSession.

    Holds the harness dispatcher, the room session manager, and the connection registry. Async
    dispatcher primitives are scheduled as tasks (handlers are async but return immediately);
    the sync set_room_decision primitive is called directly. It also implements the emitter sink (HB1) that
    graph nodes call; dispatcher.register_emitter() wires it in.
    """

    def __init__(
        self,
        dispatcher: HarnessDispatcher,
        room_manager: RoomSessionManager,
        registry: ConnectionRegistry,
        sink: WirePushSink,
        engine: EngineClient | None = None,
    ) -> None:
        self._dispatcher = dispatcher
        self._room_manager = room_manager
        self._registry = registry
        self._sink = sink
        # Engine handle (U6 / D1): when set, ROOM_CREATE deterministically calls the engine
        # world.create BEFORE any room is created. Default None keeps the legacy flow (no
        # world.create, no world binding) until host_server wiring lands in U8.
        self._engine = engine
        # Tasks scheduled for the async primitives, kept alive until done (transport is fire-and-forget).
        self._tasks: set[asyncio.Task] = set()
        # Exceptions from scheduled tasks, retrieved here so Python does not warn "Task exception was
        # never retrieved" and are preserved for observability rather than swallowed silently.
        self._errors: list[BaseException] = []

    # ------------------------------------------------------------------
    # registration
    # ------------------------------------------------------------------
    def register(self, session: _RegistrableSession) -> None:
        """Register a real handler for every control-path DispatchAction on ``session``.

        The transport's WebSocketSession.register_handler takes (action, fn); only the actions this
        unit implements are registered here. Untreated actions stay unregistered and the transport
        loop skips them (its prior stub behaviour).
        """
        self._register(session, DispatchAction.ROOM_CREATE, self._on_room_create)
        self._register(session, DispatchAction.ROOM_JOIN, self._on_room_join)
        self._register(session, DispatchAction.AUTH, self._on_auth)
        self._register(session, DispatchAction.RESUME, self._on_resume)
        self._register(session, DispatchAction.SESSION_START, self._on_session_start)
        self._register(session, DispatchAction.ROOM_LEAVE, self._on_room_leave)
        self._register(session, DispatchAction.STEER, self._on_steer)
        self._register(session, DispatchAction.RUN_TURN, self._on_run_turn)
        self._register(session, DispatchAction.APPROVAL, self._on_approval)
        self._register(session, DispatchAction.CANCEL, self._on_cancel)
        self._register(session, DispatchAction.ROOM_CLOSE, self._on_room_close)
        self._register(session, DispatchAction.CHAT_APPEND, self._on_chat)
        self._register(session, DispatchAction.CHARACTER_SELECT, self._on_character_select)
        self._register(session, DispatchAction.CHARACTER_CREATE, self._on_character_create)
        self._register(session, DispatchAction.DM_TOOL_CALL, self._on_dm_tool_call)
        self._register(session, DispatchAction.UNKNOWN, self._on_unknown)

    def _register(self, session: _RegistrableSession, action: DispatchAction, fn: Handler) -> None:
        session.register_handler(action, fn)

    # ------------------------------------------------------------------
    # emission helper
    #
    # B3-U2: the seq source of truth is the manager's per-room durable log.
    # The bridge owns no seq counter: every wire Event.seq is either the seq
    # of an event record_event just appended (turn_complete, room_joined,
    # room_left, dm_tool_result) or a last_seq_for lookup of an event the
    # manager appended itself (room_created, session_started).
    # ------------------------------------------------------------------
    def _emit_to_room(self, room_id: str | None, event: WireMessage) -> None:
        """Fan ``event`` out to every connection currently bound to ``room_id`` via the sink."""
        if room_id is None:
            return
        for conn in self._registry.lookup_by_room(room_id):
            self._sink.push(conn.conn_id, event)

    # --------------------------------------------------------------------------- #
    # unit 9a: character-flow helpers (identity resolution, chat gate, available list)
    # --------------------------------------------------------------------------- #
    def _resolve_identity(self, room: object, conn: Connection) -> str | None:
        """Resolve the conn's room identity (the roster display_name), or None.

        None when the conn is unauthenticated (player_id None) or its player_id
        does not resolve in ``room`` -- fail-closed: callers treat None as
        "no identity", never as a guess.
        """
        if conn.player_id is None:
            return None
        player = room.find_player(conn.player_id)  # type: ignore[attr-defined]
        return player.display_name if player is not None else None

    def _require_bound_character(self, room_id: str, conn: Connection) -> Error | None:
        """Unit 9a character gate: the shared guard for player action verbs.

        Returns None when the conn's identity HAS a bound character; otherwise
        ONE Error frame ("character required: create or select one"). Room
        state lives in the room machine, so the guard is handler-side (the
        _on_steer comment: dispatch is role-free and has no room access).
        An unresolvable identity counts as unbound (fail-closed).
        """
        room = self._room_manager.get_room(room_id)
        identity = self._resolve_identity(room, conn)
        if identity is None or self._room_manager.get_character(room_id, identity) is None:
            return Error(message="character required: create or select one")
        return None

    async def _characters_available_payload(self, room_id: str) -> list[dict]:
        """Build the UNASSIGNED-only characters_available payload list.

        Semantics (unit 9a ruling): the list carries DM-created characters that
        NO identity in the room has bound yet -- the bound set covers every
        room membership value (players AND the DM's own bound character). The
        engine stays a plain service: the filter lives HERE (bridge), not in
        the engine. Best-effort: no engine, no session binding, engine error,
        error envelope, or unexpected shape ALL yield [] (the picker list must
        never break join/resume/create paths).
        """
        room = self._room_manager.get_room(room_id)
        if self._engine is None or room.session_id is None:
            return []
        try:
            result = await self._engine.call_tool(
                "character.list", {"session_id": room.session_id}
            )
        except EngineError:
            return []
        if not isinstance(result, dict) or "error" in result:
            return []
        entries = result.get("characters")
        if not isinstance(entries, list):
            return []
        bound = {
            character_id
            for character_id in room.members().values()  # type: ignore[attr-defined]
            if character_id is not None
        }
        available: list[dict] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            character_id = entry.get("id")
            if character_id is None or character_id in bound:
                continue
            # Display data for the picker: name + class/level (the character_list
            # public projection); id is the select verb's argument.
            available.append(
                {
                    "id": character_id,
                    "name": entry.get("name"),
                    "class": entry.get("class"),
                    "level": entry.get("level"),
                }
            )
        return available

    def _characters_available_seq(self, room_id: str) -> int:
        """The seq a characters_available frame carries: the room's LATEST store
        seq (reused, anchor-neutral -- the client's last-seen anchor never moves
        backwards), or 0 on a storeless manager. characters_available is
        LIVE-ONLY: it is never persisted and never replayed (the resume path
        re-pushes it for unbound identities instead).
        """
        events = self._room_manager.replay_events(room_id)
        return events[-1].seq if events else 0

    async def _wait_room_lock(self, room_id: str, holder: str) -> bool:
        """Acquire the per-room RoomLock using dm_tool_call's wait pattern (spec 3.5).

        A running graph turn / session_start / dm_tool_call holds the SAME lock; the
        wait is a non-blocking poll (DM_TOOL_LOCK_POLL_SECONDS) bounded by
        DM_TOOL_LOCK_TIMEOUT_SECONDS so the event loop never blocks. True when the
        lock is held; False on timeout OR on the poll/acquire race (the caller
        returns its "room busy" Error on False). Release in a finally on every exit.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + DM_TOOL_LOCK_TIMEOUT_SECONDS
        while self._room_manager.is_locked(room_id):
            if loop.time() >= deadline:
                return False
            await asyncio.sleep(DM_TOOL_LOCK_POLL_SECONDS)
        if not self._room_manager._lock.try_acquire(room_id, holder):
            # Race: the lock was re-taken between the poll and the acquire.
            return False
        return True

    async def _fan_out_characters_available(
        self, room_id: str, characters: list[dict] | None = None
    ) -> None:
        """Fan the characters_available event out to every bound conn in the room
        (the joiner included: its conn is bound by fan-out time).

        ``characters``: an ALREADY-COMPUTED list -- the select path validates and
        fans from ONE engine list call (unit 9a D3). None re-computes the payload.
        """
        if characters is None:
            characters = await self._characters_available_payload(room_id)
        self._emit_to_room(
            room_id,
            Event(
                seq=self._characters_available_seq(room_id),
                kind="characters_available",
                payload={"characters": characters},
            ),
        )

    # --------------------------------------------------------------------------- #
    # output emitter sink (HB1)
    # --------------------------------------------------------------------------- #
    def emit(self, room_id: str | None, event_type: str, payload: object) -> None:
        """HostBridge emitter sink wired into the dispatcher via register_emitter().

        Graph nodes call this to push produced output to the transport. All wire-schema knowledge lives in
        the host bridge; harness code only passes (event_type, payload). Generic "event" types persist
        through the manager BEFORE emitting and carry the manager-assigned per-room seq (B3-U2); an
        unknown room_id PROPAGATES RoomNotFoundError from record_event (fail loud -- the dispatcher
        only emits for live runs).
        B4-U1 (P5): "narration" persists BEFORE fan-out too, as store kind "narration" with payload
        {"text", "speaker"} -- but the live wire message stays the seq-less Narration (Narration has
        no seq field); only the stored entry carries a seq. Persist failures propagate exactly like
        the "event" branch (unknown room -> RoomNotFoundError, CLOSED room -> RoomClosedError).
        Defensive allowlist (D1 follow-up): the generic "event" branch ONLY persists kinds in
        _EMIT_PERSISTABLE_KINDS (the wire-only fold arms of RoomSessionManager._fold_event).
        A kind outside the allowlist -- including the empty string produced by a kindless
        payload -- is a PROGRAMMER error (a new kind shipped without a fold arm), so emit
        RAISES ValueError naming the kind BEFORE persisting or pushing anything: a persisted
        kindless/unfoldable line would raise on every future rebuild and brick host boot.
        Gate lifecycle: "pending_approval" OPENS the room gate (idempotent, one call per held
        approval); "gate_resolved" CLOSES it (host-internal) and -- H2b -- ALSO pushes the
        room-wide HarnessState(state="gate_resolved") lifecycle frame (live-only, like the
        "harness_state" branch below; turn_seq rides in the dispatcher's payload).
        "harness_state" is a run-lifecycle frame (H2a): like "room_status" it is LIVE-ONLY --
        mapped by _build_event to a room-wide HarnessState and pushed via _emit_to_room, with NO
        record_event persist and no seq; a closed/unknown room cannot raise from this branch.
        "turn_error" is the W-ERRFRAME companion of harness_state(failed): like "harness_state"
        it is LIVE-ONLY -- mapped by _build_event to a room-wide Error frame (frozen wire type,
        {message} only) and pushed via _emit_to_room, with NO record_event persist and no seq.
        """
        if room_id is None:
            return
        # Control-plane gate signals: handled before _build_event, which rejects unknown types.
        # "pending_approval" is the wire prompt itself and opens the room gate (idempotent --
        # one call per held approval). "gate_resolved": the gate CLOSE stays host-internal, but
        # H2b ALSO pushes the room-wide lifecycle frame via the existing "harness_state"
        # _build_event arm (live-only: no record_event, no seq; unknown/closed room cannot raise).
        if event_type == "gate_resolved":
            self._registry.close_gate(room_id)
            data = payload if isinstance(payload, dict) else {}
            self._emit_to_room(
                room_id,
                self._build_event(
                    "harness_state", {"state": "gate_resolved", "turn_seq": data.get("turn_seq", 0)}
                ),
            )
            return
        if event_type == "pending_approval":
            self._registry.open_gate(room_id)
        if event_type == "event":
            # B3-U2: generic wire Events persist BEFORE emitting, via the manager (the
            # sole store writer), and the wire Event carries exactly the seq the manager
            # assigned. Unknown room: record_event raises RoomNotFoundError and it
            # PROPAGATES -- a deliberate fail-loud change from the old silent no-op; the
            # dispatcher only emits for live runs. CLOSED room: RoomClosedError the same.
            data = payload if isinstance(payload, dict) else {}
            kind = str(data.get("kind", ""))
            # D1 guard: refuse to persist a kind without a fold arm (fail loud, before any
            # store write or wire push). See _EMIT_PERSISTABLE_KINDS and the docstring.
            if kind not in _EMIT_PERSISTABLE_KINDS:
                raise ValueError(
                    f"emit: event kind {kind!r} has no fold arm; refusing to persist "
                    "(add a fold arm in RoomSessionManager._fold_event and extend "
                    "_EMIT_PERSISTABLE_KINDS first)"
                )
            wire_payload = data.get("payload")
            if not isinstance(wire_payload, dict):
                wire_payload = {}
            seq = self._room_manager.record_event(room_id, kind, wire_payload)
            self._emit_to_room(room_id, self._build_event(event_type, payload, seq=seq))
            return
        if event_type == "narration":
            # B4-U1 (P5): narration PERSISTS BEFORE fan-out, as store kind "narration"
            # with payload {"text", "speaker"} -- the manager stays the sole store
            # writer. This branch sits OUTSIDE the _EMIT_PERSISTABLE_KINDS guard (that
            # set guards the "event" branch only; see the guard comment for the
            # fold-arm obligation on "narration"). The live wire message stays the
            # seq-less Narration (unchanged wire contract); only the STORED entry
            # carries the manager-assigned seq.
            # Failures propagate like the event branch: unknown room ->
            # RoomNotFoundError, CLOSED room -> RoomClosedError -- both raised BEFORE
            # anything is pushed (fail loud, nothing half-delivered).
            # CANCELLED-turn narration persists INTENTIONALLY (coordinator ruling: the
            # words were said) -- no special-casing here.
            # Storeless-manager caveat: record_event still works storeless (the
            # in-memory seq counter advances), but the in-memory kind log carries no
            # payloads, so narration history is unavailable storeless. NOT
            # special-cased; the host_server wiring always configures a store.
            data = payload if isinstance(payload, dict) else {}
            # "speaker" is absent from today's only producer (turn_graph.llm_node
            # emits {"text": narration}); persist whatever the payload carries
            # (usually None) -- do NOT invent a source.
            self._room_manager.record_event(
                room_id,
                "narration",
                {"text": str(data.get("text", "")), "speaker": data.get("speaker")},
            )
            self._emit_to_room(room_id, self._build_event(event_type, payload))
            return
        self._emit_to_room(room_id, self._build_event(event_type, payload))

    # ------------------------------------------------------------------
    # H3 (OQ1 robust option): join/resume RUN-STATE SNAPSHOT
    # ------------------------------------------------------------------
    def _run_snapshot(self, room_id: str) -> list[WireMessage]:
        """Re-emit the live run signals a mid-run client would otherwise miss.

        harness-state-rulings.md OQ1: the snapshot RE-EMITS the live signals rather
        than inventing new states --
        * run RUNNING        -> one HarnessState(state="started", turn_seq).
        * run PAUSED_AT_GATE -> that same started frame PLUS one frame per held
          approval, in the EXISTING pending_approval wire shape (the dispatcher
          remembers the payloads while parked; held_approvals_for), so a
          reconnecting client receives exactly the frames it would have received
          live.
        * run IDLE (or no run) -> NOTHING (the common case: an empty list).
        Both frame classes are LIVE-ONLY like every harness_state/pending_approval
        frame: built here directly (NOT via emit()), so no record_event, no seq, no
        registry gate side effects. Sender-scoping comes from the CALL SITES: the
        frames ride the handler RETURN list, which both transports push to the
        SENDER's connection only (join/resume are sender-only per the B4/B6
        precedent) -- never _emit_to_room.
        GUARD: the whole lookup is wrapped -- a room the dispatcher has never seen
        (run_state_for defaults to IDLE) is a no-op, and a dispatcher stub that
        lacks the H3 accessors must NOT break join/resume for anyone.
        """
        try:
            run_state = self._dispatcher.run_state_for(room_id)
            if run_state is RunState.IDLE:
                return []
            frames: list[WireMessage] = [
                HarnessState(state="started", turn_seq=self._dispatcher.turn_seq_for(room_id))
            ]
            if run_state is RunState.PAUSED_AT_GATE:
                for held in self._dispatcher.held_approvals_for(room_id):
                    frames.append(self._build_event("pending_approval", held))
            return frames
        except Exception:  # noqa: BLE001  # a snapshot must NEVER break join/resume
            return []

    def _build_event(self, event_type: str, payload: object, *, seq: int | None = None) -> WireMessage:
        """Map (event_type, payload) to a typed server event. The generic Event type carries the
        caller-provided seq (the manager-assigned per-room store seq, B3-U2) and REQUIRES it:
        omitting seq for event_type "event" raises ValueError (N1 follow-up -- a silent default
        would ship a bogus wire seq 0).

        The other typed events (Narration/PendingApproval/RoomStatus) carry no seq field -- this matches the
        existing Error pattern and the wire schema; see backend/wire/messages.py.
        """
        data = payload if isinstance(payload, dict) else {}
        if event_type == "narration":
            return Narration(text=str(data.get("text", "")), speaker=data.get("speaker"))
        if event_type == "pending_approval":
            return PendingApproval(
                approval_id=str(data.get("approval_id", "")),
                tool=str(data.get("tool", "")),
                summary=str(data.get("summary", "")),
            )
        if event_type == "room_status":
            return RoomStatus(status=str(data.get("status", "")))
        if event_type == "harness_state":
            # H2a: run-lifecycle frame, room_status precedent EXACTLY -- live-only typed
            # frame fanned out room-wide via the sink; never persisted (not in
            # _EMIT_PERSISTABLE_KINDS, no record_event call) and carries no wire seq.
            return HarnessState(
                state=str(data.get("state", "")),
                turn_seq=int(data.get("turn_seq", 0)),
            )
        if event_type == "turn_error":
            # W-ERRFRAME: the dispatcher's companion Error frame for ONE failed run
            # (emitted together with harness_state(failed), right after it). Same live-only
            # treatment as harness_state: room-wide via the sink, no record_event, no seq;
            # the frozen Error wire type carries only {message}.
            return Error(message=str(data.get("message", "")))
        if event_type == "event":
            if seq is None:
                raise ValueError(
                    "_build_event: event_type 'event' requires an explicit seq "
                    "(the manager-assigned per-room store seq)"
                )
            # The wire contract mandates a non-null 'payload' on Event (from_json validates it), so an
            # event emitted without a nested payload must still carry one. Default to an empty object;
            # this keeps turn_complete (and any future generic event) able to round-trip through from_json.
            payload = data.get("payload")
            if payload is None:
                payload = {}
            return Event(seq=seq, kind=str(data.get("kind", "")), payload=payload)
        raise ValueError(f"unknown event_type: {event_type!r}")

    # ------------------------------------------------------------------
    # control-path handlers
    # ------------------------------------------------------------------
    async def _on_room_create(self, msg: RoomCreate, registry: ConnectionRegistry, conn: Connection) -> list[WireMessage]:
        # room.create is the bootstrap message: no room exists yet (room_id is null on the wire).
        # The bridge generates both ids (harness.md section 3: the creator "gets an invite code";
        # the generator itself is unspecified -- uuid4 for the id, secrets for the secret).
        # Minimal behavior (request-lifecycle.md section 1: lifecycle messages do NOT enter the
        # harness): create the room in OPEN and return room_id + invite_code to the creator.
        # The response rides the handler return path, which both transports push to the SENDER's
        # conn only (host_server.py _HttpInboundSession.process / ws_transport.py run()).
        # DM binding happens below (HB3-9): the creator becomes the DM of the room it creates.
        # U6 / D1: with an engine configured, world.create runs DETERMINISTICALLY here, BEFORE
        # any room is created (failure mode 5's orphaned-world window starts only after success).
        # On any engine failure NOTHING is persisted (no room, no events; failure mode 1) and a
        # single Error event is returned. ASSUMPTION: the wire carries no description field, so
        # description passes msg.name (do not change the wire in this unit).
        # Only EngineError and the error-envelope / world_id shape checks are handled; any other
        # exception propagates (fail loud).
        # GATE CHECK FIRST (spec 6.1 step 5 / 6.2, handler-side): the dispatch auth-gate does
        # NOT cover create (it must run pre-auth), so an ALREADY-authenticated conn is refused
        # HERE, before anything else. Exact string per 6.2.
        if conn.player_id is not None:
            return [Error(message="connection already authenticated")]
        if msg.rpg_system is not None and msg.rpg_system not in RPG_SYSTEMS:
            return [Error(message=f"invalid rpg_system: {msg.rpg_system!r} not in {sorted(RPG_SYSTEMS)}")]
        # RULE D1 (spec 1.2): seed + validate engine_config at the wire boundary, BEFORE the
        # world.create block below (failure flow 1: a config shape error never orphans an
        # engine world). T-4: engine_config is a live 8.1 RoomCreate field (optional);
        # None when the client omits it, and _seed_engine_config handles None (env seed).
        client_config = msg.engine_config
        try:
            engine_config = _seed_engine_config(client_config)
        except ValueError as exc:
            # Sender-only formal error (spec 6.2 D1 row); NOTHING created (B-I-9).
            return [Error(message=f"invalid engine_config: {exc}")]
        world_id: str | None = None
        if self._engine is not None:
            try:
                result = await self._engine.call_tool(
                    "world.create", {"name": msg.name, "description": msg.name}
                )
            except EngineError as exc:
                return [Error(message=f"world.create failed: {exc}")]
            if isinstance(result, dict) and "error" in result:
                return [Error(message=f"world.create failed: {result['error']}")]
            candidate = result.get("world_id") if isinstance(result, dict) else None
            if not isinstance(candidate, str) or not candidate:
                return [Error(message="world.create returned no usable world_id")]
            world_id = candidate
        room_id = f"room-{uuid.uuid4().hex[:12]}"
        invite_code = secrets.token_hex(8)
        # Birth identity (spec 2.1/2.2, room-player.md): the bridge mints the owner's
        # player id and a fresh 32-hex token; the manager hashes the token and stores
        # ONLY the digest. The plaintext token rides the D3 response below (sender-only,
        # issued exactly once -- B-I-2); no token_hash ever reaches the wire (B-I-1).
        owner_player_id = "player-" + uuid.uuid4().hex[:12]
        owner_token = secrets.token_hex(16)
        # T-4 effective values (R-6): the 8.1 RoomCreate fields title/world_background/
        # rpg_system are OPTIONAL, so fall back when absent -- title to msg.name,
        # world_background to "", rpg_system to "dnd". Computed ONCE here and used by
        # BOTH create_room and the room_created payload below, so the two can never
        # disagree. owner_display_name stays msg.name (8.1: name is the display name).
        title = msg.title if msg.title is not None else msg.name
        world_background = (
            msg.world_background if msg.world_background is not None else ""
        )
        rpg_system = msg.rpg_system if msg.rpg_system is not None else "dnd"
        self._room_manager.create_room(
            room_id,
            invite_code,
            title=title,
            world_background=world_background,
            rpg_system=rpg_system,
            owner_player_id=owner_player_id,
            owner_display_name=msg.name,
            owner_token=owner_token,
            engine_config=engine_config,
        )
        if world_id is not None:
            # The manager is the ONLY writer to the event store: bind_world appends the
            # world_bound event (create_room appended room_created). The bridge never writes
            # to the store directly.
            self._room_manager.bind_world(room_id, world_id)
        # Creator = DM (CONTINUATION_PROMPT.md architecture: "Creator = DM"; harness.md
        # section 3): authenticate the creator's conn against the minted owner identity
        # so room fan-out (_emit_to_room) reaches the DM. True by construction (the conn
        # is unauthenticated and the room/player are fresh); False is a PROGRAMMER error
        # -> fail loud, never silently swallow.
        if not registry.authenticate(conn.conn_id, room_id, owner_player_id):
            raise RuntimeError(
                f"create: authenticate failed for conn {conn.conn_id} in room {room_id}"
            )
        # RULE D3 (spec 1.3 / 8.3): the response payload is composed from BRIDGE LOCALS --
        # NEVER the store payload (the store carries owner.token_hash and the env-seeded
        # engine_config.llm.api_token secret; neither may reach the wire -- B-I-1: no
        # token_hash, no engine_config echo). Effective values per T-4 (R-6 fallbacks):
        # the SAME title/world_background/rpg_system locals passed to create_room above.
        # Top-level player_id == owner.player_id == dm_player_id BY CONSTRUCTION (the same
        # owner_player_id local).
        # The wire Event REUSES the manager-assigned seq via last_seq_for (a second append
        # would duplicate room_created and corrupt rebuild -- B3-U2).
        seq = self._room_manager.last_seq_for(room_id, "room_created")
        return [
            Event(
                seq=seq,
                kind="room_created",
                payload={
                    "room_id": room_id,
                    "invite_code": invite_code,
                    "title": title,
                    "world_background": world_background,
                    "rpg_system": rpg_system,
                    "player_id": owner_player_id,
                    "owner": {
                        "player_id": owner_player_id,
                        "display_name": msg.name,
                    },
                    "dm_player_id": owner_player_id,
                    "owner_token": owner_token,
                },
            )
        ]

    async def _on_room_join(
        self, msg: RoomJoin, registry: ConnectionRegistry, conn: Connection
    ) -> list[WireMessage]:
        # GATE CHECK FIRST (spec 6.1 step 5 / 6.2, handler-side): the dispatch
        # auth-gate does NOT cover join (it must run pre-auth), so an
        # ALREADY-authenticated conn is refused HERE, before the room lookups.
        # Exact string per 6.2 -- the SAME gate as room.create above.
        if conn.player_id is not None:
            return [Error(message="connection already authenticated")]
        room = None
        if msg.room_id is not None and self._room_manager.has_room(msg.room_id):
            room = self._room_manager.get_room(msg.room_id)
        else:
            room = self._room_manager.find_by_invite_code(msg.invite_code)
        if room is None:
            return [Error(message=f"unknown invite code or room: {msg.room_id or msg.invite_code}")]
        if room.is_closed():
            return [Error(message=f"room is closed: {room.room_id}")]
        # Identity core (spec 2.1, room-player.md): the bridge mints the joiner's player
        # id and a fresh 32-hex token; name uniqueness, the cap, and the token shape are
        # ALL delegated to the manager's add_player (it hashes the token, stores only the
        # digest, appends player_joined, and sets the membership entry).
        player_id = "player-" + uuid.uuid4().hex[:12]
        player_token = secrets.token_hex(16)
        try:
            player = self._room_manager.add_player(
                room.room_id,
                player_id=player_id,
                display_name=msg.name,
                player_token=player_token,
            )
        except RoomFullError:
            return [Error(message=f"room is full: {room.room_id}")]
        except DuplicatePlayerNameError:
            return [Error(message=f"name already taken: {msg.name}")]
        # RoomClosedError cannot reach here (the closed-room refusal above fires
        # first), but the mapping exists in the Room vocabulary; the handler
        # keeps the closed-room-style Error if the manager ever raises it
        # (spec 2.1 note).
        # T-3: the landed manager's add_player appends player_joined ONLY; the
        # membership_changed append lives in mark_pending. Keep the idempotent
        # mark_pending re-set (spec 7 permits "mark-pending-equivalents") so the
        # fan-out membership_seq lookup below is unchanged and the join log keeps the
        # expected player_joined + membership_changed + room_joined.
        self._room_manager.mark_pending(room.room_id, player.display_name)
        # Authenticate the joiner against the minted identity (connection-registry.md
        # 3.3). True by construction (the conn is unauthenticated and the player is
        # fresh); False is a PROGRAMMER error -> fail loud, never silently swallow.
        if not registry.authenticate(conn.conn_id, room.room_id, player.player_id):
            raise RuntimeError(
                f"join: authenticate failed for conn {conn.conn_id} "
                f"in room {room.room_id}"
            )
        # B7-U2 (membership roster wire feed, ruling 4): the membership map just
        # changed, so EVERY bound member -- INCLUDING the joiner -- must learn the
        # new roster. UNCONDITIONAL: every accepted join is a new member (names are
        # unique, room-player.md 2.4). mark_pending already appended the store event
        # above (persist-before-fan-out, B3-U2 contract); the wire Event REUSES that
        # exact store seq via last_seq_for (never a second append) and carries the
        # roster SNAPSHOT -- same semantics as History.roster below (identity ->
        # character_id-or-None; dict() re-copies so the frame cannot alias live
        # state). Ruled choice: the joiner's own echo is harmless (it already sees
        # itself in History.roster) and keeps the seam uniform. Ordering note: the
        # sink push happens while the handler runs, i.e. BEFORE the transport pushes
        # the handler's return frames, so the joiner's socket observes this Event
        # before History -- harmless: both carry the same roster data.
        membership_seq = self._room_manager.last_seq_for(
            room.room_id, "membership_changed"
        )
        self._emit_to_room(
            room.room_id,
            Event(
                seq=membership_seq,
                kind="membership_changed",
                payload={"roster": dict(room.members())},
            ),
        )
        # Unit 9a: every join re-pushes the UNASSIGNED-only characters_available
        # list (room-wide; the joiner included -- its conn is bound by now), so
        # a fresh joiner sees the picker without a separate request verb. The
        # fan-out sits BEFORE the room_joined persist (the frame reuses the
        # room's latest store seq -- the membership mutation's -- anchor-neutral
        # per the characters_available seq rule). Best-effort: an engine hiccup
        # yields an empty list and NEVER breaks the join.
        await self._fan_out_characters_available(room.room_id)
        # Persist BEFORE emitting (B3-U2): the manager appends room_joined (a wire-only,
        # no-op-fold kind) and the wire Event carries the assigned store seq.
        seq = self._room_manager.record_event(
            room.room_id, "room_joined", {"room_id": room.room_id}
        )
        # B4-U2 (Q3): the History snapshot rides the join response BEFORE the
        # room_joined Event -- the client renders the room from History, then
        # anchors its resume seq on room_joined (History itself carries no seq).
        # Fill rules:
        # - narration = the "text" of stored "narration" events in seq order,
        #   tail-bounded to NARRATION_HISTORY_TAIL (the replay filter drops every
        #   other kind, including the room_joined just appended and chat lines --
        #   History has no chat field).
        # - roster = the membership map (identity -> character_id-or-None;
        #   members() already returns a copy, dict() re-copies defensively so the
        #   wire frame can never alias live state).
        # - encounter = {} placeholder (real encounter data is B7).
        # All three fields are NON-NULL BY CONSTRUCTION (RISK 2: to_json strips
        # None fields but from_json rejects them -- [] and {} survive the
        # round-trip, None would not).
        # Storeless manager (RISK 7): replay_events returns [] (the in-memory kind
        # log carries no payloads), so narration is silently empty; the
        # host_server wiring always configures a store.
        narration = [
            ev.payload.get("text", "")
            for ev in self._room_manager.replay_events(room.room_id)
            if ev.kind == "narration" and isinstance(ev.payload, dict)
        ]
        history = History(
            narration=narration[-NARRATION_HISTORY_TAIL:],
            roster=dict(room.members()),
            encounter={},
        )
        frames: list[WireMessage] = [
            history,
            # RULE D4 (spec 2.1): the room_joined Event carries the issuance
            # fields -- the JUST-MINTED joiner identity. player_token is
            # PLAINTEXT, sender-only, and appears in EXACTLY ONE frame ever
            # (this Event, on the handler return path; B-I-2). The room-wide
            # membership_changed fan-out above carries NO token, and the STORE
            # record_event payload stays {"room_id"} (wire-only kind; the store
            # never carries the plaintext -- only the sha256 digest).
            Event(
                seq=seq,
                kind="room_joined",
                payload={
                    "room_id": room.room_id,
                    "player_id": player.player_id,
                    "player_token": player_token,
                },
            ),
            # B6-U1 (emission point B): History carries no phase field, so tell the joiner
            # the room's current status. Sender-only via the handler return is CORRECT here
            # (other members see nothing new). Uppercase OPEN/ACTIVE vocabulary per the wire
            # spec (Phase enum values); CLOSED rooms are refused above, so only OPEN/ACTIVE
            # can reach this point. LIVE-ONLY: returned as a typed frame, never persisted.
            RoomStatus(status=room.phase.value),
        ]
        # H3 (OQ1): append the run-state snapshot AFTER the History/room_joined/RoomStatus
        # frames (the ordering contract: History first, then the live signals), still on the
        # handler RETURN path -- sender-only, never fanned out to the room. IDLE rooms (the
        # common case) contribute nothing and the frame set is byte-for-byte unchanged.
        frames.extend(self._run_snapshot(room.room_id))
        return frames

    async def _on_auth(self, msg: WireMessage, registry: ConnectionRegistry, conn: Connection) -> list[WireMessage]:
        """auth handler (spec 3): token -> identity, bind, auth_ok ack (RULE D2).

        The handler reads msg.room_id and msg.token only (the canonical
        Auth wire shape is {"type": "auth", "room_id": str, "token": str}).
        Step 1 (conn resolution) is GUARANTEED by the transport layer -- an
        inbound POST with an unknown X-Conn-Id is HTTP 400 and creates NO
        record (connection-registry.md 3.6) -- so the handler receives a
        resolved conn by construction and does NOT re-check existence.

        PRECONDITION: the conn is unauthenticated (auth is one of the three
        handlers reachable pre-auth, connection-registry.md 3.5 leg 2).
        CLOSED rooms: auth SUCCEEDS (phase-independent identity,
        room-player.md I-6) -- required for closed-room resume.
        """
        # Step 2: resolve room. Unknown room -> sender-only Error (exact
        # string per 6.2 / connection-registry.md 7.7); conn stays
        # unauthenticated, no state changes.
        try:
            room = self._room_manager.get_room(msg.room_id)
        except RoomNotFoundError:
            return [Error(message=f"unknown room: {msg.room_id}")]
        # Step 3: identity (room-player.md 2.5): find_player_by_token is
        # phase-independent, constant-time, full-scan; None for wrong/
        # malformed/empty token -- all three deliberately indistinguishable
        # (room-player.md 7.3). A token VALID in ANOTHER room folds into the
        # same generic Error (the scan covers the target room only -- spec 3
        # failure flow 5).
        player = room.find_player_by_token(msg.token)
        if player is None:
            return [Error(message="authentication failed")]
        # Step 4: authenticate (atomic; connection-registry.md 3.4): sets
        # room_id AND player_id together. False iff the conn is ALREADY
        # authenticated (an unknown conn is impossible -- step 1): formal
        # error, no state change (C-I-6 / 7.6; failure flow 6).
        if not registry.authenticate(conn.conn_id, room.room_id, player.player_id):
            return [Error(message="connection already authenticated")]
        # Step 5: success ack (RULE D2): the frame carries the caller's
        # identity -- room_id, player_id, is_dm (public room topology, no
        # secret). Frame class is the canonical AuthOk (RULE D2 wire class).
        return [
            AuthOk(
                room_id=room.room_id,
                player_id=player.player_id,
                is_dm=player.is_dm,
            )
        ]

    async def _on_room_leave(
        self, msg: RoomLeave, registry: ConnectionRegistry, conn: Connection
    ) -> list[WireMessage]:
        # room.leave is a room-machine message: it does NOT enter the harness
        # (request-lifecycle.md section 1). Minimal v1 = unbind THIS connection from the
        # room. Deliberately does NOT touch phase and does NOT remove membership:
        # B7-U2 audit (ruling 4 named this path as a fan-out site): the backend has NO
        # member-removal API at all (session_state exposes only set_membership/get/
        # is_pending; removal would need session_state.py, outside this unit's scope),
        # so leave mutates no membership and emits NO membership_changed -- the roster
        # every bound member sees is unchanged. Membership survival is a prior pinned
        # decision (test_room_leave_preserves_membership, "decision 2 guard"). If a
        # future unit adds real member removal, that unit owns the fan-out.
        # membership is an identity->character_id roster binding (roster is
        # engine-derived, request-lifecycle.md section 3.1 step 3), and the specs never
        # say leave drops it. Flagged as an assumption.
        # CLOSED rooms (D2 follow-up, harness.md section 12 read-only ruling): a client
        # in a CLOSED room may still LEAVE -- the connection is unbound and the normal
        # room_left ack is returned, but NO room_left store event is appended (a closed
        # room admits no new events; room_closed is already the room's last log entry).
        # The ack's seq reuses the room_closed store event's seq (the room's final
        # durable event; nothing can be appended after close, so no fresh seq exists).
        room_id = msg.room_id
        if not self._room_manager.has_room(room_id):
            return [Error(message=f"unknown room_id: {room_id}")]
        room = self._room_manager.get_room(room_id)
        registry.deauthenticate(conn.conn_id)
        if room.is_closed():
            seq = self._room_manager.last_seq_for(room_id, "room_closed")
            return [
                Event(
                    seq=seq,
                    kind="room_left",
                    payload={"room_id": room_id},
                )
            ]
        # Persist BEFORE emitting (B3-U2): wire Event.seq == store seq.
        seq = self._room_manager.record_event(room_id, "room_left", {"room_id": room_id})
        return [
            Event(
                seq=seq,
                kind="room_left",
                payload={"room_id": room_id},
            )
        ]

    async def _on_session_start(self, msg: SessionStart, registry: ConnectionRegistry, conn: Connection) -> list[WireMessage]:
        # SESSION_START (D2): start the session for a room. Order of guards is deliberate:
        # 1. unknown room / CLOSED room -> one Error event each (D2 response contract);
        # 2. D5 idempotency FIRST (before ANY engine call): an already-ACTIVE room with an
        #    existing binding returns the existing binding as session_started -- no engine
        #    call, no new store event, no PhaseError (reconnect / double-click must not
        #    duplicate engine sessions);
        # 3. per-room lock: a running turn holds the same RoomLock; while busy we refuse
        #    with "room busy" and never touch the engine;
        # 4. engine session.create with the U6 world.create error taxonomy (EngineError /
        #    error envelope / unusable session_id -> one Error event, nothing flips, nothing
        #    appends). Any other exception propagates (fail loud).
        # 5. success: the MANAGER (the only store writer) flips OPEN -> ACTIVE via
        #    start_session and appends the session_started store event, then the handler
        #    returns the session_started wire event to the sender.
        room_id = msg.room_id
        try:
            room = self._room_manager.get_room(room_id)
        except RoomNotFoundError:
            return [Error(message=f"unknown room: {room_id}")]
        if room.is_closed():
            return [Error(message=f"room is closed: {room_id}")]
        # D5 idempotency: ACTIVE + existing binding -> return the existing binding as-is.
        if room.phase == Phase.ACTIVE:
            # Defensive (spec 1.f): ACTIVE without a session_id is a poisoned state;
            # start_session cannot run (phase is not OPEN) and no engine call may happen.
            if room.session_id is None:
                return [Error(message=f"room {room_id} is ACTIVE without a session binding")]
            # D5 idempotent echo: reuse the ORIGINAL session_started seq the manager
            # appended when the session started -- never append a second one (B3-U2).
            seq = self._room_manager.last_seq_for(room_id, "session_started")
            return [
                Event(
                    seq=seq,
                    kind="session_started",
                    payload={
                        "room_id": room_id,
                        "session_id": room.session_id,
                        "world_id": room.world_id,
                        "phase": room.phase.value,
                    },
                )
            ]
        # Per-room lock (the dispatcher's run_turn holds the SAME lock): never start a
        # session while a turn is running. Released in the finally block on every path.
        if not self._room_manager._lock.try_acquire(room_id, "session_start"):
            return [Error(message=f"room busy: {room_id}")]
        try:
            if self._engine is None:
                return [Error(message="engine not configured")]
            if room.world_id is None:
                return [Error(message=f"room has no bound world: {room_id}")]
            args: dict = {"world_id": room.world_id}
            if msg.title is not None:
                args["title"] = msg.title
            try:
                result = await self._engine.call_tool("session.create", args)
            except EngineError as exc:
                return [Error(message=f"session.create failed: {exc}")]
            if isinstance(result, dict) and "error" in result:
                return [Error(message=f"session.create failed: {result['error']}")]
            candidate = result.get("session_id") if isinstance(result, dict) else None
            if not isinstance(candidate, str) or not candidate:
                return [Error(message="session.create returned no usable session_id")]
            # Success: the manager is the ONLY store writer -- start_session flips OPEN ->
            # ACTIVE and appends the session_started store event with the binding.
            self._room_manager.start_session(room_id, candidate)
            # B6-U1 (emission point A): the OPEN -> ACTIVE flip is a phase change ALL room
            # members must see, so fan RoomStatus("ACTIVE") out via the sink (room-scoped);
            # the handler-return path below is sender-only and stays as-is. LIVE-ONLY by
            # coordinator ruling: room_status is never persisted and carries no seq (the
            # generic _build_event tail maps it). Every failure path above returns before
            # this point, so a failed session_start emits NOTHING and the status is unchanged.
            self._emit_to_room(room_id, RoomStatus(status="ACTIVE"))
            # The wire Event carries the seq the manager assigned to the session_started
            # store event it just appended (B3-U2) -- no second append.
            seq = self._room_manager.last_seq_for(room_id, "session_started")
            return [
                Event(
                    seq=seq,
                    kind="session_started",
                    payload={
                        "room_id": room_id,
                        "session_id": candidate,
                        "world_id": room.world_id,
                        "phase": room.phase.value,
                    },
                )
            ]
        finally:
            self._room_manager._lock.release(room_id)

    async def _on_dm_tool_call(
        self, msg: DmToolCall, registry: ConnectionRegistry, conn: Connection
    ) -> list[WireMessage]:
        # HB3-8 (request-lifecycle.md section 3.5): DM direct tool calls. The DM is the
        # authority, so the call commits DIRECTLY with no self-gate (D4); players are
        # excluded upstream (dispatch.py DM-gates the route). Order of guards:
        # 1. unknown room / CLOSED room -> one Error event each. No phase requirement
        #    beyond non-closed (OPEN and ACTIVE both allowed; the spec imposes no session
        #    requirement on DM direct calls).
        # 2. lock-serialized: a running graph turn holds the SAME per-room RoomLock, so
        #    WAIT for the lock to free -- but non-blockingly for the event loop: poll
        #    is_locked with a short sleep, bounded by DM_TOOL_LOCK_TIMEOUT_SECONDS. On
        #    timeout -> one Error, engine NOT called. The race between the poll and the
        #    acquire is covered by the same Error path. The lock is released in the
        #    finally on EVERY exit path.
        # 3. engine call with the U6/U7 error taxonomy (EngineError / error envelope ->
        #    one Error event); ANY other exception propagates (fail loud). No tool-name
        #    whitelist, no args mutation (no role injection: the engine logs its own
        #    events; attribution is out of scope).
        # 4. success: ONE Event dm_tool_result with the verbatim result. ASSUMPTION: the
        #    docs pin no success response contract; kind/payload is this unit's convention.
        #    Sender-only delivery is automatic via the handler return path.
        room_id = msg.room_id
        try:
            room = self._room_manager.get_room(room_id)
        except RoomNotFoundError:
            return [Error(message=f"unknown room: {room_id}")]
        if room.is_closed():
            return [Error(message=f"room is closed: {room_id}")]
        # Non-blocking idle wait: poll the manager's lock view while a turn may hold it.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + DM_TOOL_LOCK_TIMEOUT_SECONDS
        while self._room_manager.is_locked(room_id):
            if loop.time() >= deadline:
                return [Error(message=f"room busy: {room_id}")]
            await asyncio.sleep(DM_TOOL_LOCK_POLL_SECONDS)
        if not self._room_manager._lock.try_acquire(room_id, "dm_tool_call"):
            # Race: the lock was re-taken between the poll and the acquire -> same path.
            return [Error(message=f"room busy: {room_id}")]
        try:
            if self._engine is None:
                return [Error(message="engine not configured")]
            try:
                result = await self._engine.call_tool(msg.tool, msg.args)
            except EngineError as exc:
                return [Error(message=f"{msg.tool} failed: {exc}")]
            if isinstance(result, dict) and "error" in result:
                return [Error(message=f"{msg.tool} failed: {result['error']}")]
            # Persist BEFORE emitting (B3-U2): the manager appends dm_tool_result (a
            # wire-only, no-op-fold kind) and the wire Event carries the store seq.
            wire_payload = {"tool": msg.tool, "result": result}
            seq = self._room_manager.record_event(
                room_id, "dm_tool_result", wire_payload
            )
            # Unit 9a DM pre-create path (design sec 4): the DM creates ready-to-use
            # characters through dm_tool_call (DM-gated upstream). After a
            # SUCCESSFUL character.create, the room's UNASSIGNED-only list grew:
            # re-fan characters_available room-wide (the create itself binds
            # NOTHING -- DM-created characters stay unassigned until a player
            # claims them). Best-effort, inside the lock (the engine list call
            # follows the create under the same hold).
            if msg.tool == "character.create":
                await self._fan_out_characters_available(room_id)
            return [
                Event(
                    seq=seq,
                    kind="dm_tool_result",
                    payload=wire_payload,
                )
            ]
        finally:
            self._room_manager._lock.release(room_id)

    async def _on_run_turn(self, msg: WireMessage, registry: ConnectionRegistry, conn: Connection) -> list[WireMessage]:
        room_id = msg.room_id
        try:
            room = self._room_manager.get_room(room_id)
        except RoomNotFoundError:
            return [Error(message=f"unknown room_id: {room_id}")]
        # D7: session_start SOLELY owns the OPEN -> ACTIVE flip; this bridge no longer
        # transitions anything. A non-ACTIVE room has no session, so refuse with a single
        # Error event ("session not started"): no flip, no scheduling (failure mode 7).
        if room.phase != Phase.ACTIVE:
            return [Error(message="session not started")]
        # Schedule the run; it holds the per-room lock for the whole turn (incl. interrupt/resume).
        self._schedule(asyncio.create_task(self._dispatcher.run_turn(room_id)))
        return []

    async def _on_approval(self, msg: WireMessage, registry: ConnectionRegistry, conn: Connection) -> list[WireMessage]:
        # approval.decision is approve|reject|edit; map to the dispatcher's action vocabulary.
        decision = {"approval_id": msg.approval_id}
        if msg.decision == "approve":
            decision["action"] = "approve"
        elif msg.decision == "reject":
            decision["action"] = "decline"  # reject maps to decline (R5)
        else:  # edit
            decision["action"] = "edit"
            decision["edits"] = getattr(msg, "edits", None) or {}
        # set_room_decision is SYNC and only touches an asyncio Future; calling it from the loop is safe.
        self._dispatcher.set_room_decision(msg.room_id, decision)  # type: ignore[attr-defined]
        return []

    async def _on_cancel(self, msg: WireMessage, registry: ConnectionRegistry, conn: Connection) -> list[WireMessage]:
        # OQ4 ruling (harness-state-rulings.md): cancel of an IDLE room is an ACKED no-op.
        # The ack is SENDER-SCOPED -- one Error returned to the CANCELLING connection only
        # (the dm_tool_call Error precedent in this file), NOT a room-wide harness_state:
        # there is no run, so there is no lifecycle frame to fan out. The synchronous
        # run_state_for pre-check is the same pattern _on_room_close uses to decide whether
        # a live run needs canceling; CancelOutcome itself is computed INSIDE the
        # fire-and-forget dispatcher task and stays unreachable here by design (awaiting
        # it in the handler would block the connection on checkpoint IO and bypass the
        # _drain_task_errors isolation, so it is the wrong seam). An unknown room reads
        # IDLE too and gets the same ack ("no active turn" is true either way).
        if self._dispatcher.run_state_for(msg.room_id) == RunState.IDLE:
            return [Error(message=f"no active turn: {msg.room_id}")]
        # Live run (RUNNING or PAUSED_AT_GATE): schedule as before; the dispatcher's
        # on_cancel emits harness_state(canceled) for the non-IDLE outcome it computes.
        self._schedule(asyncio.create_task(self._dispatcher.on_cancel(msg.room_id)))
        return []

    async def _on_room_close(self, msg: RoomClose, registry: ConnectionRegistry, conn: Connection) -> list[WireMessage]:
        # B6-U2 (harness.md section 12): close the room. DM-only -- the role gate lives in
        # route() (wire/dispatch.py), like steer/cancel/session_start; this handler stays
        # role-free by design. COORDINATOR RULINGS:
        # a. Unknown room -> one Error, in the manager's unknown-room vocabulary (the same
        #    RoomNotFoundError close_room itself raises for unknown rooms).
        # b. Already CLOSED -> silent idempotent ack: return [], NO second room_closed store
        #    event, no re-cancel, no second fan-out (a retried close is harmless).
        # ORDER OF c/d/e IS LOAD-BEARING: cancel/waiter/gate steps happen BEFORE
        # close_room, because close_room mutates the lock/phase and post-close
        # record_event raises RoomClosedError -- a live run must cancel against a LIVE
        # manager; do NOT rely on RoomClosedError as the close mechanism (it fires
        # mid-graph on the fail-loud path instead).
        # f. The close is acked by the room-wide RoomStatus("CLOSED") fan-out (LIVE-ONLY,
        #    never persisted, no seq -- the B6-U1 seam); the handler returns [] (no direct
        #    frames). Connections are NOT unbound (B4: closed rooms are resume-only;
        #    membership survives).
        # W1: every dispatcher interaction goes through self._dispatcher (the bridge's
        #    injected reference); never reach for cancel.ROOM_MANAGER.
        room_id = msg.room_id
        try:
            room = self._room_manager.get_room(room_id)
        except RoomNotFoundError:
            return [Error(message=f"unknown room_id: {room_id}")]
        if room.is_closed():
            # b. Idempotent: closing an already-CLOSED room is a no-op ack.
            return []
        # c. Open gate: decline the parked waiter with the same veto shape the steer and
        #    cancel paths use (approval_id None decides ALL pending approvals), then close
        #    the registry gate so no approval can resolve against a closing room. The
        #    decision carries a done() guard in the dispatcher, so a missing/already-resolved
        #    waiter is a deliberate no-op, never a crash.
        if registry.has_gate(room_id):
            self._dispatcher.set_room_decision(
                room_id, {"action": "decline", "approval_id": None}
            )
            registry.close_gate(room_id)
        # d. Live run (RUNNING or PAUSED_AT_GATE): cancel through the dispatcher and AWAIT
        #    it, so the cancel path completes BEFORE close_room releases the lock and flips
        #    the phase. IDLE rooms skip this (run_state_for defaults to IDLE for rooms the
        #    dispatcher has never run).
        if self._dispatcher.run_state_for(room_id) != RunState.IDLE:
            await self._dispatcher.on_cancel(room_id)
        # e. Force-close from ANY phase: clears thinking, releases the lock, clears the turn
        #    buffer, drops the pending steer, and appends the room_closed store event (the
        #    durable close fact; part of CLOSED-room resume replay by ruling).
        self._room_manager.close_room(room_id)
        # f. Room-wide CLOSED ack via the sink fan-out; LIVE-ONLY, no seq. Membership is
        #    NOT unbound (B4 ruling).
        self._emit_to_room(room_id, RoomStatus(status="CLOSED"))
        # g. No direct frames: the fan-out above IS the ack.
        return []

    async def _on_chat(self, msg: WireMessage, registry: ConnectionRegistry, conn: Connection) -> list[WireMessage]:
        # chat is buffered, not a turn (request-lifecycle.md section 3.1). Unknown room is an error.
        room_id = msg.room_id
        try:
            room = self._room_manager.get_room(room_id)
        except RoomNotFoundError:
            return [Error(message=f"unknown room_id: {room_id}")]
        # Unit 9a order of facts: the room-level fact (closed) precedes the
        # identity-level fact (unbound), so a CLOSED room keeps its existing
        # "room is closed" Error even for unbound senders.
        if room.is_closed():
            return [Error(message=f"room is closed: {room_id}")]
        # Unit 9a character gate: an UNBOUND sender is blocked from chat -- the
        # line is NOT persisted and NO fan-out happens (the guard is the shared
        # _require_bound_character helper; future player verbs call the same one).
        if self._require_bound_character(room_id, conn) is not None:
            return [Error(message="character required: create or select one")]
        try:
            self._room_manager.add_chat(msg.room_id, {"role": "player", "text": msg.text})
        except RoomNotFoundError:
            return [Error(message=f"unknown room_id: {room_id}")]
        except RoomClosedError:
            return [Error(message=f"room is closed: {room_id}")]
        # U8: player chat is a REAL chat -- fan the line out room-wide as an
        # Event REUSING the chat_appended store seq that add_chat just wrote
        # (persist-before-fan-out; mirrors the membership_changed precedent).
        # EVERY bound conn receives it INCLUDING the sender: the receipt IS
        # the delivered ack, so the web client drops its local echo. Chat
        # returns [] -- no self-reorder (the sink push happens while the
        # handler runs, i.e. before any return frames).
        seq = self._room_manager.last_seq_for(room_id, "chat_appended")
        self._emit_to_room(
            room_id,
            Event(
                seq=seq,
                kind="chat_appended",
                payload={"turn_request": {"role": "player", "text": msg.text}},
            ),
        )
        return []

    async def _on_character_select(self, msg: WireMessage, registry: ConnectionRegistry, conn: Connection) -> list[WireMessage]:
        # Unit 9a: bind the sender's identity to an available character. ONE-SHOT:
        # a second binding for the same identity is refused (the room state is
        # authoritative -- the engine stays a plain service). Success returns no
        # frame of its own: the bind fans TWO room-wide frames (unit 9c, 9b review
        # D1) -- membership_changed FIRST (the roster snapshot; the bind becomes
        # live for every bound conn INCLUDING the sender), then the
        # characters_available re-fan (the sender's picker entry for the claimed
        # character disappears).
        # D1: the verb is serialized under the SAME per-room RoomLock dm_tool_call
        # uses (the lock provably spans an engine await -- dm_tool_call holds it
        # across character.create + the re-fan). The one-shot check, the D3
        # validation, the bind and the re-fan run under ONE hold, so concurrent
        # frames (same conn, or two conns, select/create interleaved) serialize:
        # the loser re-checks and sees the winner's bind.
        # D3: character_id must be in the CURRENT unassigned set -- the exact
        # computation the fan-out uses (engine character_list minus room-bound
        # ids). An id bound to another identity OR nonexistent/dangling is
        # refused: ONE Error, NO bind, NO fan-out. Fail-closed: an engine hiccup
        # yields an empty set, so nothing validates while the list is unreachable.
        room_id = msg.room_id
        try:
            room = self._room_manager.get_room(room_id)
        except RoomNotFoundError:
            return [Error(message=f"unknown room: {room_id}")]
        if room.is_closed():
            return [Error(message=f"room is closed: {room_id}")]
        identity = self._resolve_identity(room, conn)
        if identity is None:
            # Dispatch keeps these verbs authenticated at the wire level; an
            # unresolvable identity here is handler-level fail-closed.
            return [Error(message="authentication required")]
        # Cheap deterministic refusal first: an already-bound identity never waits
        # for the lock (the outcome is decided without it). The authoritative
        # one-shot check re-runs under the lock below.
        if self._room_manager.get_character(room_id, identity) is not None:
            return [Error(message="already bound; one character per identity")]
        if not await self._wait_room_lock(room_id, "character_select"):
            return [Error(message=f"room busy: {room_id}")]
        try:
            # Authoritative one-shot check (D1): under the lock no other verb can
            # bind between this check and set_character below.
            if self._room_manager.get_character(room_id, identity) is not None:
                return [Error(message="already bound; one character per identity")]
            available = await self._characters_available_payload(room_id)
            available_ids = {c["id"] for c in available}
            if msg.character_id not in available_ids:
                return [
                    Error(
                        message="character not available: choose an id from characters_available"
                    )
                ]
            self._room_manager.set_character(room_id, identity, msg.character_id)
            # Unit 9c (9b review D1): the bind IS a membership fact -- fan
            # membership_changed room-wide (EVERY bound conn INCLUDING the
            # binder) so the roster/gating fold lands LIVE, not only on resume.
            # Join-path convention (the join emission above): persist-before-
            # fan-out -- set_character appended the membership_changed store
            # event just now; the wire frame REUSES that exact seq via the same
            # last_seq_for store-lookup pattern the chat fan-out uses (the
            # fan-out appends nothing), and carries the roster SNAPSHOT payload
            # (dict() re-copies so the frame cannot alias live state). The fan-
            # out stays under the SAME lock hold (D1 serialization unregressed).
            membership_seq = self._room_manager.last_seq_for(
                room_id, "membership_changed"
            )
            self._emit_to_room(
                room_id,
                Event(
                    seq=membership_seq,
                    kind="membership_changed",
                    payload={"roster": dict(room.members())},
                ),
            )
            # BOTH frames, membership FIRST (join-path order): the roster updates
            # before the picker refresh. ONE engine list call per select (D3):
            # the picker re-fan REUSES the validated list -- the room lock
            # guarantees nothing changed the bound set between validation and
            # fan-out -- minus the just-claimed id (N1, doc 3.14: the sender's
            # picker entry for the claimed character disappears from the
            # delivered frame).
            await self._fan_out_characters_available(
                room_id,
                characters=[c for c in available if c["id"] != msg.character_id],
            )
            return []
        finally:
            self._room_manager._lock.release(room_id)

    async def _on_character_create(self, msg: WireMessage, registry: ConnectionRegistry, conn: Connection) -> list[WireMessage]:
        # Unit 9a: create AND bind (player create = create-and-bind, design sec 2).
        # The engine call is the authoritative write; a failure yields exactly
        # ONE Error frame and binds NOTHING. Success binds the creator via the
        # room-machine seam and fans the bind out room-wide (unit 9c, 9b review
        # D1): membership_changed FIRST (roster snapshot), then the
        # characters_available re-fan -- same two-frame convention as select. The
        # session gate uses the existing "session not started" vocabulary.
        # D1: serialized under the SAME per-room RoomLock dm_tool_call uses (see
        # _on_character_select): the one-shot guard, the engine call and the bind
        # run under ONE hold, so concurrent creates serialize -- the second
        # frame's guard re-check sees the first bind and refuses (EXACTLY ONE
        # bind + ONE one-shot Error; no silent overwrite, no orphaned success).
        room_id = msg.room_id
        try:
            room = self._room_manager.get_room(room_id)
        except RoomNotFoundError:
            return [Error(message=f"unknown room: {room_id}")]
        if room.is_closed():
            return [Error(message=f"room is closed: {room_id}")]
        identity = self._resolve_identity(room, conn)
        if identity is None:
            return [Error(message="authentication required")]
        # One-shot guard BEFORE the engine call: an already-bound identity never
        # reaches the engine (the refusal is cheap and deterministic). The
        # authoritative check re-runs under the lock below.
        if self._room_manager.get_character(room_id, identity) is not None:
            return [Error(message="already bound; one character per identity")]
        if not await self._wait_room_lock(room_id, "character_create"):
            return [Error(message=f"room busy: {room_id}")]
        try:
            # Authoritative one-shot check (D1): under the lock no other verb can
            # bind between this check and set_character below -- the engine await
            # cannot interleave a competing bind.
            if self._room_manager.get_character(room_id, identity) is not None:
                return [Error(message="already bound; one character per identity")]
            if room.session_id is None:
                return [Error(message="session not started")]
            if self._engine is None:
                return [Error(message="engine not configured")]
            args = {"session_id": room.session_id, "name": msg.name}
            if msg.template is not None:
                args["template"] = msg.template
            if msg.data is not None:
                args["data"] = msg.data
            try:
                result = await self._engine.call_tool("character.create", args)
            except EngineError as exc:
                return [Error(message=f"character.create failed: {exc}")]
            if isinstance(result, dict) and "error" in result:
                return [Error(message=f"character.create failed: {result['error']}")]
            character_id = result.get("character_id") if isinstance(result, dict) else None
            if not isinstance(character_id, str) or not character_id:
                return [Error(message="character.create returned no usable character_id")]
            self._room_manager.set_character(room_id, identity, character_id)
            # Unit 9c (9b review D1): the bind IS a membership fact -- fan
            # membership_changed room-wide (EVERY bound conn INCLUDING the
            # binder), join-path convention: persist-before-fan-out (set_character
            # appended the membership_changed store event just now; the wire frame
            # REUSES that exact seq via last_seq_for -- the same store-lookup
            # pattern the chat fan-out uses -- and carries the roster snapshot).
            # Under the SAME lock hold (D1 serialization unregressed). Membership
            # FIRST, then the picker re-fan (select-path order).
            membership_seq = self._room_manager.last_seq_for(
                room_id, "membership_changed"
            )
            self._emit_to_room(
                room_id,
                Event(
                    seq=membership_seq,
                    kind="membership_changed",
                    payload={"roster": dict(room.members())},
                ),
            )
            await self._fan_out_characters_available(room_id)
            return []
        finally:
            self._room_manager._lock.release(room_id)

    async def _on_steer(self, msg: Steer, registry: ConnectionRegistry, conn: Connection) -> list[WireMessage]:
        # B5-U2 (harness.md section 9, request-lifecycle.md section 3.2): steer at an OPEN
        # gate is consumed as a DECISION on the pending approval. COORDINATOR RULINGS:
        # (1) intent classification is NOT built -- a steer at a gate ALWAYS maps to the
        # veto read {"action": "decline", "approval_id": None}; edit intent is not
        # supported (wire-freeze revisit item). (2) approval_id None decides ALL pending
        # approvals (apply_dm_decision semantics, turn_graph.py), matching how the reaper
        # and the cancel path decline. No new wire fields: the steer stays text-only.
        # Gate-open detection keys on the REGISTRY gate (has_gate), NOT run_state:
        # gate_resolved is emitted while run_state is still PAUSED_AT_GATE and the
        # RUNNING reset comes after (dispatcher.py), so a run_state-keyed check would
        # misclassify in that window.
        # The DM-role gate lives in route() (wire/dispatch.py); this handler stays
        # role-free by design. Either branch returns ZERO wire frames (RISK 9).
        room_id = msg.room_id
        if registry.has_gate(room_id):
            # set_room_decision carries a done() guard (dispatcher.py), so if the turn
            # was aborted or the decision waiter is otherwise gone (e.g. cancel resolved
            # it first with decline -- the abort-then-resolve ordering of handle_cancel),
            # this is a deliberate NO-OP: the steer is lost by design while the gate is
            # closing. No resurrect, no crash, no buffer/slot write.
            self._dispatcher.set_room_decision(
                room_id, {"action": "decline", "approval_id": None}
            )
            return []
        # Context-steer path (B5-U1, unchanged; request-lifecycle.md section 3.2, "Gate
        # CLOSED" branch): with no live gate, a steer is a turn_request tagged
        # {role: "dm_steer"} appended to the room buffer AND written to the room's
        # pending-steer slot (RoomSessionManager.set_pending_steer), which the dispatcher
        # folds into dm_instruction at the NEXT run_turn's graph seed (harness.md:179,
        # read-and-clear, last-write-wins). Both deliveries are intended per spec: a
        # superseded steer still reaches the model as a recent_chat buffer line
        # (request-lifecycle.md:99 "enqueue it as a turn_request" AND fold, RISK 8).
        # This fall-through ALSO covers the reaper race (RISK 2): a steer arriving
        # after the 30s auto-decline finds the gate already closed by the
        # gate_resolved emit and folds as context instead of being silently dropped.
        try:
            self._room_manager.add_chat(room_id, {"role": "dm_steer", "text": msg.text})
            # B5-U1: also slot the steer for the next run's dm_instruction fold
            # (inside the same try: same room, same unknown/closed error vocabulary).
            self._room_manager.set_pending_steer(room_id, msg.text)
        except RoomNotFoundError:
            return [Error(message=f"unknown room_id: {room_id}")]
        except RoomClosedError:
            return [Error(message=f"room is closed: {room_id}")]
        # Invisible to players, not logged as a game event (request-lifecycle.md section 3.2).
        return []

    async def _on_resume(
        self, msg: Resume, registry: ConnectionRegistry, conn: Connection
    ) -> list[WireMessage]:
        """Resume replay for a reconnected client (spec 4, SU-4).

        PRECONDITION (spec 4(d); stated, NOT enforced here): the conn is
        AUTHENTICATED and bound to msg.room_id. The dispatch auth-gate
        (connection-registry.md 3.5 leg 2 + the room-match check) enforces
        this BEFORE the handler runs; the handler does not re-check (one
        enforcement site, not two).

        Replay-only handler: it NEVER binds (spec 4(c) / B-I-4) -- zero
        binding or auth-gate calls here; the only writer of room_id/player_id
        is the auth handler (connection-registry.md 4.3 step 3).
        """
        # B3-U3 (resume; harness.md section 13, wire-endpoints.md O5): reconnect replay.
        # msg.seq is the last-seen wire seq, EXCLUSIVE: the backend replays every event
        # whose seq is GREATER than msg.seq. event_store.replay is inclusive-from, so
        # start_from_seq=msg.seq + 1 implements "seq > msg.seq". A non-positive msg.seq
        # replays everything from the room's first event (store seqs start at 1, so
        # seq 0 -> start_from_seq 1 is the full log; the same math covers negatives).
        #
        # Guards (B3 design brief Q4):
        # - unknown room -> one Error (same vocabulary as the other handlers).
        # - CLOSED rooms MAY resume: harness.md section 12 keeps closed rooms read-only
        #   and resume is a read; the room_closed event (the room's final log entry)
        #   IS part of the replay. No error for closed rooms.
        #
        # Store read path (B4-U2: the interim is ENDED): replay goes through the
        # public manager accessor RoomSessionManager.replay_events (thin delegation
        # to the EventStore, mirroring its inclusive-from replay semantics) -- no
        # more private _event_store reach-in for the replay itself. A storeless
        # manager (in-memory fallback) still has no replayable log (its in-memory
        # kind log carries no payloads), so resume is still refused with one Error;
        # that guard now uses the public has_event_store() view. The host_server
        # wiring (B3-U1) always configures a store.
        #
        # Replay exclusions (B3-U3 ruling + DEF-1 fix + SU-4 / spec 4(b)): kind
        # "steer" (log-only; kept for the day record_steer gains a production
        # caller), the connection-lifecycle kinds "room_joined" / "room_left"
        # (membership noise, not per-room state), and "player_joined" (durable,
        # but the joiner's identity is re-established via auth on reconnect,
        # not replay -- spec 4(b); roster data already reaches members via the
        # membership_changed roster snapshot). In PRODUCTION a DM steer is persisted by
        # _on_steer via manager.add_chat as kind "chat_appended" with payload
        # {"turn_request": {"role": "dm_steer", ...}} -- record_steer has no
        # production caller, so the kind-level "steer" exclusion alone never
        # fires and DM steer text would leak to any resuming player (DEF-1).
        # Hence the payload-level filter: a chat_appended event is dropped iff
        # its payload dict carries role "dm_steer" (checked at the top level
        # and inside "turn_request", the shape add_chat actually writes). The
        # filter is exact, NOT fail-open: only a dict payload with that role is
        # excluded; non-dict payloads and every other event pass through. All
        # other events pass through in store order with their store seq
        # (wire Event.seq == store seq since B3-U2).
        #
        # DM filter (B4-U3, RISK 8 ruling, reworked for token identity): dm_tool_result
        # is DM-only machinery (results of DM-authority tool calls). Delivery is
        # sender-only, but the SENDER may itself be a PLAYER connection, so
        # sender-only delivery alone does not protect it: exclude kind
        # "dm_tool_result" from the replay UNLESS the resuming connection resolves to
        # a DM. is_dm is sourced from the Player the conn is bound to
        # (connection-registry.md 5.1 chain): room.find_player(conn.player_id) ->
        # player.is_dm. FAIL-CLOSED (spec 4(a)): a conn whose player_id is None,
        # or a player that does not resolve, is treated as a player
        # (is_dm False).
        #
        # Delivery: returning the list is enough -- the transport pushes handler
        # results to the SENDER's conn only, so the replay reaches the resuming
        # client with NO fan-out (sender-only kinds like dm_tool_result never leak
        # to other connections).
        room_id = msg.room_id
        if not self._room_manager.has_room(room_id):
            return [Error(message=f"unknown room: {room_id}")]
        room = self._room_manager.get_room(room_id)
        player = room.find_player(conn.player_id) if conn.player_id is not None else None
        is_dm = player is not None and player.is_dm
        if not self._room_manager.has_event_store():
            return [
                Error(
                    message=f"resume unavailable: room {room_id} has no event store"
                )
            ]
        excluded = {"steer", "room_joined", "room_left", "player_joined"}
        replayed: list[WireMessage] = []
        for ev in self._room_manager.replay_events(room_id, start_from_seq=msg.seq + 1):
            if ev.kind in excluded:
                continue
            if _is_dm_steer_chat(ev.kind, ev.payload):
                continue
            # B4-U3 (RISK 8 ruling): DM tool results replay to DMs only.
            if not is_dm and ev.kind == "dm_tool_result":
                continue
            if ev.kind == "room_created":
                # OQ-2 / OQ-B3(b) strip (spec 4(b), SU-4): replay a SHALLOW COPY
                # with the secrets popped -- "engine_config" (env-seeded config
                # incl. the API key) and owner."token_hash". Absent-key
                # discipline: .pop(key, None) so a payload missing either key
                # passes through without KeyError. The STORE line is untouched:
                # the copy is per-replay-frame and thrown away (B-I-5: replay
                # never carries engine_config, player_joined, or any hash).
                wire_payload = dict(ev.payload)
                wire_payload.pop("engine_config", None)
                owner = dict(wire_payload.get("owner") or {})
                owner.pop("token_hash", None)
                if owner:
                    wire_payload["owner"] = owner
                replayed.append(Event(seq=ev.seq, kind=ev.kind, payload=wire_payload))
            else:
                replayed.append(Event(seq=ev.seq, kind=ev.kind, payload=ev.payload))
        # H3 (OQ1): append the run-state snapshot AFTER the replay frames (same
        # ordering contract as join), on the handler RETURN path -- sender-only,
        # never fanned out. CLOSED rooms MAY resume (read-only ruling) and CAN
        # transiently carry a live/parked run (close cancels it asynchronously), so
        # the snapshot is emitted for closed rooms too: the dispatcher's cancel path
        # already cleared any held approvals, so a closed-room resume re-emits at most
        # the started frame and never stale pending_approvals. IDLE rooms (the common
        # case) contribute nothing and the replay list is unchanged.
        replayed.extend(self._run_snapshot(room_id))
        # Unit 9a: a resuming client that has NO bound character re-receives
        # the UNASSIGNED-only picker list (a live-only frame appended after the
        # replay frames -- it is NEVER persisted, so replay stays a pure log
        # copy). A BOUND identity needs no picker and gets no frame. An
        # unresolvable conn (player_id does not resolve) gets no frame either:
        # dispatch keeps resume authenticated at the wire level, so this is a
        # handler-level only state. Best-effort: an engine hiccup yields an
        # empty list and NEVER breaks the replay.
        identity = self._resolve_identity(room, conn)
        if (
            identity is not None
            and self._room_manager.get_character(room_id, identity) is None
        ):
            characters = await self._characters_available_payload(room_id)
            replayed.append(
                Event(
                    seq=self._characters_available_seq(room_id),
                    kind="characters_available",
                    payload={"characters": characters},
                )
            )
        return replayed

    async def _on_unknown(self, msg: WireMessage, registry: ConnectionRegistry, conn: Connection) -> list[WireMessage]:
        return [Error(message="unsupported action")]

    # ------------------------------------------------------------------
    # task lifecycle (keep scheduled tasks alive until they finish)
    # ------------------------------------------------------------------
    def _schedule(self, task: asyncio.Task) -> None:
        self._tasks.add(task)
        task.add_done_callback(self._discard_and_report)

    def _discard_and_report(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        # Retrieve the exception (if any) so Python does not warn "Task exception was never retrieved",
        # and preserve it for observability rather than swallowing it silently.
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                self._errors.append(exc)
