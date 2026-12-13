"""Host bootstrap/entrypoint (Unit HB2): assemble the D&T backend stack, wire the HostBridge to the SSE
deployment, and expose the SSE-deployment routes (/sse, /inbound, /health).

This is the host bootstrap/entrypoint unit. It is transport-agnostic composition + routes: the stack
(engine, saver, adapter, dispatcher, sink, room manager, connection registry, bridge) is assembled inside
the ASGI lifespan (not in ``create_app``) so injectable components can be supplied by the caller/tests.
Outbound server events stream over SSE (``text/event-stream``) and inbound client messages arrive over
a separate HTTP endpoint that shares the same sink + dispatch core as the WebSocket transport -- this is
the SSE deployment. The WS transport has no outbound path, so it is not used here.
The inbound endpoint resolves connections through the connection registry (bare lookup: an
unknown X-Conn-Id is rejected with a 400 and creates no record -- records are born ONLY by
GET /sse, connection-registry.md 3.6 / C-I-10), and an SSE disconnect removes
the connection record from the registry. A SECOND concurrent SSE
stream on a conn_id that already has an active stream is rejected with HTTP 409 (W-SSE409):
WirePushSink keys ONE queue + subscribed-flag per conn_id, so two streams on one conn_id would
split-brain the frames (the first to close discards the shared queue).

Imports: stdlib + Starlette + backend.wire.* + backend.engine_client + harness + host_bridge + room_session.
ASCII only. Modern type syntax. No emoji/arrows/box-drawing anywhere."""

from __future__ import annotations

import contextlib
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from backend.engine_client import EngineClient
from backend.event_store import JsonlEventStore
from backend.harness.dispatcher import HarnessDispatcher
from backend.harness.llm_adapter import LLMAdapter, LLMError, default_adapter
from backend.harness.tiers import HARNESS_TIERS
from backend.host_bridge import HostBridge
from backend.room_session import RoomNotFoundError, RoomSessionManager
from backend.wire.dispatch import DispatchAction, DispatchError, RouteInput, route
from backend.wire.messages import (
    Error,
    UnknownMessageType,
    WireMessage,
    WireValidationError,
    from_json,
)
from backend.wire.session_registry import Connection, ConnectionRegistry
from backend.wire.sse_transport import SSESession
from backend.wire.ws_transport import WirePushSink

__all__ = ["create_app"]


# A handler maps (message, registry, sender connection) -> awaitable server events to push.
# Matches the wire transport seam.
Handler = Callable[[WireMessage, ConnectionRegistry, Connection], Awaitable[list[WireMessage]]]


def make_is_dm_resolver(
    room_manager: RoomSessionManager,
) -> Callable[[Connection | None], bool]:
    """Build the production DM-gate resolver for :class:`RouteInput` (R-I-5: fail CLOSED).

    Every unknown resolves to ``False``: ``conn`` None, unbound conn (``room_id`` or
    ``player_id`` None), room missing (``RoomNotFoundError``), or player missing --
    the DM gate then yields "only the DM may ...". Never raises, never defaults True.
    """

    def resolve(conn: Connection | None) -> bool:
        if conn is None or conn.room_id is None or conn.player_id is None:
            return False
        try:
            room = room_manager.get_room(conn.room_id)
        except RoomNotFoundError:
            return False
        player = room.find_player(conn.player_id)
        if player is None:
            return False
        return player.is_dm

    return resolve


def _build_adapter(injected_adapter: object | None) -> Any:
    """Build the LLM adapter: prefer the injected one; otherwise try ``default_adapter()`` and fall
    back to an env-less :class:`LLMAdapter` on ``LLMError`` so boot still starts (graceful fallback)."""
    if injected_adapter is not None:
        return injected_adapter
    try:
        return default_adapter()
    except LLMError:
        # Env-less fallback so the server still boots (spec section 3): a placeholder model + api_key lets
        # ChatOpenAI construct without env vars or network. A turn that calls complete() then fails
        # gracefully at call time (LLMError -> error event in graph state) instead of crashing boot.
        # Both args are required -- ChatOpenAI rejects model=None AND a missing api_key at construction.
        return LLMAdapter(model="env-less-fallback", api_key="env-less-fallback")


