# Unit tests for backend/harness/tiers.py.
# Standalone: no engine or game-logic imports.

from backend.harness.tiers import (
    HARNESS_TIERS,
    Tier,
    TierRegistry,
    get_tier,
)

_GATED_TOOLS = (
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

_AUTO_TOOLS = (
    "world.get",
    "session.get",
    "character.get",
    "character.list",
    "npc.get",
    "encounter.get",
    "dice.roll",
)


def _build_registry() -> TierRegistry:
    """A standalone registry mirroring the v1 contract for algorithm tests."""
    registry = TierRegistry()
    for tool in _GATED_TOOLS:
        registry.set_default(tool, Tier.GATED)
    for tool in _AUTO_TOOLS:
        registry.set_default(tool, Tier.AUTO)
    for tool in ("character.update", "npc.update"):
        registry.set_carveout(tool, ("updates", "hp_current"), Tier.NOTIFY, down_threshold=0.0)
        registry.set_carveout(tool, ("updates", "notes"), Tier.NOTIFY)
    registry.set_carveout("session.update", ("updates", "title"), Tier.NOTIFY)
    registry.set_carveout("session.update", ("updates", "notes"), Tier.NOTIFY)
    registry.set_carveout(
        "encounter.update",
        ("participant_updates", "*", "hp_current"),
        Tier.NOTIFY,
        down_threshold=0.0,
    )
    # Identifier args are excluded from gating (AUTO).
    registry.set_identifier("session.create", ("world_id",))
    registry.set_identifier("session.update", ("session_id",))
    registry.set_identifier("character.create", ("session_id",))
    registry.set_identifier("character.update", ("character_id",))
    registry.set_identifier("npc.create", ("world_id",))
    registry.set_identifier("npc.update", ("npc_id",))
    registry.set_identifier("encounter.create", ("session_id",))
    registry.set_identifier("encounter.update", ("encounter_id",))
    return registry


def test_tier_ordering() -> None:
    assert Tier.AUTO < Tier.NOTIFY
    assert Tier.NOTIFY < Tier.GATED
    assert Tier.AUTO < Tier.GATED
    assert max(Tier.AUTO, Tier.NOTIFY, Tier.GATED) is Tier.GATED


def test_read_tools_return_auto() -> None:
    for tool in _AUTO_TOOLS:
        assert get_tier(tool, {}) is Tier.AUTO
        # Even with nested arguments, a read tool stays AUTO (no carve-outs).
        assert get_tier(tool, {"id": "abc", "updates": {"hp_current": 1}}) is Tier.AUTO


def test_unknown_tool_returns_auto() -> None:
    assert get_tier("does.not.exist", {}) is Tier.AUTO
    assert get_tier("does.not.exist", {"foo": {"bar": 1}}) is Tier.AUTO


def test_create_tools_default_to_gated() -> None:
    for tool in ("world.create", "character.create", "session.create"):
        # Only identifiers present -> default tier (GATED), no carve-out matches.
        assert get_tier(tool, {"id": "x", "name": "y"}) is Tier.GATED


def test_character_update_hp_current_threshold() -> None:
    # hp_current above 0 -> NOTIFY (carve-out base tier).
    assert get_tier("character.update", {"updates": {"hp_current": 12}}) is Tier.NOTIFY
    # hp_current exactly 0 -> GATED (down_threshold gate).
    assert get_tier("character.update", {"updates": {"hp_current": 0.0}}) is Tier.GATED
    # hp_current below 0 -> GATED.
    assert get_tier("character.update", {"updates": {"hp_current": -5}}) is Tier.GATED
    # hp_current missing -> base tier NOTIFY.
    assert get_tier("character.update", {"updates": {"notes": "healed"}}) is Tier.NOTIFY


def test_character_update_notes_notify() -> None:
    assert get_tier("character.update", {"updates": {"notes": "gained a level"}}) is Tier.NOTIFY


def test_npc_update_hp_current_threshold() -> None:
    assert get_tier("npc.update", {"updates": {"hp_current": 3}}) is Tier.NOTIFY
    assert get_tier("npc.update", {"updates": {"hp_current": 0}}) is Tier.GATED
    assert get_tier("npc.update", {"updates": {"hp_current": -1}}) is Tier.GATED


def test_session_update_title_and_notes_notify() -> None:
    assert get_tier("session.update", {"updates": {"title": "New Campaign"}}) is Tier.NOTIFY
    assert get_tier("session.update", {"updates": {"notes": "recap"}}) is Tier.NOTIFY
    # status has no carve-out -> stays GATED via the tool default.
    assert get_tier("session.update", {"updates": {"status": "active"}}) is Tier.GATED


def test_encounter_update_wildcard_participant() -> None:
    # Wildcard matches any participant id; hp above 0 -> NOTIFY.
    assert (
        get_tier("encounter.update", {"participant_updates": {"p1": {"hp_current": 8}}})
        is Tier.NOTIFY
    )
    assert (
        get_tier("encounter.update", {"participant_updates": {"zoe": {"hp_current": 4}}})
        is Tier.NOTIFY
    )
    # hp at/below 0 -> GATED, regardless of participant id.
    assert (
        get_tier("encounter.update", {"participant_updates": {"p1": {"hp_current": 0}}})
        is Tier.GATED
    )
    assert (
        get_tier("encounter.update", {"participant_updates": {"zoe": {"hp_current": -2}}})
        is Tier.GATED
    )
    # Other participant fields stay GATED via the tool default.
    assert (
        get_tier("encounter.update", {"participant_updates": {"p1": {"ac": 5}}})
        is Tier.GATED
    )
    assert (
        get_tier("encounter.update", {"participant_updates": {"p1": {"status": "down"}}})
        is Tier.GATED
    )


def test_identifier_only_falls_back_to_default() -> None:
    # An id leaf matches no carve-out -> default tier (GATED for update tools).
    assert get_tier("character.update", {"id": "char-1"}) is Tier.GATED
    assert get_tier("encounter.update", {"id": "enc-1"}) is Tier.GATED


def test_identifier_arg_does_not_gate() -> None:
    # The real identifier (character_id) is excluded from gating, so a call
    # carrying only a NOTIFY meaningful field resolves to NOTIFY, not GATED.
    assert (
        get_tier("character.update", {"character_id": "c1", "updates": {"hp_current": 10}})
        is Tier.NOTIFY
    )
    assert (
        get_tier("character.update", {"character_id": "c1", "updates": {"notes": "x"}})
        is Tier.NOTIFY
    )
    # Same for npc / session / encounter identifiers.
    assert get_tier("npc.update", {"npc_id": "n1", "updates": {"hp_current": 7}}) is Tier.NOTIFY
    assert (
        get_tier("session.update", {"session_id": "s1", "updates": {"title": "New"}})
        is Tier.NOTIFY
    )
    assert get_tier("encounter.update", {"encounter_id": "e1", "updates": {"status": "x"}}) is Tier.GATED


def test_mixed_consequential_and_notify_field_is_gated() -> None:
    # Regression: a NOTIFY field (non-lethal hp_current) must NOT mask a
    # consequential non-carved field (ac) that the spec requires to be GATED.
    assert (
        get_tier("character.update", {"character_id": "c1", "updates": {"hp_current": 10, "ac": 15}})
        is Tier.GATED
    )
    assert (
        get_tier("character.update", {"character_id": "c1", "updates": {"hp_current": 10, "hp_max": 12}})
        is Tier.GATED
    )
    # Same for encounter participant_updates (wildcard field).
    assert (
        get_tier(
            "encounter.update",
            {"encounter_id": "e1", "participant_updates": {"pc1": {"hp_current": 10, "ac": 15}}},
        )
        is Tier.GATED
    )


def test_max_tier_selection_across_args() -> None:
    # Two modified args, both NOTIFY -> result is NOTIFY.
    assert (
        get_tier("character.update", {"updates": {"hp_current": 10, "notes": "rested"}})
        is Tier.NOTIFY
    )
    # A gated threshold arg overrides a NOTIFY arg -> result is GATED.
    assert (
        get_tier("character.update", {"updates": {"hp_current": 0, "notes": "rested"}})
        is Tier.GATED
    )
    # Multiple participants, one lethal -> GATED wins.
    assert (
        get_tier(
            "encounter.update",
            {"participant_updates": {"p1": {"hp_current": 9}, "p2": {"hp_current": 0}}},
        )
        is Tier.GATED
    )


def test_standalone_registry_matches_contract() -> None:
    registry = _build_registry()
    assert registry.get_tier("character.update", {"updates": {"hp_current": 0}}) is Tier.GATED
    assert registry.get_tier("session.get", {}) is Tier.AUTO
    assert registry.get_tier("encounter.update", {"id": "e"}) is Tier.GATED


def test_harness_tiers_real_config() -> None:
    # The module-level HARNESS_TIERS is fully populated from the contract.
    assert HARNESS_TIERS.get_tier("character.update", {"updates": {"hp_current": 0}}) is Tier.GATED
    assert get_tier("character.update", {"updates": {"hp_current": 1}}) is Tier.NOTIFY
    assert get_tier("character.update", {"updates": {"hp_current": 1}}) is Tier.NOTIFY
    assert get_tier("session.update", {"updates": {"status": "active"}}) is Tier.GATED
    assert get_tier("encounter.update", {"participant_updates": {"p1": {"hp_current": 0}}}) is Tier.GATED
    assert get_tier("dice.roll", {"sides": 6}) is Tier.AUTO
    assert get_tier("world.get", {"id": "w"}) is Tier.AUTO


def test_helpers_unit() -> None:
    from backend.harness.tiers import (
        _carveout_for,
        _get_by_path,
        _iter_leaf_paths,
        _paths_match,
    )

    args = {"updates": {"hp_current": 5, "notes": "x"}, "id": "c"}
    paths = sorted(_iter_leaf_paths(args))
    assert paths == [
        ("id",),
        ("updates", "hp_current"),
        ("updates", "notes"),
    ]

    assert _get_by_path(args, ("updates", "hp_current")) == 5
    assert _get_by_path(args, ("updates", "missing")) is not None
    assert _get_by_path(args, ("updates", "missing")).__class__.__name__ == "object"

    assert _paths_match(("a", "*", "c"), ("a", "z", "c"))
    assert not _paths_match(("a", "*"), ("a", "z", "q"))
    assert not _paths_match(("a", "b"), ("a", "c"))

    registry = _build_registry()
    carveout = _carveout_for("encounter.update", ("participant_updates", "p9", "hp_current"), registry)
    assert carveout is not None
    assert carveout[0] is Tier.NOTIFY
