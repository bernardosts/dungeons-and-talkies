"""Error types for the Dungeons & Talkies MCP server (UNIT A1).

Standard library only. Tools raise :class:`DntError` carrying an
:class:`ErrorCode` token; the MCP layer maps it to the error envelope.
"""

from enum import Enum


class ErrorCode(str, Enum):
    """Canonical error tokens returned in the MCP error envelope."""

    WORLD_NOT_FOUND = "WORLD_NOT_FOUND"
    SESSION_NOT_FOUND = "SESSION_NOT_FOUND"
    CHARACTER_NOT_FOUND = "CHARACTER_NOT_FOUND"
    NPC_NOT_FOUND = "NPC_NOT_FOUND"
    ADVENTURE_NOT_FOUND = "ADVENTURE_NOT_FOUND"
    ENCOUNTER_NOT_FOUND = "ENCOUNTER_NOT_FOUND"
    INVALID_ENCOUNTER_TYPE = "INVALID_ENCOUNTER_TYPE"
    INVALID_DICE_EXPRESSION = "INVALID_DICE_EXPRESSION"
    INVALID_CHARACTER = "INVALID_CHARACTER"
    TEMPLATE_NOT_FOUND = "TEMPLATE_NOT_FOUND"
    SESSION_REQUIRED = "SESSION_REQUIRED"
    WORLD_REQUIRED = "WORLD_REQUIRED"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class DntError(Exception):
    """Domain error carrying an :class:`ErrorCode` token.

    ``str(e)`` returns the message so it can be used directly as MCP
    error text; the full envelope is produced by :func:`error_envelope`.
    """

    def __init__(self, code: ErrorCode, message: str, details: dict | None = None):
        self.code = code
        self.message = message
        self.details = details
        super().__init__(message)

    def __str__(self) -> str:
        return self.message


def error_envelope(err: DntError) -> dict:
    """Build the MCP error envelope for a :class:`DntError`."""
    return {
        "error": {
            "code": err.code,
            "message": err.message,
            "details": err.details or {},
        }
    }
