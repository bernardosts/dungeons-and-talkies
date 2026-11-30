"""Tests for UNIT C1 (world tools): world.create, world.get.

Uses the FastMCP call_tool pattern (async, content[0].text is JSON) through
the _call helper.
"""

import asyncio
import json
import os
import tempfile

from mcp.server.fastmcp import FastMCP

from engine.core.store import Store
from engine.mcp.tools import world_tools


def _call(name, args, tmp_path=None, module=world_tools):
    """Call a registered tool via FastMCP and parse its JSON result block.

    When ``tmp_path`` is given (a pytest tmp dir) the Store is rooted there so
    the test can assert on-disk files; otherwise an isolated temp dir is used.
    """
    if tmp_path is not None:
        store = Store(str(tmp_path))
        server = FastMCP("test")
        module.register(server, store)

        async def _run():
            return await server.call_tool(name, args)

        return json.loads(asyncio.run(_run())[0].text)

    with tempfile.TemporaryDirectory() as tmp:
        store = Store(tmp)
        server = FastMCP("test")
        module.register(server, store)

        async def _run():
            return await server.call_tool(name, args)

        return json.loads(asyncio.run(_run())[0].text)


def test_world_create_and_get_roundtrip(tmp_path):
    result = _call("world.create", {"name": "The Forge", "description": "a world of smiths"}, tmp_path=tmp_path)
    assert result["world_id"].startswith("world-")
    assert result["status"] == "created"

    world_id = result["world_id"]
    get_result = _call("world.get", {"world_id": world_id}, tmp_path=tmp_path)
    assert get_result["world"]["id"] == world_id

    # The world markdown file must exist on disk at the expected path.
    world_path = os.path.join(str(tmp_path), "worlds", f"{world_id}.md")
    assert os.path.exists(world_path)


def test_world_get_missing_returns_WORLD_NOT_FOUND(tmp_path):
    result = _call("world.get", {"world_id": "nope"}, tmp_path=tmp_path)
    assert result["error"]["code"] == "WORLD_NOT_FOUND"


def test_world_create_requires_name_and_description(tmp_path):
    result = _call("world.create", {"name": "", "description": "a world"}, tmp_path=tmp_path)
    assert result["error"]["code"] == "INVALID_CHARACTER"
