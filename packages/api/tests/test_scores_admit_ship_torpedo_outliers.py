"""Opt-in guards for ``admit_ship_torpedoes`` on stored rows with large searches.

Skipped unless ``SCORES_OUTLIER_REPRO=1``. How to run, and the storage root,
live in ``tests.scores_outlier_repro_harness``.
"""

from __future__ import annotations

from pathlib import Path

from tests.scores_outlier_repro_harness import (
    DIAGNOSTIC_LOADED_WALL_SECONDS,
    LARGE_GAME_ID,
    LARGE_GAME_PERSPECTIVE,
    OUTLIER_TIER_ID,
    OUTLIER_TIER_INDEX,
    TURN3_PLAYER10_LOADED_WALL_SECONDS,
    TURN10_PLAYER4_ADMIT_COMBO_COUNT,
    TURN10_PLAYER4_ADMIT_LOADED_WALL_SECONDS,
    TURN15_PLAYER28_ADMIT_LOADED_WALL_SECONDS,
    format_outlier_report,
    open_outlier_repro_storage,
    reproduce_admit_ship_outlier,
)


def test_turn10_player46_admit_ship_torpedoes_fills_solution_cap_on_large_catalog(
    outlier_repro_storage: Path,
) -> None:
    """A catalog of about 38k ship combos fills the solution cap well within the step's effort."""
    with open_outlier_repro_storage(outlier_repro_storage, game_id=LARGE_GAME_ID) as storage:
        report = reproduce_admit_ship_outlier(
            storage,
            game_id=LARGE_GAME_ID,
            perspective=LARGE_GAME_PERSPECTIVE,
            turn_number=10,
            player_id=46,
            through_tier_index=OUTLIER_TIER_INDEX,
        )

    rendered = format_outlier_report(
        report,
        diagnostic_loaded_wall_seconds=DIAGNOSTIC_LOADED_WALL_SECONDS,
    )
    print(rendered)
    admit = report.tier(OUTLIER_TIER_INDEX)
    assert admit is not None, f"ladder stopped before tier 4\n{rendered}"
    assert admit.tier_id == OUTLIER_TIER_ID, rendered
    assert 30_000 <= admit.combo_count <= 50_000, rendered
    assert admit.stopped_reason == "max_solutions", rendered
    assert admit.structural_hits == 20, rendered
    assert admit.deterministic_time < 0.5, rendered


def test_turn3_player10_admit_ship_torpedoes_ends_on_near_miss_search(
    outlier_repro_storage: Path,
) -> None:
    """The step's exact search is infeasible, so a near-miss search collects seeds.

    The reported stop and hits are those of the near-miss search, which
    enumerates its whole near-best band below its cap of 5 seeds. The row is
    outside the ship-first regime, so the ladder continues past the step even
    though it already holds a full list.
    """
    with open_outlier_repro_storage(outlier_repro_storage, game_id=LARGE_GAME_ID) as storage:
        report = reproduce_admit_ship_outlier(
            storage,
            game_id=LARGE_GAME_ID,
            perspective=LARGE_GAME_PERSPECTIVE,
            turn_number=3,
            player_id=10,
            through_tier_index=OUTLIER_TIER_INDEX,
        )

    rendered = format_outlier_report(
        report,
        diagnostic_loaded_wall_seconds=TURN3_PLAYER10_LOADED_WALL_SECONDS,
    )
    print(rendered)
    admit = report.tier(OUTLIER_TIER_INDEX)
    assert admit is not None, f"ladder stopped before tier 4\n{rendered}"
    assert admit.tier_id == OUTLIER_TIER_ID, rendered
    assert admit.combo_count >= 10_000, rendered
    assert admit.outcome == "continue", rendered
    assert admit.stopped_reason == "near_best_band_exhausted", rendered
    assert admit.structural_hits == 4, rendered
    assert len(report.solution_action_ids) == 20, rendered
    assert report.tier_effort(OUTLIER_TIER_INDEX) < 0.5, rendered
    admit_solves = report.tier_solves(OUTLIER_TIER_INDEX)
    assert len(admit_solves) >= 5, rendered
    # The exact maximize, then the near-miss maximize and its band.
    assert [sample.status for sample in admit_solves[-3:]] == [
        "INFEASIBLE",
        "OPTIMAL",
        "OPTIMAL",
    ], rendered


