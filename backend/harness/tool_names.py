"""Wire-safe tool name sanitization (E2E-U5 / DEF-5).

OpenAI-compatible APIs require function names matching ``^[a-zA-Z0-9_-]+$``;
the engine's 16 MCP tools are ALL registered with dotted names
(``dice.roll``, ``character.create``, ...) and a dotted name in a bound
schema is rejected with a 400 ("Function at index 0 has an invalid name").
Sanitization is a bind-time adapter detail: the LLM sees wire-safe aliases
(``dice_roll``), while the engine, the tiers registry, ``pending_approvals``
and ``dm_tool_call`` keep the REAL dotted names. Both directions derive from
the SAME source of truth (the verbatim engine schema list in deps["tools"]),
so bind and resolve can never disagree. Pure stdlib, ASCII-only, no state,
no engine knowledge.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

# The provider-side rule (OpenAI-compatible function-name grammar), exposed
# for tests/assertions: every sanitized name MUST match it.
WIRE_NAME_RE: re.Pattern[str] = re.compile(r"^[A-Za-z0-9_-]+$")

# Everything outside the wire-safe alphabet collapses to a single '_'.
_UNSAFE_RE = re.compile(r"[^A-Za-z0-9_-]")


def sanitize_name(name: str) -> str:
    """Map a tool name to a wire-safe form: deterministic character
    substitution of every char outside [A-Za-z0-9_-] with '_'. No state, no
    engine knowledge (``dice.roll`` -> ``dice_roll``)."""
    return _UNSAFE_RE.sub("_", name)


def sanitize_schemas(schemas: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Bind-ready shallow copies of the given schemas with 'name' replaced by
    sanitize_name(name). Everything else (description, parameters) passes
    through untouched; the input schemas are never mutated."""
    return [{**schema, "name": sanitize_name(schema["name"])} for schema in schemas]


def build_wire_map(schemas: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """wire name -> real engine name, built from the verbatim engine schemas
    (the single source of truth shared with the bind-time sanitize step).

    Raises ValueError on a sanitized-name collision (e.g. a hypothetical
    engine registering both ``npc.create`` and ``npc_create``): fail loud so
    a future tool cannot silently alias. No collision exists in the locked
    v1 tool set (verified: all 16 sanitized names are unique)."""
    wire_map: dict[str, str] = {}
    for schema in schemas:
        real = schema["name"]
        wire = sanitize_name(real)
        existing = wire_map.get(wire)
        if existing is not None and existing != real:
            raise ValueError(
                f"tool name collision after sanitization: {wire!r} would map to both {existing!r} and {real!r}"
            )
        wire_map[wire] = real
    return wire_map


def resolve_name(name: str, wire_map: Mapping[str, str]) -> str:
    """wire name -> real engine name. Real (dotted) names and unknown names
    pass through UNCHANGED (identity), so pre-sanitization fakes/tests and
    hallucinated model names behave exactly as before this module existed."""
    return wire_map.get(name, name)