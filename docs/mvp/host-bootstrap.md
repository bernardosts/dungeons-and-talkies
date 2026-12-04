# Host Bootstrap (Unit HB2 - The D&T Server)

Status: DESIGN (this doc). This is the host-bridge bootstrap + entrypoint unit. It assembles and
runs the D&T server, wiring the HostBridge (HB0/HB1) to the transport, dispatcher, room machine,
registry, sink, and engine, and exposes the **SSE deployment** endpoints so the server is runtime
functional in both directions. This doc is the review anchor for HB2 and the brief source for its
implementation.

## 0. Why SSE (not WebSocket)

`wire-endpoints.md` documents two transport modes: a bidirectional WebSocket mode and an SSE
deployment (inbound over HTTP, outbound over `text/event-stream`). The status matrix in that doc
claims transport plumbing is "DONE (tested)", but that verdict was earned with fake adapters whose
`receive_text()` is *sync* - it never exercised a real socket. Reading the transports directly:

- `ws_transport.py::WebSocketSession.run()` only reads inbound frames and pushes handler results
  into the sink; it **never drains the sink to the socket** (no outbound path). Real starlette
  `receive_text()` is an async coroutine, so `iter_frames()` yields coroutines (crash at
  `from_json`). WS outbound delivery is therefore non-functional today.
