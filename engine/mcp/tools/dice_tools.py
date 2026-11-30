"""Dice tool (UNIT G1): dice.roll.

Exposes the A5 dice engine as a stateless MCP tool. No session event is
appended (the tool has no session argument; this is the documented v1
limitation). Returns plain dict envelopes (success or error_envelope).
"""

from engine.core.dice import engine
from engine.core.dice.engine import DiceError
from engine.mcp.envelope import dice_result
from engine.mcp.errors import DntError, ErrorCode, error_envelope


def dice_roll(expression: str, modifiers: dict | None = None, label: str | None = None):
    """Roll a dice expression with optional modifiers (flat/advantage/disadvantage).

    Args:
        expression: dice expression string (e.g. ``"2d6+3"``).
        modifiers: optional mapping with ``flat``, ``advantage``, ``disadvantage``.
        label: optional label for tracking (accepted for a uniform tool signature;
            the tool is stateless so it is not used).
    """
    if modifiers is None:
        modifiers = {}

    try:
        result = engine.roll(
            expression,
            advantage=modifiers.get("advantage", False),
            disadvantage=modifiers.get("disadvantage", False),
        )
        # engine.roll returns a dict with keys rolls/total/breakdown/modifiers.
        rolls = result["rolls"]
        total = result["total"]
        breakdown = result["breakdown"]
        return dice_result(
            expression,
            rolls,
            total,
            breakdown,
            modifiers or {"flat": 0},
        )
    except DiceError as exc:
        return error_envelope(DntError(ErrorCode.INVALID_DICE_EXPRESSION, str(exc)))
    except DntError as exc:
        return error_envelope(exc)
    except Exception as exc:  # noqa: BLE001 - never let an error escape
        return error_envelope(DntError(ErrorCode.INTERNAL_ERROR, str(exc)))


def register(server, store):
    """Register the ``dice.roll`` tool on the FastMCP server.

    ``store`` is accepted for signature uniformity; the dice tool is
    stateless and does not use it. No session event is appended.
    """
    server.add_tool(dice_roll, "dice.roll")
