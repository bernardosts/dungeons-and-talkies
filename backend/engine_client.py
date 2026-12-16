"""Backend client for the D&T engine over MCP stdio transport.

The harness drives the game engine ONLY as an MCP client talking to a spawned
``python -m engine.main`` subprocess. This module never imports the engine
package and keeps no game state of its own -- it transports structured JSON
between the harness and the engine and interprets nothing about it.

Lifecycle::

    async with start_engine(data_dir=tmp) as engine:
        tools = await engine.list_tools()
        result = await engine.call_tool("dice.roll", {"expression": "2d6+3"})
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Self

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

# Repo root = parent of this file's directory (backend/ -> repo root). Used so
# the spawned engine can ``import engine`` via PYTHONPATH regardless of the
# directory the harness happens to run from.
REPO_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_ENGINE_COMMAND = sys.executable
DEFAULT_ENGINE_ARGS = ["-m", "engine.main"]
DEFAULT_DATA_DIR = "./dnt-data/"


class EngineError(Exception):
    """Raised on MCP transport failures or unparseable engine results."""


class EngineClient:
    """Async MCP client that spawns and drives the D&T engine subprocess.

    Holds no game state. ``call_tool`` returns the engine's parsed JSON result
    verbatim (including error envelopes); the caller decides what it means.
    """

    def __init__(
        self,
        data_dir: str | None = None,
        *,
        command: str | None = None,
        args: list[str] | None = None,
    ) -> None:
        if data_dir is None:
            data_dir = os.environ.get("DNT_DATA_DIR") or DEFAULT_DATA_DIR
        self._data_dir = data_dir
        self._command = command or DEFAULT_ENGINE_COMMAND
        self._args = list(args) if args is not None else list(DEFAULT_ENGINE_ARGS)
        self._session: ClientSession | None = None
        self._exit_stack: contextlib.AsyncExitStack | None = None
        self._started = False
        # Event loop captured at start(); typed sync read seams bridge onto it.
        self._loop: asyncio.AbstractEventLoop | None = None

    async def start(self) -> None:
        """Spawn the engine subprocess and complete the MCP handshake."""
        if self._started:
            return
        env = dict(os.environ)
        env["DNT_DATA_DIR"] = self._data_dir
        env["PYTHONPATH"] = f"{REPO_ROOT}{os.pathsep}{env.get('PYTHONPATH', '')}"
        params = StdioServerParameters(
            command=self._command, args=self._args, env=env
        )
        # One exit stack owns both the stdio transport (subprocess) and the
        # session. Closing it (stop) closes the session first, then the streams,
        # which sends EOF to the engine and terminates the subprocess.
        self._exit_stack = contextlib.AsyncExitStack()
        read, write = await self._exit_stack.enter_async_context(
            stdio_client(params, errlog=subprocess.DEVNULL)
        )
        self._session = await self._exit_stack.enter_async_context(
            ClientSession(read, write)
        )
        await self._session.initialize()
        self._loop = asyncio.get_running_loop()
        self._started = True

    async def list_tools(self) -> list[str]:
        """Return the sorted names of the tools exposed by the engine."""
        result = await self._require_session().list_tools()
        return sorted(tool.name for tool in result.tools)

    async def list_tool_schemas(self) -> list[dict]:
        """Return the engine's full tool schemas in bind-ready dict form.

        Each entry is ``{"name", "description", "parameters"}`` with the MCP
        ``Tool.inputSchema`` passed through verbatim: FastMCP derives it from
        the tool's flat Python type hints, so it is already JSON Schema with
        the flat positional parameters the harness calls tools with (see
        tool-contract.md). This is the schema source for ``bind_tools``;
        engine-locked passthrough keeps local copies from drifting. The
        name-only :meth:`list_tools` stays untouched for callers that just
        need names.
        """
        result = await self._require_session().list_tools()
        return [
            {
                "name": tool.name,
                "description": tool.description or "",
                "parameters": tool.inputSchema,
            }
            for tool in result.tools
        ]

    async def call_tool(
        self, name: str, arguments: dict | None = None
    ) -> dict:
        """Call an engine tool and return its parsed JSON result.

        Engine-level errors come back as a dict containing an ``error`` key; the
        caller decides how to act. MCP transport failures raise
        :class:`EngineError`.
        """
        result = await self._require_session().call_tool(name, arguments)
        if getattr(result, "isError", False):
            raise EngineError(f"engine tool '{name}' failed: {self._first_text(result)}")
        text = self._first_text(result)
        if not text:
            raise EngineError(f"engine tool '{name}' returned empty content")
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise EngineError(
                f"engine tool '{name}' returned invalid JSON: {exc}"
            ) from exc

    async def stop(self) -> None:
        """Close the MCP session and terminate the engine subprocess."""
        if self._exit_stack is not None:
            await self._exit_stack.aclose()
            self._exit_stack = None
        self._session = None
        self._started = False
        self._loop = None

    def character_list(self, session_id: str) -> list[dict]:
        """List the session's characters as the public roster view (sync seam).

        Typed adapter over the generic ``character.list`` tool: the engine
        returns a keyed array ``{"characters": [...]}`` (see the engine's
        ``wrap_keyed_array`` envelope); this unwraps it to the bare
        ``list[dict]`` the turn graph's roster refresh consumes. Engine error
        envelopes and unexpected result shapes raise :class:`EngineError`
        (callers such as the graph node guard and keep their seeded data).

        Sync by design: the graph node (``assemble_context``) is a synchronous
        function that langgraph runs on a worker thread, so the coroutine is
        bridged onto the engine event loop captured in :meth:`start`. Calling
        this from the engine loop's own thread would deadlock, so it raises
        :class:`EngineError` instead of blocking forever.
        """
        self._require_session()
        loop = self._loop
        if loop is None or loop.is_closed():
            raise EngineError("engine client is not started; call start() first")
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            raise EngineError(
                "character_list must not be called from the engine event loop "
                "thread; it blocks on the engine loop"
            )
        try:
            future = asyncio.run_coroutine_threadsafe(
                self.call_tool("character.list", {"session_id": session_id}), loop
            )
        except RuntimeError as exc:
            raise EngineError(
                f"engine tool 'character.list' could not be dispatched: {exc}"
            ) from exc
        payload = future.result()
        if isinstance(payload, dict) and "error" in payload:
            raise EngineError(
                f"engine tool 'character.list' failed: {payload['error']}"
            )
        characters = payload.get("characters") if isinstance(payload, dict) else None
        if not isinstance(characters, list):
            raise EngineError(
                "engine tool 'character.list' returned unexpected result shape: "
                f"{str(payload)[:200]}"
            )
        return characters

    def active_encounter(self, session_id: str) -> dict | None:
        """Resolve the session's active encounter view (sync seam).

        Typed adapter over ``session.get`` -> ``encounter.get``: the session
        record carries a ``current_encounter_id`` pointer; when it is set, the
        encounter view is fetched and returned as-is. Returns ``None`` when
        the pointer is absent or the encounter is not active. Engine error
        envelopes and unexpected result shapes raise :class:`EngineError`
        (callers such as the graph node guard and keep their seeded data).

        Sync by design: the graph node (``assemble_context``) is a synchronous
        function that langgraph runs on a worker thread, so the coroutine is
        bridged onto the engine event loop captured in :meth:`start`. Calling
        this from the engine loop's own thread would deadlock, so it raises
        :class:`EngineError` instead of blocking forever.
        """
        self._require_session()
        loop = self._loop
        if loop is None or loop.is_closed():
            raise EngineError("engine client is not started; call start() first")
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            raise EngineError(
                "active_encounter must not be called from the engine event loop "
                "thread; it blocks on the engine loop"
            )

        async def _resolve() -> dict | None:
            sess = await self.call_tool("session.get", {"session_id": session_id})
            if isinstance(sess, dict) and "error" in sess:
                raise EngineError(
                    f"engine tool 'session.get' failed: {sess['error']}"
                )
            session = sess.get("session") if isinstance(sess, dict) else None
            if not isinstance(session, dict):
                raise EngineError(
                    "engine tool 'session.get' returned unexpected result shape: "
                    f"{str(sess)[:200]}"
                )
            enc_id = session.get("current_encounter_id")
            if not enc_id:
                return None
            enc = await self.call_tool("encounter.get", {"encounter_id": enc_id})
            if isinstance(enc, dict) and "error" in enc:
                raise EngineError(
                    f"engine tool 'encounter.get' failed: {enc['error']}"
                )
            encounter = enc.get("encounter") if isinstance(enc, dict) else None
            if not isinstance(encounter, dict):
                raise EngineError(
                    "engine tool 'encounter.get' returned unexpected result shape: "
                    f"{str(enc)[:200]}"
                )
            if encounter.get("status") == "active":
                return encounter
            return None

        try:
            future = asyncio.run_coroutine_threadsafe(_resolve(), loop)
        except RuntimeError as exc:
            raise EngineError(
                f"engine tool 'session.get' could not be dispatched: {exc}"
            ) from exc
        return future.result()

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        await self.stop()

    def _require_session(self) -> ClientSession:
        if self._session is None:
            raise EngineError("engine client is not started; call start() first")
        return self._session

    @staticmethod
    def _first_text(result) -> str:
        content = getattr(result, "content", None) or []
        for item in content:
            text = getattr(item, "text", None)
            if text is not None:
                return text
        return ""


async def start_engine(
    data_dir: str | None = None,
    *,
    command: str | None = None,
    args: list[str] | None = None,
) -> EngineClient:
    """Return a started :class:`EngineClient` (use as an async context manager)."""
    client = EngineClient(data_dir, command=command, args=args)
    await client.start()
    return client
