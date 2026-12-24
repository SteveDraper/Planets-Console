"""Opt-in guard for a late-window ladder that runs through full_components.

Skipped unless ``SCORES_OUTLIER_REPRO=1``. How to run, and the storage root,
live in ``tests.scores_outlier_repro_harness``.
"""

from __future__ import annotations

from pathlib import Path

from tests.scores_outlier_repro_harness import (
    LARGE_GAME_ID,
    LARGE_GAME_PERSPECTIVE,
    OUTLIER_TIER_ID,
    OUTLIER_TIER_INDEX,
    TURN10_PLAYER51_ADMIT_LOADED_WALL_SECONDS,
    TURN10_PLAYER51_THROUGH_TIER_INDEX,
    format_outlier_report,
    open_outlier_repro_storage,
    reproduce_admit_ship_outlier,
)


def test_turn10_player51_ladder_ends_when_full_components_adds_nothing(
    outlier_repro_storage: Path,
) -> None:
    """A row outside the ship-first regime runs past the torpedo step.

    ``modest_planet_defense`` fills the solution cap and the ladder still
    continues. ``full_components`` adds no combos, no actions, and no held
    solutions, which ends the row early.
    """
    with open_outlier_repro_storage(outlier_repro_storage, game_id=LARGE_GAME_ID) as storage:
        report = reproduce_admit_ship_outlier(
            storage,
            game_id=LARGE_GAME_ID,
            perspective=LARGE_GAME_PERSPECTIVE,
            turn_number=10,
            player_id=51,
            through_tier_index=TURN10_PLAYER51_THROUGH_TIER_INDEX,
        )

    rendered = format_outlier_report(
        report,
        diagnostic_loaded_wall_seconds=TURN10_PLAYER51_ADMIT_LOADED_WALL_SECONDS,
    )
    print(rendered)
    admit = report.tier(OUTLIER_TIER_INDEX)
    assert admit is not None, f"ladder stopped before tier 4\n{rendered}"
    assert admit.tier_id == OUTLIER_TIER_ID, rendered
    assert admit.combo_count >= 10_000, rendered
    assert admit.stopped_reason == "near_best_band_exhausted", rendered
    assert admit.structural_hits == 11, rendered
    assert report.tier_effort(OUTLIER_TIER_INDEX) < 0.5, rendered
    modest = report.tier(TURN10_PLAYER51_THROUGH_TIER_INDEX - 1)
    assert modest is not None, f"ladder stopped before tier 5\n{rendered}"
    assert modest.tier_id == "modest_planet_defense", rendered
    assert modest.stopped_reason == "max_solutions", rendered
    assert modest.outcome == "continue", rendered
    full_components = report.tier(TURN10_PLAYER51_THROUGH_TIER_INDEX)
    assert full_components is not None, f"ladder stopped before tier 6\n{rendered}"
    assert full_components.tier_id == "full_components", rendered
    assert full_components.combo_count == modest.combo_count, rendered
    assert full_components.stopped_reason == "max_solutions", rendered
    assert full_components.structural_hits == 20, rendered
    assert report.tier_effort(TURN10_PLAYER51_THROUGH_TIER_INDEX) < 0.9, rendered
    assert full_components.outcome == "persist", rendered
