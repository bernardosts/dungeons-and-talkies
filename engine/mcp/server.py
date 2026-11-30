from __future__ import annotations

import os
from typing import Literal, cast

from mcp.server.fastmcp import FastMCP

from engine.core.store import Store

# Module-level server instance.
server = FastMCP("dungeons-and-talkies")

# Default data directory (overridable via the DNT_DATA_DIR env var).
DEFAULT_DATA_DIR = "./dnt-data/"


def make_store(root: str | None = None) -> Store:
    """Return a Store rooted at root, or env DNT_DATA_DIR, or ./dnt-data/."""
    if root is None:
        root = os.environ.get("DNT_DATA_DIR") or DEFAULT_DATA_DIR
    return Store(root)


def register_tools(server: FastMCP, store: Store) -> None:
    """Register every tool module onto the given server, in order."""
    from engine.mcp.tools import (
        character_tools,
        dice_tools,
        encounter_tools,
        npc_tools,
        session_tools,
        world_tools,
    )

    modules = [
        world_tools,
        session_tools,
        character_tools,
        npc_tools,
        encounter_tools,
        dice_tools,
    ]
    for module in modules:
        module.register(server, store)


def serve(transport: str = "stdio") -> None:
    """Build the store, register the tools, and run the server."""
    store = make_store()
    register_tools(server, store)
    server.run(transport=cast("Literal['stdio', 'sse', 'streamable-http']", transport))
