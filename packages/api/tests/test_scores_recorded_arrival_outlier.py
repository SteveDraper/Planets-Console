"""Opt-in reproductions of rows whose arrivals come from donors with recorded ships.

Skipped unless ``SCORES_OUTLIER_REPRO=1``. How to run, and the storage root,
live in ``tests.scores_outlier_repro_harness``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.scores_outlier_repro_harness import (
    format_outlier_report,
    open_outlier_repro_storage,
    reproduce_admit_ship_outlier,
)

EARLY_GAME_BANDS_TIER_INDEX = 0
# Deterministic time the stream budget allows this row's first step.
EARLY_GAME_BANDS_EFFORT_LIMIT = 0.339
ALL_TIERS = 99


def test_game691384_turn18_player2_early_game_bands_names_every_arrival(
    outlier_repro_storage: Path,
) -> None:
    """The first step alone finds solutions, and each one names the donor's ship.

    The row built one warship and acquired another from player 9. The ladder stops
    after ``early_game_bands``, so every held solution comes from that step.
    """
    game_id = 691384
    with open_outlier_repro_storage(outlier_repro_storage, game_id=game_id) as storage:
        report = reproduce_admit_ship_outlier(
            storage,
            game_id=game_id,
            perspective=5,
            turn_number=18,
            player_id=2,
            through_tier_index=EARLY_GAME_BANDS_TIER_INDEX,
            load_counterparty_fleets=True,
        )

    rendered = format_outlier_report(report)
    print(rendered)
    (step,) = report.tiers
    assert step.tier_id == "early_game_bands", rendered
    assert not step.time_limited, rendered
    assert report.tier_effort(EARLY_GAME_BANDS_TIER_INDEX) < EARLY_GAME_BANDS_EFFORT_LIMIT, rendered
    assert report.solution_action_ids, rendered
    for action_ids, arrivals in zip(
        report.solution_action_ids, report.solution_arrivals, strict=True
    ):
        assert "acquired:warship:from:9" in action_ids, rendered
        (arrival,) = arrivals
        assert arrival.records, rendered


@pytest.mark.parametrize(
    ("turn_number", "player_id", "offers_recorded_ships"),
    [
        pytest.param(19, 55, True, id="one-arrival"),
        pytest.param(9, 54, True, id="two-arrivals"),
        pytest.param(41, 26, False, id="five-arrivals"),
    ],
)
def test_game673864_rows_with_recorded_donors_have_solutions(
    outlier_repro_storage: Path, turn_number: int, player_id: int, offers_recorded_ships: bool
) -> None:
    """Rows whose recorded ships leave many possible totals are solved within the budget.

    The solver must not spend it on the totals no arrival can have, and a row with too
    many arrivals must not offer the recorded ships.
    """
    game_id = 673864
    with open_outlier_repro_storage(outlier_repro_storage, game_id=game_id) as storage:
        report = reproduce_admit_ship_outlier(
            storage,
            game_id=game_id,
            perspective=1,
            turn_number=turn_number,
            player_id=player_id,
            through_tier_index=ALL_TIERS,
            load_counterparty_fleets=True,
        )

    rendered = format_outlier_report(report)
    print(rendered)
    assert report.solution_action_ids, rendered
    names_a_ship = any(
        arrival.records for arrivals in report.solution_arrivals for arrival in arrivals
    )
    assert names_a_ship is offers_recorded_ships, rendered