- `sse_transport.py::SSESession` has a working outbound pump that drains the shared sink and formats
  frames as `data: ...\n\n`. Its inbound side ("a separate HTTP endpoint that shares the sink +
  dispatch core") is the functional path the spec designates.

HB2 therefore targets the **SSE deployment**, which is functional end-to-end without adding a new
transport component. WebSocket delivery is deferred (its outbound pump is a separate unit). This is
the correction for the WS-first drift caught during HB2's first pass.

## 1. Architecture position

Layers (locked): Frontend -> Backend(room/session state machine + harness dispatcher) -> MCP
server(engine). HB2 is the bootstrap/entrypoint that instantiates the backend stack, wires the
HostBridge seam, and exposes the SSE transport routes. It imports ONLY stdlib + Starlette/uvicorn
+ `backend.wire.*` + `engine_client` + `host_bridge`. It imports NO engine internals, NO game logic.
ASCII/extended-ASCII only.

## 2. Composition root (`create_app`) - assembled in the ASGI lifespan

`create_app()` returns a Starlette app whose **lifespan** assembles the stack. Two reasons force this:
1. `HarnessDispatcher(engine, adapter, tiers, saver)` builds the graph *eagerly* in `__init__`
   (`build_graph(deps)` with `deps["checkpoint"] = saver`), so the saver must already be an entered
   `BaseCheckpointSaver` when the dispatcher is constructed.
2. `AsyncSqliteSaver.from_conn_string(...)` is an `@asynccontextmanager` (returns a context manager,
   not a saver instance) - it MUST be entered in async code. A sync factory cannot enter it.

So the lifespan enters resources on an `AsyncExitStack` and composes the stack there:

```
stack = AsyncExitStack()
engine = injected or EngineClient();  if built: await stack.enter_context(engine)   # starts subprocess
saver  = injected or await stack.enter_context(AsyncSqliteSaver.from_conn_string(db))
db     = env DNT_CHECKPOINT_DB or "./dnt-checkpoints.db"
adapter= injected or _build_adapter()                       # see 3
tiers  = HARNESS_TIERS                                      # singleton from harness/tiers.py
dispatcher = HarnessDispatcher(engine, adapter, tiers, saver)   # builds graph eagerly in __init__
sink      = WirePushSink()
room_mgr  = RoomSessionManager()
registry  = ConnectionRegistry()
bridge    = HostBridge(dispatcher, room_mgr, registry, sink)
dispatcher.register_emitter(bridge.emit)     # HB1 seam: graph output -> sink
```

The composition is transport-agnostic; only the routes below differ per transport mode. The
`HarnessDispatcher(engine, adapter, tiers, saver)` constructor signature is verified against
`host-design.md` (4th param `saver: object`). All stack components are stored on `app.state` and
read by the routes.

### 2.1 Lifecycle + injection (ASGI lifespan)

- startup: enter engine (subprocess start) and the saver via an `AsyncExitStack`; compose the stack;
  store every component on `app.state`.
- shutdown: `await stack.aclose()` exits saver then engine in reverse order.
- **Injection for tests**: `create_app(*, engine=None, adapter=None, saver=None, db=None, tiers=...)`.
  When a component is injected (not None) the lifespan skips building/entering it. Tests inject a
  fake `engine` (a plain object - never entered when injected), a real `saver=InMemorySaver()` (no
  entering needed), and optionally a fake `adapter`. Tests then drive the app with
  `with TestClient(app, engine=<fake>, saver=InMemorySaver()) as client:` which runs the lifespan.

The engine is **lazy** in the sense that no room run starts at boot; `HarnessDispatcher` compiles the
graph once at construction (lifespan), not per turn. Room binding stays deferred (HB3). Connections
register unbound (`role=Role.PLAYER`).

## 3. Adapter bootstrap (`_build_adapter`)

The LLM endpoint is behind an adapter (system-overview.md section 4.2). `_build_adapter()`:
1. Tries `default_adapter()` (env-driven, from `backend/harness/llm_adapter.py`).
2. On `LLMError`, falls back to an env-less `LLMAdapter(model=..., base_url=...)` so the server boots
   and turns fail gracefully with an `error` event rather than blocking boot. The adapter never
   blocks startup; a missing LLM config degrades to a turn that reports an error to the client.

## 4. Routes (SSE deployment)

All routes read their components from `app.state` (populated by the lifespan).

### 4.1 Outbound stream - `GET /sse/{conn_id}`

Returns a Starlette `StreamingResponse` wrapping an `SSESession(sink, conn_id)`:
1. Resolve or register the connection in `registry` by `conn_id` with `role=Role.PLAYER` (a fresh
   `conn_id` is registered; a known one is left as-is).
2. Return `StreamingResponse(SSESession(sink, conn_id))`. The pump starts on accept and drains the
   shared sink, so any event pushed to `conn_id` (via `bridge.emit` from graph nodes, or a handler
   result) is delivered in order.
3. On disconnect, `SSESession.__aexit__` stops the pump and unsubscribes.

This is the functional outbound path.

### 4.2 Inbound - `POST /inbound`

Inbound client messages arrive over HTTP sharing the same sink + dispatch core (wire-endpoints.md:20):
1. Read the JSON body; resolve the sender with header `X-Conn-Id` (the client's SSE session id). The
   wire envelope carries only `{type, room_id, ...}` (no conn_id), so the HTTP transport carries the
   connection id in a header - the SSE-equivalent of the WS path.
2. Parse with `from_json(body)`; a framing error (`UnknownMessageType`, missing envelope fields) is
   reported to the resolved connection as an `error` event via the sink.
3. Resolve `conn = registry.lookup(conn_id)` (or register if absent); `route(RouteInput(msg, conn,
   registry))` yields a `DispatchAction`. If `conn_id` is unknown, report an `error` event to that
   connection.
4. A transient `_HttpInboundSession` implements `register_handler` so `bridge.register(session)` wires
   the five control-path actions (RUN_TURN, APPROVAL, CANCEL, CHAT_APPEND, UNKNOWN). The session stores
   the wired handlers and exposes `process(msg, registry)` = route -> handler(msg, registry) -> push
   each returned event to the sink. The endpoint calls `bridge.register(session)` then `session.process(msg)`.
5. Handler results are pushed to the sink; the SSE pump delivers them to the sender's stream.

`_HttpInboundSession` is the inbound equivalent of one WS-frame iteration in
`ws_transport.py::WebSocketSession.run()`: same parse->route->handler->push shape, but for a single
message. Keeping both sessions behind `register_handler` keeps the HostBridge seam uniform across
transports.

### 4.3 Health - `GET /health`

Returns `{"status": "ok"}`. Pure stdlib; used by tests and health checks.

## 5. Scope boundary (deferred to HB3)

HB2 does NOT implement room create/join/steer/resume/room.leave/dm_tool_call handling. Those route to
`DispatchAction` values the HostBridge leaves unregistered, so the inbound session skips them (their
prior stub behaviour). Room binding (`registry.bind_connection`) is deferred; connections register
unbound. No engine game tools are exercised at boot.

## 6. Entry point (`backend/main.py`)

`python -m backend.main` runs `create_app()` under uvicorn on `DNT_HOST`/`DNT_PORT` (defaults
`0.0.0.0`/`8000`). The app is the ASGI callable; uvicorn only drives the lifespan.

## 7. Tests (`tests/test_host_server.py`)

- (a) `create_app()` returns a Starlette app exposing `/sse`, `/inbound`, `/health` (assert via
  `app.router.routes`; no lifespan needed).
- (b) Composition wires the emitter: within `with TestClient(app, engine=<fake>, saver=InMemorySaver()) as client:`,
  assert `client.app.state.dispatcher._emitter is client.app.state.bridge.emit`, and that
  `bridge.register(fake_session)` wires exactly the five actions on the fake session.
- (c) TestClient round-trip: connect to `/sse/{conn_id}` (keep open), POST a valid `chat` frame to
  `/inbound` with header `X-Conn-Id: conn_id`; read the `/sse/{conn_id}` stream and observe the
  pushed event. Also assert a framing error on `/inbound` produces an `error` event in the sink.
