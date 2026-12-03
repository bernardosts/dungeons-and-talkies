"""Host bridge (Unit HB0 - producer-layer bootstrap): inbound wire message -> dispatcher/room-machine primitive.

This is the first unit of the host bridge. It wires the transport handler seam to the harness
dispatcher primitives and the room session machine so an inbound wire message reaches real logic
instead of a stub. It does NOT yet touch harness graph/dispatcher code and does NOT emit the
graph's produced narration/events (that output-emission seam is a follow-up unit that injects an
emitter into the turn graph - see docs/mvp/host-bridge-design.md).

What this unit covers (control path, harness-independent):

- RUN_TURN   -> transition the room to ACTIVE and schedule HarnessDispatcher.run_turn as a task.
- APPROVAL   -> resolve a held gate via HarnessDispatcher.set_room_decision (SYNC primitive).
- CANCEL     -> schedule HarnessDispatcher.on_cancel as a task.
- CHAT_APPEND-> append the chat line to the room buffer (ROOM_MANAGER.add_chat, not a turn).
- UNKNOWN    -> emit an error event to the room.

Handlers are SYNCHRONOUS (the transport loop calls ``handler(msg, registry)`` without await), so
the async primitives (run_turn, on_cancel) are scheduled with asyncio.create_task and run in the
event loop; the handler returns immediately. The graph's produced output (narration, event,
pending_approval, room_status, history) is emitted by a later unit once the emitter seam exists.

Imports: stdlib + harness dispatcher + room machine + wire dispatch/messages/registry. ASCII only.
Modern type syntax. No emoji/arrows/box-drawing anywhere."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Protocol

from backend.harness.dispatcher import HarnessDispatcher
from backend.room_session import RoomNotFoundError, RoomSessionManager
from backend.session_state import Phase
from backend.wire.dispatch import DispatchAction
from backend.wire.messages import Error, WireMessage
from backend.wire.session_registry import ConnectionRegistry
from backend.wire.ws_transport import WirePushSink

# A handler maps (message, registry) -> server events to push. Matches the transport seam.
Handler = Callable[[WireMessage, ConnectionRegistry], list[WireMessage]]


class _RegistrableSession(Protocol):
    """The transport seam: a session that accepts (action, handler) registration."""

    def register_handler(self, action: DispatchAction, fn: Handler) -> None: ...


class HostBridge:
    """Producer layer: registers a real handler per DispatchAction on each WebSocketSession.

    Holds the harness dispatcher, the room session manager, and the connection registry. Async
    dispatcher primitives are scheduled as tasks (the transport handler is synchronous); the sync
    set_room_decision primitive is called directly. Output emission of graph-produced narration/
    events is deferred to the emitter-seam unit.
    """

    def __init__(
        self,
        dispatcher: HarnessDispatcher,
        room_manager: RoomSessionManager,
        registry: ConnectionRegistry,
        sink: WirePushSink,
    ) -> None:
        self._dispatcher = dispatcher
        self._room_manager = room_manager
        self._registry = registry
        self._sink = sink
        # Tasks scheduled for the async primitives, kept alive until done (transport is fire-and-forget).
        self._tasks: set[asyncio.Task] = set()
        # Exceptions from scheduled tasks, retrieved here so Python does not warn "Task exception was
        # never retrieved" and are preserved for observability rather than swallowed silently.
        self._errors: list[BaseException] = []
        # Monotonic wire seq assigned on emit (the wire layer owns seq end-to-end).
        self._seq = 0

    # ------------------------------------------------------------------
    # registration
    # ------------------------------------------------------------------
    def register(self, session: _RegistrableSession) -> None:
        """Register a real handler for every control-path DispatchAction on ``session``.

        The transport's WebSocketSession.register_handler takes (action, fn); only the actions this
        unit implements are registered here. Untreated actions stay unregistered and the transport
        loop skips them (its prior stub behaviour).
        """
        self._register(session, DispatchAction.RUN_TURN, self._on_run_turn)
        self._register(session, DispatchAction.APPROVAL, self._on_approval)
        self._register(session, DispatchAction.CANCEL, self._on_cancel)
        self._register(session, DispatchAction.CHAT_APPEND, self._on_chat)
        self._register(session, DispatchAction.UNKNOWN, self._on_unknown)

    def _register(self, session: _RegistrableSession, action: DispatchAction, fn: Handler) -> None:
        session.register_handler(action, fn)

    # ------------------------------------------------------------------
    # emission helper (used by UNKNOWN now; Events by the emitter-seam unit)
    # ------------------------------------------------------------------
    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _emit_to_room(self, room_id: str | None, event: WireMessage) -> None:
        """Fan ``event`` out to every connection currently bound to ``room_id`` via the sink."""
        if room_id is None:
            return
        for conn in self._registry.lookup_by_room(room_id):
            self._sink.push(conn.conn_id, event)

    # ------------------------------------------------------------------
    # control-path handlers
    # ------------------------------------------------------------------
    def _on_run_turn(self, msg: WireMessage, registry: ConnectionRegistry) -> list[WireMessage]:
        room_id = msg.room_id
        try:
            # The room must exist before the graph runs game tools. The host bridge owns the OPEN ->
            # ACTIVE transition (harness.md section 13); a missing room is an error.
            room = self._room_manager.get_room(room_id)
        except RoomNotFoundError:
            return [Error(message=f"unknown room_id: {room_id}")]
        # Only transition when OPEN; an already-ACTIVE (re-entrant) RUN_TURN is queued by the
        # dispatcher's run_turn (begin_turn returns False -> enqueue_run_turn), so skip the transition.
        if room.phase != Phase.ACTIVE:
            self._room_manager.transition_phase(room_id, Phase.ACTIVE)
        # Schedule the run; it holds the per-room lock for the whole turn (incl. interrupt/resume).
        self._schedule(asyncio.create_task(self._dispatcher.run_turn(room_id)))
        return []

    def _on_approval(self, msg: WireMessage, registry: ConnectionRegistry) -> list[WireMessage]:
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

    def _on_cancel(self, msg: WireMessage, registry: ConnectionRegistry) -> list[WireMessage]:
        self._schedule(asyncio.create_task(self._dispatcher.on_cancel(msg.room_id)))
        return []

    def _on_chat(self, msg: WireMessage, registry: ConnectionRegistry) -> list[WireMessage]:
        # chat is buffered, not a turn (request-lifecycle.md section 3.1). Unknown room is an error.
        room_id = msg.room_id
        try:
            self._room_manager.add_chat(msg.room_id, {"role": "player", "text": msg.text})
        except RoomNotFoundError:
            return [Error(message=f"unknown room_id: {room_id}")]
        return []

    def _on_unknown(self, msg: WireMessage, registry: ConnectionRegistry) -> list[WireMessage]:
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
