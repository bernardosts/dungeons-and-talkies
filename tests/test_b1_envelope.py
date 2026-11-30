"""UNIT B1 tests: envelope builders prove EXACT output dicts.

Each test asserts equality on the full returned dict (not just key presence),
so the builders cannot drift from their contract.
"""

from engine.mcp.envelope import (
    dice_result,
    encounter_view,
    mutation_status,
    wrap_entity,
    wrap_keyed_array,
)
from engine.mcp.errors import DntError, ErrorCode, error_envelope


def test_wrap_entity_returns_full_dict():
    result = wrap_entity({"id": "w1"}, "world")
    assert result == {"world": {"id": "w1"}}
    assert result == {
        "world": {"id": "w1"}
    }


def test_wrap_keyed_array_returns_full_dict():
    result = wrap_keyed_array([{"id": "c1"}], "characters")
    assert result == {"characters": [{"id": "c1"}]}


def test_mutation_status_with_updated_fields():
    result = mutation_status("char-1", "updated", ["hp_current"])
    assert result == {
        "id": "char-1",
        "status": "updated",
        "updated_fields": ["hp_current"],
    }


def test_mutation_status_without_updated_fields():
    # updated_fields is None -> no updated_fields key at all.
    result = mutation_status("char-1", "created")
    assert result == {"id": "char-1", "status": "created"}


def test_dice_result_has_exact_five_keys_with_values():
    result = dice_result(
        "2d6+3",
        [{"die": "d6", "result": 4}, {"die": "d6", "result": 2}],
        9,
        "4 + 2 + 3 = 9",
        {"flat": 3},
    )
    assert set(result) == {"expression", "rolls", "modifiers", "total", "breakdown"}
    assert result == {
        "expression": "2d6+3",
        "rolls": [{"die": "d6", "result": 4}, {"die": "d6", "result": 2}],
        "modifiers": {"flat": 3},
        "total": 9,
        "breakdown": "4 + 2 + 3 = 9",
    }


def test_error_envelope_reuses_errors_error_envelope():
    # Reuse error_envelope from engine.mcp.errors; never re-implement it here.
    assert error_envelope(DntError(ErrorCode.SESSION_NOT_FOUND, "x")) == {
        "error": {"code": "SESSION_NOT_FOUND", "message": "x", "details": {}}
    }


def test_encounter_view_returns_expected_dict():
    assert encounter_view({"id": "e1", "outcome": "pc_wins"}) == {
        "encounter": {"id": "e1", "outcome": "pc_wins"}
    }
