# Dungeons & Talkies - approval-tier registry.
#
# Pure, deterministic, domain-neutral logic that decides, for a given MCP tool
# call, whether a change needs a DM approval gate before it commits. This is
# the data the ``execute_tools`` node reads. Standard library only; no engine,
# no game logic.

from collections.abc import Mapping, Sequence
from enum import IntEnum

__all__ = [
    "HARNESS_TIERS",
    "_MISSING",
    "Tier",
    "TierRegistry",
    "_carveout_for",
    "_get_by_path",
    "_iter_leaf_paths",
    "_paths_match",
    "get_tier",
]


class Tier(IntEnum):
    """Approval severity for a tool call. IntEnum so ``max()`` works."""

    AUTO = 0  # read-only / pure-compute; executes without any DM gate.
    NOTIFY = 1  # executes without a pre-commit gate; DM sees it narratively.
    GATED = 2  # waits for DM approval (interrupt) before committing.


_MISSING = object()

_GATED_DEFAULTS = (
    "world.create",
    "session.create",
    "session.update",
    "character.create",
    "character.update",
    "npc.create",
    "npc.update",
    "encounter.create",
    "encounter.update",
)

_AUTO_DEFAULTS = (
    "world.get",
    "session.get",
    "character.get",
    "character.list",
    "npc.get",
    "encounter.get",
    "dice.roll",
)


def _iter_leaf_paths(args, prefix=()):
    """Yield the argument-path (tuple of keys) of every leaf in ``args``.

    Nested dicts recurse; every non-dict value (scalar, list, ...) is a leaf.
    """
    if isinstance(args, dict):
        for key, value in args.items():
            yield from _iter_leaf_paths(value, prefix + (key,))
    else:
        yield prefix


def _get_by_path(args, path):
    """Return the value at ``path`` inside ``args`` or the ``_MISSING`` sentinel."""
    current = args
    for key in path:
        if not isinstance(current, dict) or key not in current:
            return _MISSING
        current = current[key]
    return current


def _paths_match(pattern, actual):
    """Element-wise match; ``*`` in ``pattern`` matches any single segment."""
    if len(pattern) != len(actual):
        return False
    for pattern_seg, actual_seg in zip(pattern, actual):
        if pattern_seg != "*" and pattern_seg != actual_seg:
            return False
    return True


def _carveout_for(tool, path, registry):
    """Return the carve-out for ``path`` under ``tool`` (exact, then wildcard)."""
    tool_carveouts = registry._carveouts.get(tool, {})
    if path in tool_carveouts:
        return tool_carveouts[path]
    for pattern, value in tool_carveouts.items():
        if _paths_match(pattern, path):
            return value
    return None


class TierRegistry:
    """Approval-tier registry: tool defaults plus per-argument carve-outs."""

    def __init__(self):
        self._defaults: dict[str, Tier] = {}
        self._carveouts: dict[str, dict[tuple[str, ...], tuple[Tier, float | None]]] = {}
        self._identifiers: dict[str, tuple[tuple[str, ...], ...]] = {}

    def set_default(self, tool: str, tier: Tier) -> None:
        """Set the default tier for ``tool`` (CREATE/UPDATE -> GATED, etc.)."""
        self._defaults[tool] = tier

    def set_identifier(self, tool: str, arg_path: Sequence[str]) -> None:
        """Mark an argument path as an identifier (excluded from gating -> AUTO)."""
        self._identifiers[tool] = self._identifiers.get(tool, ()) + (tuple(arg_path),)

    def set_carveout(
        self,
        tool: str,
        arg_path: Sequence[str],
        tier: Tier,
        down_threshold: float | None = None,
    ) -> None:
        """Register a per-argument carve-out for ``tool``.

        ``arg_path`` may contain ``*`` wildcards (matching any single segment).
        When ``down_threshold`` is set, a matched leaf whose resulting value is
        present and ``<= down_threshold`` is promoted to ``GATED``.
        """
        path = tuple(arg_path)
        self._carveouts.setdefault(tool, {})[path] = (tier, down_threshold)

    def _tier_for_carveout(self, carveout, path, args):
        """Resolve the tier for a single matched carve-out."""
        base_tier, down_threshold = carveout
        if down_threshold is None:
            return base_tier
        value = _get_by_path(args, path)
        if value is _MISSING or not isinstance(value, (int, float)) or isinstance(value, bool):
            return base_tier
        if value <= down_threshold:
            return Tier.GATED
        return base_tier

    def _tier_for_leaf(self, tool, path, args):
        """Tier for a single leaf argument path.

        Identifier args (entity/parent ids) are excluded from gating (AUTO).
        A matched carve-out wins over the tool default; otherwise the tool
        default applies (so consequential non-carved fields stay GATED).
        """
        if path in self._identifiers.get(tool, ()):  # type: ignore[arg-type]
            return Tier.AUTO
        carveout = _carveout_for(tool, path, self)
        if carveout is not None:
            return self._tier_for_carveout(carveout, path, args)
        return self._defaults.get(tool, Tier.AUTO)

    def get_tier(self, tool: str, args: Mapping) -> Tier:
        """Return the approval tier for a tool call given its arguments."""
        best: Tier = Tier.AUTO
        for path in _iter_leaf_paths(args):
            tier = self._tier_for_leaf(tool, path, args)
            best = max(best, tier)
        return best


def _build_registry() -> TierRegistry:
    """Populate the default HARNESS_TIERS registry from the v1 contract."""
    registry = TierRegistry()
    for tool in _GATED_DEFAULTS:
        registry.set_default(tool, Tier.GATED)
    for tool in _AUTO_DEFAULTS:
        registry.set_default(tool, Tier.AUTO)

    # Identifier args are excluded from gating (AUTO). Only meaningful args
    # (under ``updates`` / ``participant_updates`` / the create payload) gate.
    registry.set_identifier("session.create", ("world_id",))
    registry.set_identifier("session.update", ("session_id",))
    registry.set_identifier("character.create", ("session_id",))
    registry.set_identifier("character.update", ("character_id",))
    registry.set_identifier("npc.create", ("world_id",))
    registry.set_identifier("npc.update", ("npc_id",))
    registry.set_identifier("encounter.create", ("session_id",))
    registry.set_identifier("encounter.update", ("encounter_id",))

    # character.update / npc.update: hp_current gate, notes notify.
    for tool in ("character.update", "npc.update"):
        registry.set_carveout(tool, ("updates", "hp_current"), Tier.NOTIFY, down_threshold=0.0)
        registry.set_carveout(tool, ("updates", "notes"), Tier.NOTIFY)

    # session.update: title and notes notify; status stays GATED via default.
    registry.set_carveout("session.update", ("updates", "title"), Tier.NOTIFY)
    registry.set_carveout("session.update", ("updates", "notes"), Tier.NOTIFY)

    # encounter.update: per-participant hp_current gate (wildcard participant id).
    registry.set_carveout(
        "encounter.update",
        ("participant_updates", "*", "hp_current"),
        Tier.NOTIFY,
        down_threshold=0.0,
    )
    return registry


HARNESS_TIERS = _build_registry()


def get_tier(tool: str, args: Mapping) -> Tier:
    """Module-level convenience wrapping ``HARNESS_TIERS.get_tier``."""
    return HARNESS_TIERS.get_tier(tool, args)