class _HttpInboundSession:
    """Inbound HTTP equivalent of one :class:`WebSocketSession.run()` iteration.

    Stores the (action, handler) registrations made by :meth:`HostBridge.register` and processes one
    parsed message: route -> handler lookup -> push handler events. The error-emission path mirrors
    ``WebSocketSession.run()``: route/handler failures become an ``error`` event pushed to the connection.
    """

    def __init__(
        self,
        conn: Connection,
        registry: ConnectionRegistry,
        sink: WirePushSink,
        resolve_is_dm: Callable[[Connection | None], bool],
    ) -> None:
        self._conn = conn
        self._registry = registry
        self._sink = sink
        self._resolve_is_dm = resolve_is_dm
        self._handlers: dict[DispatchAction, Handler] = {}

    def register_handler(self, action: DispatchAction, fn: Handler) -> None:
        self._handlers[action] = fn

    async def process(self, msg: WireMessage) -> None:
        try:
            result = route(
                RouteInput(
                    msg, self._conn, self._registry, resolve_is_dm=self._resolve_is_dm
                )
            )
        except DispatchError as exc:
            # route() raises DispatchError on auth/DM-gate violations; deliver as an error event (like run()).
            self._emit_error(str(exc))
            return
        handler = self._handlers.get(result.action)
        if handler is None:
            # A4: never silently skip an unregistered action -- emit one explicit
            # error on this connection (the action's enum member name is included
            # so the client can tell WHICH action is missing). The sink drops the
            # frame as a no-op if the connection is already unsubscribed (closed
            # SSE stream), so this cannot crash on a disconnected client.
            self._emit_error(f"not implemented: {result.action.name}")
            return
        try:
            events = await handler(msg, self._registry, self._conn)
            for event in events:
                self._sink.push(self._conn.conn_id, event)
        except Exception as exc:  # noqa: BLE001 - per-inbound-HTTP worker, fail loud via error event
            self._emit_error(str(exc))

    def _emit_error(self, message: str) -> None:
        for event in [Error(message=message)]:
            self._sink.push(self._conn.conn_id, event)


async def _sse_gen(
    sink: WirePushSink,
    conn_id: str,
    registry: ConnectionRegistry,
    active_sse: set[str],
) -> AsyncIterator[str]:
    """SSE body iterator for one connection.

    The generator wrapper is REQUIRED so Starlette's response teardown propagates to
    ``SSESession.__aexit__`` on client disconnect and stops the outbound pump. ``SSESession`` already
    formats each frame as ``data: ...\\n\\n`` (see ``sse_transport.py``), so the frame is yielded as-is
    -- yielding it again (as a naive ``data: {frame}\\n\\n``) would double-wrap and produce malformed
    SSE, which breaks the SSE-deployment end-to-end goal. The wrapper's only purpose is lifecycle.
    It also drops the connection record from the registry on teardown (OBS-2), so a disconnect does
    not leak the record for the process lifetime, and releases the W-SSE409 active-stream mark --
    the __aenter__/__aexit__ + finally pair is the leak-proof seam: disconnect, exception
    mid-stream, and normal end all run it.
    """
    try:
        async with SSESession(sink, conn_id) as session:
            async for frame in session:
                yield frame
    finally:
        # W-SSE409: release the active-stream mark FIRST (before the registry hook below)
        # so a 409 guard keyed on the mark never outlives the stream. Same teardown hook as
        # OBS-2: the response teardown closes this generator, so this runs exactly when the
        # SSE stream ends (same hook that stops SSESession's pump).
        active_sse.discard(conn_id)
        # OBS-2: on client disconnect, drop the connection record so it does not leak for
        # the process lifetime.
        registry.remove(conn_id)


