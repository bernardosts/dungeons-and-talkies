"""Tests for UNIT G1 (dice tool): dice.roll.

Uses the FastMCP call_tool pattern (async, content[0].text is JSON) through
the _env helper. The env is seeded for determinism.
"""

import asyncio
import json
import random
import tempfile

from mcp.server.fastmcp import FastMCP

from engine.core.store import Store
from engine.mcp.tools import dice_tools


def _env(module=dice_tools, seed=7):
    """Create a seeded env: Store + FastMCP + register the module once.

    Returns (store, _run) where _run(name, args) calls the registered tool and
    parses its JSON result text. The tool call is async, so it is run with
    asyncio.run inside the synchronous _run helper.
    """
    random.seed(seed)
    tmp = tempfile.mkdtemp()
    store = Store(tmp)
    server = FastMCP("test")
    module.register(server, store)

    async def _call(name, args):
        return await server.call_tool(name, args)

    def _run(name, args):
        return json.loads(asyncio.run(_call(name, args))[0].text)

    return store, _run


def test_dice_roll_normal_total():
    _, _run = _env(seed=7)
    result = _run("dice.roll", {"expression": "2d6+3", "modifiers": {"flat": 3}})
    assert result["expression"] == "2d6+3"
    assert result["modifiers"] == {"flat": 3}
    assert result["total"] == sum(r["result"] for r in result["rolls"]) + 3
    assert len(result["rolls"]) == 2


def test_dice_roll_invalid_expression():
    _, _run = _env(seed=7)
    result = _run("dice.roll", {"expression": "notadice"})
    assert result["error"]["code"] == "INVALID_DICE_EXPRESSION"


def test_dice_roll_advantage_d20():
    _, _run = _env(seed=7)
    result = _run("dice.roll", {"expression": "d20", "modifiers": {"advantage": True}})
    assert len(result["rolls"]) == 1
    assert 1 <= result["rolls"][0]["result"] <= 20
    assert 1 <= result["total"] <= 20


def test_dice_roll_disadvantage_d20():
    _, _run = _env(seed=7)
    result = _run("dice.roll", {"expression": "d20", "modifiers": {"disadvantage": True}})
    assert len(result["rolls"]) == 1
    assert 1 <= result["rolls"][0]["result"] <= 20
    assert 1 <= result["total"] <= 20


def test_dice_roll_passes_caller_modifiers():
    """Regression: dice_result must receive the caller's input modifiers, not the
    engine's parsed modifiers."""
    _, _run = _env(seed=7)
    result = _run("dice.roll", {"expression": "2d6", "modifiers": {"flat": 3}})
    assert result["modifiers"] == {"flat": 3}


def test_dice_roll_empty_modifiers_fallback():
    """Regression: with no caller modifiers, the fallback yields {"flat": 0}."""
    _, _run = _env(seed=7)
    result = _run("dice.roll", {"expression": "2d6+3"})
    assert result["modifiers"] == {"flat": 0}
