"""Dice engine: parse dice expressions and roll them deterministically.

Pure computation: no persistence, no events. ``roll`` accepts an optional seed so
tests are reproducible; when no seed is supplied the global :mod:`random` module
is used.
"""

from __future__ import annotations

import random
from typing import Any

_DIGITS = "0123456789"
_DIGITS_SET = set(_DIGITS)


class DiceError(ValueError):
    """Raised when a dice expression cannot be parsed."""

def parse_expression(expression: str) -> tuple[list[tuple[str, int]], int]:
    """Parse a dice expression into ``(dice, flat)``.

    ``dice`` is a list of ``(die_type_str, count)`` tuples, e.g.
    ``[("d10", 2), ("d4", 1)]`` for ``"2d10+1d4"``. ``flat`` is the integer sum
    of the ``+N`` / ``-N`` modifiers found in the expression.
    """
    if not isinstance(expression, str) or not expression.strip():
        raise DiceError("empty or non-string dice expression")

    text = expression.strip()
    dice: list[tuple[str, int]] = []
    flat: int = 0
    i = 0
    n = len(text)

    # Accumulate die-count digits that precede a die token (NdX).
    pending_count_str: str | None = None

    while i < n:
        ch = text[i]

        if ch == "+" or ch == "-":
            # A sign starts a modifier. Its digits may either be a standalone
            # flat value (+N / -N) or the count of the following die token
            # (NdX) when the digit run is immediately followed by 'd'.
            sign = 1 if ch == "+" else -1
            j = i + 1
            if j >= n:
                raise DiceError(f"invalid flat modifier at position {i}")
            if text[j] not in _DIGITS_SET:
                raise DiceError(f"invalid flat modifier at position {i}")
            digits = [text[j]]
            j += 1
            if j < n and text[j] == "d":
                # Digits are the die's count, not a flat modifier; consume only
                # the sign so the digit run and 'd' are parsed as a die token.
                # This is only valid when a sign already separates two dice
                # ("NdX +/- NdX"). A sign before the very first token ("+NdX" /
                # "-NdX") is malformed: the sign would be silently dropped.
                if not dice and flat == 0:
                    raise DiceError(f"unexpected sign before die token at position {i}")
                i += 1
                continue
            flat += sign * int("".join(digits))
            i = j
            continue

        if ch in _DIGITS_SET:
            # A digit belongs to the count of the following die token (NdX).
            pending_count_str = pending_count_str + ch if pending_count_str is not None else ch
            i += 1
            continue

        if ch == "d":
            if i + 1 >= n:
                raise DiceError(f"incomplete die token at position {i}")
            # Face digits are the digits immediately after 'd' (e.g. '20' in d20).
            j = i + 1
            face_digits = []
            while j < n and text[j] in _DIGITS_SET:
                face_digits.append(text[j])
                j += 1
            face_str = "".join(face_digits)
            if not face_str or int(face_str) < 1:
                raise DiceError(f"invalid die face count: d{face_str}")
            # A die token must either start the expression or follow an operator
            # ("NdX +/- NdX"). A die token with no count and no preceding token
            # means two dice were concatenated without an operator ("d20d20").
            if dice and pending_count_str is None:
                raise DiceError(f"missing operator before die token at position {i}")
            count = int(pending_count_str if pending_count_str is not None else "1")
            dice.append((f"d{face_str}", count))
            pending_count_str = None
            i = j
            continue

        raise DiceError(f"unexpected character {ch!r} at position {i}")

    if pending_count_str is not None:
        raise DiceError("incomplete dice token without a die type")

    return dice, flat


def roll(
    expression: str,
    *,
    advantage: bool = False,
    disadvantage: bool = False,
    seed: int | None = None,
) -> dict[str, Any]:
    """Roll ``expression`` and return a result dictionary.

    ``advantage`` / ``disadvantage`` apply only to a single ``d20`` (or ``1d20``)
    in the expression: with advantage the d20 is rolled twice and the higher
    result is kept, with disadvantage the lower is kept. If no d20 is present the
    modifiers are ignored.
    """
    dice, flat = parse_expression(expression)

    rng = random.Random(seed if seed is not None else None)
    rolls: list[dict[str, Any]] = []

    for die_type, count in dice:
        if die_type == "d20" and (advantage or disadvantage):
            first = rng.randint(1, 20)
            second = rng.randint(1, 20)
            best = max(first, second) if advantage else min(first, second)
            rolls.append({"die": die_type, "result": best})
        else:
            # Face value is the digits after 'd' in the die type string
            # (e.g. "d20" -> 20, "d6" -> 6).
            face = int(die_type[1:])
            for _ in range(count):
                rolls.append({"die": die_type, "result": rng.randint(1, face)})

    total = sum(entry["result"] for entry in rolls) + flat

    terms = [str(entry["result"]) for entry in rolls]
    if flat != 0:
        terms.append(str(flat))
    breakdown = " + ".join(terms) + f" = {total}"

    return {
        "rolls": rolls,
        "modifiers": {"flat": flat},
        "total": total,
        "breakdown": breakdown,
    }