async def _sse_endpoint(request: Request) -> Response:
    """GET /sse/{conn_id}: reject a second concurrent stream (409), else register the connection
    if absent and open the SSE stream.

    W-SSE409: the guard check AND the active-mark happen in this coroutine's synchronous prologue
    (no await between them), which is the only race-free seam under asyncio: a ``def`` endpoint would
    run in starlette's threadpool (two GETs could race across threads), and marking inside
    SSESession.__aenter__ is too late for the status code -- StreamingResponse sends the 200 headers
    BEFORE iterating the body, so a 409 raised there would be a 500-after-200. The mark is released
    in _sse_gen's finally (disconnect / exception / normal end).
    """
    conn_id = request.path_params["conn_id"]
    app = request.app
    active_sse: set[str] = app.state.active_sse_streams
    # W-SSE409 guard: keyed on the active-stream mark, NOT on registry presence -- a conn removed
    # from the registry but still draining must keep 409ing; after teardown a new GET succeeds.
    if conn_id in active_sse:
        # JSON error body, matching the /inbound error-response style (JSONResponse + "error" key).
        return JSONResponse(
            {"error": "sse stream already active for this connection"}, status_code=409
        )
    # Register-if-absent: an existing record (e.g. a DM created by room.create) is never
    # overwritten by the stream open. Done BEFORE marking so a failing register cannot leak a mark
    # (the generator would never start to run its finally).
    if app.state.registry.get(conn_id) is None:
        app.state.registry.register(conn_id)
    active_sse.add(conn_id)
    return StreamingResponse(
        _sse_gen(app.state.sink, conn_id, app.state.registry, active_sse),
        media_type="text/event-stream",
    )


async def _inbound_endpoint(request: Request) -> Response:
    """POST /inbound: share the sink + dispatch core with the WS transport (one iteration of run()).

    Reads the X-Conn-Id header, resolves the connection through the registry (bare lookup:
    an unknown conn_id is rejected with a 400 -- records are born ONLY by GET /sse, so POST
    creates nothing), then parses the frame (reporting a framing error as an ``error`` event
    when ``from_json`` rejects it) and runs the bridge session's registered handlers for the
    routed action. The two 400s (missing header, unknown conn_id) precede parsing: a 400 has
    no stream to push an error frame to.
    """
    app = request.app
    conn_id = request.headers.get("x-conn-id")
    if conn_id is None:
        return JSONResponse({"error": "missing or unknown connection id (X-Conn-Id)"}, status_code=400)

    # connection-registry.md 3.6 / C-I-10: records mirror LIVE STREAMS and are born ONLY by
    # GET /sse/{conn_id}. A POST with an unknown X-Conn-Id is rejected with a 400 (the body
    # string is shared with the missing-header case: "missing or unknown connection id
    # (X-Conn-Id)") and creates NO record; a known conn is returned as-is (its record is
    # never modified by per-frame traffic).
    conn = app.state.registry.get(conn_id)
    if conn is None:
        return JSONResponse(
            {"error": "missing or unknown connection id (X-Conn-Id)"},
            status_code=400,
        )
    session = _HttpInboundSession(
        conn=conn,
        registry=app.state.registry,
        sink=app.state.sink,
        resolve_is_dm=app.state.is_dm_resolver,
    )
    bridge = app.state.bridge
    bridge.register(session)

    try:
        msg = from_json(await request.body())
    except (WireValidationError, UnknownMessageType) as exc:
        # Replicate run(): a parsing failure is reported to the client as an error event.
        session._emit_error(str(exc))
        return Response(status_code=200, content=b"", media_type="application/json")

    await session.process(msg)
    return Response(status_code=200, content=b"", media_type="application/json")


def _health_endpoint(request: Request) -> Response:
    return JSONResponse({"status": "ok"})


