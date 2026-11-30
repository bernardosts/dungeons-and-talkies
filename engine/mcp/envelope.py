"""Response / error envelope builders (UNIT B1).

Pure dict-shaping helpers for the Dungeons & Talkies MCP server. This module
contains no tool, logic, or IO code: it only shapes the dicts returned by
tools and the engine to their final response shape.

Error envelopes are built exclusively with :func:`error_envelope` from
``engine.mcp.errors`` so there is a single source of truth for the envelope
shape (tools never re-implement it).
"""

from engine.mcp.errors import error_envelope

__all__ = [
    "dice_result",
    "encounter_view",
    "error_envelope",
    "mutation_status",
    "wrap_entity",
    "wrap_keyed_array",
]


def wrap_entity(entity: dict, key: str) -> dict:
    """Return ``{key: entity}`` (single-entity read)."""
    return {key: entity}


def wrap_keyed_array(items: list, key: str) -> dict:
    """Return ``{key: items}`` (keyed-array read; key is plural, e.g. ``characters``)."""
    return {key: items}


def mutation_status(entity_id: str, status: str, updated_fields: list[str] | None = None) -> dict:
    """Return the mutation status view.

    Tool files add noun-specific id fields (world_id / session_id / ...)
    themselves; this builder returns the shared ``id`` / ``status`` (plus
    ``updated_fields`` when provided).
    """
    result: dict = {"id": entity_id, "status": status}
    if updated_fields is not None:
        result["updated_fields"] = updated_fields
    return result


def dice_result(
    expression: str,
    rolls: list,
    total: int,
    breakdown: str,
    modifiers: dict,
) -> dict:
    """Return the dice roll result view (the five canonical result keys)."""
    return {
        "expression": expression,
        "rolls": rolls,
        "modifiers": modifiers,
        "total": total,
        "breakdown": breakdown,
    }


def encounter_view(encounter: dict) -> dict:
    """Return the encounter view: the encounter plus its outcome.

    ``outcome`` is included as-is (``encounter.get``), matching the
    encounter entity's shape.
    """
    return {"encounter": {**encounter, "outcome": encounter.get("outcome")}}
