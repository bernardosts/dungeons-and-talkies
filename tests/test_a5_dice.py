"""UNIT A5 self-check: dice engine contract."""

from engine.core.dice.engine import DiceError, parse_expression, roll


def test_zero_face_die_raises_dice_error() -> None:
    for expression in ("d0", "2d0"):
        try:
            parse_expression(expression)
        except DiceError:
            return
        raise AssertionError(f"expected DiceError for {expression}")
    try:
        roll("d0", seed=1)
    except DiceError:
        return
    raise AssertionError("expected DiceError for roll(d0, seed=1)")


def test_valid_roll_still_works_after_zero_face_fix() -> None:
    result = roll("2d6", seed=1)
    assert result["total"] == sum(entry["result"] for entry in result["rolls"])


def test_parse_multiple_die_types_with_flat() -> None:
    dice, flat = parse_expression("2d10+1d4")
    assert ("d10", 2) in dice
    assert ("d4", 1) in dice
    assert flat == 0


def test_parse_negative_flat_modifier() -> None:
    dice, flat = parse_expression("1d20-2")
    assert flat == -2
    assert dice == [("d20", 1)]


def test_parse_garbage_raises_dice_error() -> None:
    try:
        parse_expression("garbage")
    except DiceError:
        return
    raise AssertionError("expected DiceError for unparseable expression")


def test_parse_empty_face_die_raises_dice_error() -> None:
    for expression in ("dX", "d+", "1dabc", "d0"):
        try:
            parse_expression(expression)
        except DiceError:
            return
        raise AssertionError(f"expected DiceError for {expression}")
    for expression in ("dX", "d+", "1dabc", "d0"):
        try:
            roll(expression, seed=1)
        except DiceError:
            return
        raise AssertionError(f"expected DiceError for roll({expression}, seed=1)")


def test_roll_total_matches_rolls_sum_and_flat() -> None:
    result = roll("2d6", seed=1)
    assert result["total"] == sum(entry["result"] for entry in result["rolls"]) + result["modifiers"]["flat"]
    # breakdown is of the form "a + b + ... = total"
    assert result["breakdown"].endswith(f" = {result['total']}")
    assert result["modifiers"] == {"flat": 0}


def test_roll_with_flat_modifier_total() -> None:
    result = roll("2d6+3", seed=1)
    assert result["total"] == sum(entry["result"] for entry in result["rolls"]) + 3


def test_roll_single_d20_range_and_single_entry() -> None:
    result = roll("d20", seed=42)
    assert len(result["rolls"]) == 1
    entry = result["rolls"][0]
    assert entry["die"] == "d20"
    assert 1 <= entry["result"] <= 20
    assert 1 <= result["total"] <= 20


def test_roll_is_deterministic_with_seed() -> None:
    first = roll("d20", seed=7)
    second = roll("d20", seed=7)
    assert first["total"] == second["total"]
    assert first["rolls"] == second["rolls"]


def test_advantage_d20_deterministic_and_range() -> None:
    first = roll("d20", advantage=True, seed=100)
    assert 1 <= first["total"] <= 20
    second = roll("d20", advantage=True, seed=100)
    assert second["total"] == first["total"]


def test_roll_without_d20_ignores_advantage() -> None:
    result = roll("3d6", disadvantage=True)
    assert 3 <= result["total"] <= 18


def test_breakdown_omit_flat_when_zero() -> None:
    result = roll("2d6", seed=1)
    assert " = " in result["breakdown"]
    assert result["modifiers"] == {"flat": 0}


def test_sign_before_first_die_raises_dice_error() -> None:
    # A leading sign before a die token ("+NdX" / "-NdX") is malformed: the
    # sign would be silently dropped, so it must raise DiceError.
    for expression in ("-2d6", "+2d6"):
        try:
            parse_expression(expression)
        except DiceError:
            pass
        else:
            raise AssertionError(f"expected DiceError for {expression}")
        try:
            roll(expression, seed=1)
        except DiceError:
            pass
        else:
            raise AssertionError(f"expected DiceError for roll({expression}, seed=1)")


def test_valid_multidie_expression_still_parses() -> None:
    # The sign-before-die guard must not reject a sign that separates two dice.
    dice, flat = parse_expression("2d6+2d4")
    assert ("d6", 2) in dice
    assert ("d4", 2) in dice
    assert flat == 0


def test_concatenated_dice_without_operator_raises_dice_error() -> None:
    # Two dice concatenated with no operator ("d20d20") is outside the grammar.
    for expression in ("d20d20",):
        try:
            parse_expression(expression)
        except DiceError:
            pass
        else:
            raise AssertionError(f"expected DiceError for {expression}")
        try:
            roll(expression, seed=1)
        except DiceError:
            pass
        else:
            raise AssertionError(f"expected DiceError for roll({expression}, seed=1)")
