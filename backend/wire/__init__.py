"""Wire package for the Dungeons & Talkies harness (Unit 3, U3-1 foundation).

Re-exports the public U3-1 wire protocol symbols (all message dataclasses, the
:class:`WireMessage` protocol, the validation exceptions, the deterministic
framing helpers, and the type sets), the U3-3 connection registry symbols
(:class:`Role`, :class:`Connection`, :class:`ConnectionRegistry`), the U3-4
dispatch symbols, and the U3-5 WebSocket transport symbols. This package knows
nothing about the engine, the room/session machine, or any game logic.
"""

from __future__ import annotations

from .dispatch import DispatchAction, DispatchError, RouteInput, RouteResult, route
from .messages import (
    ALL_TYPES,
    WIRE_CLIENT_TYPES,
    WIRE_SERVER_TYPES,
    Approval,
    Cancel,
    Chat,
    DmToolCall,
    Error,
    Event,
    History,
    Narration,
    PendingApproval,
    Resume,
    RoomCreate,
    RoomJoin,
    RoomLeave,
    RoomStatus,
    RunTurn,
    Steer,
    UnknownMessageType,
    WireMessage,
    WireValidationError,
    _WireMessageBase,
    from_json,
)
from .replay import EventLog, StateEvent
from .seq import EventSequence
from .session_registry import Connection, ConnectionRegistry, Role
from .sse_transport import SSESession, SSEStream, format_event
from .ws_transport import WebSocketAdapter, WebSocketSession, WirePushSink

# ``to_json`` is the deterministic framing method on every wire message (each
# dataclass inherits it from ``_WireMessageBase``). Re-exported here as a
# module-level symbol so the message framing API is importable from this
# package.
to_json = _WireMessageBase.to_json

__all__ = [
    "ALL_TYPES",
    "WIRE_CLIENT_TYPES",
    "WIRE_SERVER_TYPES",
    "Approval",
    "Cancel",
    "Chat",
    "Connection",
    "ConnectionRegistry",
    "DispatchAction",
    "DispatchError",
    "DmToolCall",
    "Error",
    "Event",
    "EventLog",
    "EventSequence",
    "History",
    "Narration",
    "PendingApproval",
    "Resume",
    "Role",
    "RoomCreate",
    "RoomJoin",
    "RoomLeave",
    "RoomStatus",
    "RouteInput",
    "RouteResult",
    "RunTurn",
    "SSESession",
    "SSEStream",
    "StateEvent",
    "Steer",
    "UnknownMessageType",
    "WebSocketAdapter",
    "WebSocketSession",
    "WireMessage",
    "WirePushSink",
    "WireValidationError",
    "format_event",
    "from_json",
    "route",
    "to_json",
]