def create_app(
    *,
    engine: object | None = None,
    adapter: object | None = None,
    saver: object | None = None,
    event_store: object | None = None,
    db: str | None = None,
    tiers: Any = HARNESS_TIERS,
) -> Starlette:
    """Build the D&T host-server app.

    The stack is assembled in the ASGI lifespan (not here) so injectable components (``engine``,
    ``adapter``, ``saver``) can be supplied by the caller/tests. Every component is stored on ``app.state``.
    """

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        stack = contextlib.AsyncExitStack()
        app.state.stack = stack

        # Engine: injected (tests) or spawned MCP subprocess client; enter only when built.
        engine_client = engine if engine is not None else EngineClient()
        if engine is not None:
            app.state.engine = engine_client
        else:
            # EngineClient is an async context manager; enter it with enter_async_context (enter_context
            # only handles sync __enter__). This built path is not exercised by tests, which inject the
            # engine, so it must use the async-enter API to actually boot.
            await stack.enter_async_context(engine_client)
            app.state.engine = engine_client

        # Checkpoint saver: injected saver needs no entering; otherwise enter the asynccontextmanager
        # from_conn_string(db). db defaults to env DNT_CHECKPOINT_DB or ./dnt-checkpoints.db.
        if saver is not None:
            app.state.saver = saver
        else:
            checkpoint_db = db if db is not None else os.environ.get(
                "DNT_CHECKPOINT_DB", "./dnt-checkpoints.db"
            )
            # from_conn_string() returns an async context manager; enter_async_context awaits its
            # __aenter__ (enter_context would raise TypeError on the sync __enter__).
            app.state.saver = await stack.enter_async_context(
                AsyncSqliteSaver.from_conn_string(checkpoint_db)
            )

        # Adapter: injected or default with graceful LLMError fallback.
        app.state.adapter = adapter if adapter is not None else _build_adapter(None)

        # Composition (dispatcher needs the engine, adapter, tiers, entered saver, and the room
        # manager; bridge needs the dispatcher, room manager, registry, and sink).
        # B3-U1: event store for room persistence. Injected (tests) or the production default
        # JsonlEventStore(), which resolves its root from env DNT_EVENT_ROOT or ./dnt-data/rooms/.
        # W1: the room manager is built BEFORE the dispatcher and passed into BOTH the dispatcher
        # and the bridge, so exactly ONE manager instance owns room state (locks, steer slot,
        # event store) for the whole app.
        room_manager = RoomSessionManager(event_store if event_store is not None else JsonlEventStore())
        dispatcher = HarnessDispatcher(
            engine_client, app.state.adapter, tiers, app.state.saver, room_manager
        )
        # E2E-U3 (DEF-4): bind the engine's tool schemas into the dispatcher's live deps so
        # llm_node can hand them to bind_tools. The engine session is guaranteed alive here (it
        # was entered above). The getattr guard keeps injected test fakes (which lack the seam)
        # working; on the built path a failing fetch RE-RAISES -- the engine is already a
        # boot-kill dependency, and binding empty silently would recreate DEF-4 invisibly.
        if hasattr(engine_client, "list_tool_schemas"):
            schemas = await engine_client.list_tool_schemas()
            dispatcher.register_tools(schemas)
        sink = WirePushSink()
        registry = ConnectionRegistry()
        # W-SSE409: per-conn_id active-SSE-stream marks. Guarded in _sse_endpoint (409 on a
        # second concurrent stream); released in _sse_gen's finally on every teardown path.
        app.state.active_sse_streams: set[str] = set()
        # U8 / D1: ROOM_CREATE (world.create) and SESSION_START (session.create) need the engine
        # handle; pass the same client the dispatcher got (injected fake in tests, spawned in prod).
        bridge = HostBridge(dispatcher, room_manager, registry, sink, engine=engine_client)
        # HB1: graph-produced output flows host -> sink -> transport through the registered emitter.
        dispatcher.register_emitter(bridge.emit)

        app.state.dispatcher = dispatcher
        app.state.sink = sink
        app.state.room_mgr = room_manager
        app.state.is_dm_resolver = make_is_dm_resolver(room_manager)
        app.state.registry = registry
        app.state.bridge = bridge

        try:
            yield
        finally:
            await stack.aclose()

    return Starlette(
        lifespan=lifespan,
        routes=[
            Route("/health", _health_endpoint, methods=["GET"]),
            Route("/sse/{conn_id}", _sse_endpoint, methods=["GET"]),
            Route("/inbound", _inbound_endpoint, methods=["POST"]),
        ],
    )