def test_turn15_player28_admit_ship_torpedoes_fills_solution_cap_near_effort_limit(
    outlier_repro_storage: Path,
) -> None:
    """A search over 57,780 ship combos that needs about the step's whole 1.0 allowance.

    It fills its list whether it finishes or the limit stops it, and the
    ship-first prefix ends the ladder with those solutions.
    """
    with open_outlier_repro_storage(outlier_repro_storage, game_id=LARGE_GAME_ID) as storage:
        report = reproduce_admit_ship_outlier(
            storage,
            game_id=LARGE_GAME_ID,
            perspective=LARGE_GAME_PERSPECTIVE,
            turn_number=15,
            player_id=28,
            through_tier_index=OUTLIER_TIER_INDEX,
        )

    rendered = format_outlier_report(
        report,
        diagnostic_loaded_wall_seconds=TURN15_PLAYER28_ADMIT_LOADED_WALL_SECONDS,
    )
    print(rendered)
    admit = report.tier(OUTLIER_TIER_INDEX)
    assert admit is not None, f"ladder stopped before tier 4\n{rendered}"
    assert admit.tier_id == OUTLIER_TIER_ID, rendered
    assert admit.combo_count == 57_780, rendered
    assert admit.stopped_reason in ("max_solutions", "time_budget"), rendered
    assert 0.9 <= admit.deterministic_time <= 1.1, rendered
    assert admit.structural_hits == 20, rendered
    assert admit.outcome == "persist", rendered


def test_turn10_player4_admit_ship_torpedoes_fills_solution_cap_after_fitting_filter(
    outlier_repro_storage: Path,
) -> None:
    """A catalog of 13,365 ship combos fills the solution cap within the effort.

    Only fittings that can reach the military window enter the model, which
    keeps presolve from spending the step's allowance.
    """
    with open_outlier_repro_storage(outlier_repro_storage, game_id=LARGE_GAME_ID) as storage:
        report = reproduce_admit_ship_outlier(
            storage,
            game_id=LARGE_GAME_ID,
            perspective=LARGE_GAME_PERSPECTIVE,
            turn_number=10,
            player_id=4,
            through_tier_index=OUTLIER_TIER_INDEX,
        )

    rendered = format_outlier_report(
        report,
        diagnostic_loaded_wall_seconds=TURN10_PLAYER4_ADMIT_LOADED_WALL_SECONDS,
    )
    print(rendered)
    admit = report.tier(OUTLIER_TIER_INDEX)
    assert admit is not None, f"ladder stopped before tier 4\n{rendered}"
    assert admit.tier_id == OUTLIER_TIER_ID, rendered
    assert admit.combo_count == TURN10_PLAYER4_ADMIT_COMBO_COUNT, rendered
    assert admit.stopped_reason == "max_solutions", rendered
    assert admit.structural_hits == 20, rendered
    assert admit.deterministic_time < 0.5, rendered


def test_game691384_turn18_player3_admit_ship_torpedoes_holds_solutions(
    outlier_repro_storage: Path,
) -> None:
    """A row whose torpedo loads span most of its rise fills its list within the step's effort.

    The step proves its best objective and enumerates the band without reaching
    its limit, so the ship-first prefix ends the ladder with solutions held.
    """
    game_id = 691384
    with open_outlier_repro_storage(outlier_repro_storage, game_id=game_id) as storage:
        report = reproduce_admit_ship_outlier(
            storage,
            game_id=game_id,
            perspective=5,
            turn_number=18,
            player_id=3,
            through_tier_index=OUTLIER_TIER_INDEX,
        )

    rendered = format_outlier_report(report)
    print(rendered)
    admit = report.tier(OUTLIER_TIER_INDEX)
    assert admit is not None, f"ladder stopped before tier 4\n{rendered}"
    assert admit.tier_id == OUTLIER_TIER_ID, rendered
    assert not any(tier.time_limited for tier in report.tiers), rendered
    assert admit.outcome == "persist", rendered
    assert report.solution_action_ids, rendered
