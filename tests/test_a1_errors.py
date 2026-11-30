"""UNIT A1 self-check: errors module contract."""

from engine.mcp import errors


def test_imports_succeed():
    # Module loaded successfully at import time (top-level import).
    assert errors is not None


def test_error_code_tokens():
    expected_tokens = {
        "WORLD_NOT_FOUND",
        "SESSION_NOT_FOUND",
        "CHARACTER_NOT_FOUND",
        "NPC_NOT_FOUND",
        "ADVENTURE_NOT_FOUND",
        "ENCOUNTER_NOT_FOUND",
        "INVALID_DICE_EXPRESSION",
        "INVALID_CHARACTER",
        "TEMPLATE_NOT_FOUND",
        "SESSION_REQUIRED",
        "WORLD_REQUIRED",
        "INTERNAL_ERROR",
    }
    for token in expected_tokens:
        assert hasattr(errors.ErrorCode, token), f"missing ErrorCode.{token}"
        assert errors.ErrorCode[token] == token


def test_dnt_error_attributes_and_message():
    err = errors.DntError(errors.ErrorCode.SESSION_NOT_FOUND, "no session")
    assert err.code == "SESSION_NOT_FOUND"
    assert err.message == "no session"
    assert str(err) == "no session"


def test_error_envelope_default_details():
    err = errors.DntError(errors.ErrorCode.SESSION_NOT_FOUND, "no session")
    assert errors.error_envelope(err) == {
        "error": {
            "code": "SESSION_NOT_FOUND",
            "message": "no session",
            "details": {},
        }
    }


def test_error_envelope_with_details():
    err = errors.DntError(
        errors.ErrorCode.WORLD_NOT_FOUND,
        "world not found",
        details={"world_id": "world-1"},
    )
    assert errors.error_envelope(err) == {
        "error": {
            "code": "WORLD_NOT_FOUND",
            "message": "world not found",
            "details": {"world_id": "world-1"},
        }
    }
