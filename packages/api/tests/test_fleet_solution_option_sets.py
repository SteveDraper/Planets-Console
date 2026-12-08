"""Tests for turning ranked inference solutions into per-slot fleet option sets."""

from __future__ import annotations

import pytest
from api.analytics.fleet.solution_option_sets import (
    RankedShipBuilds,
    fleet_build_option_set_from_inference_ship_build,
    option_sets_by_slot,
)
from api.analytics.fleet.types import FleetBuildOptionSet
from api.analytics.military_score_inference.models import InferenceSolutionShipBuild
from api.analytics.military_score_inference.ship_build_combos import (
    GENERIC_FREIGHTER_COMBO_ID,
)
from api.concepts.hulls import (
    GENERIC_FREIGHTER_SENTINEL_HULL_ID,
    UNKNOWN_MILITARY_SHIP_SENTINEL_HULL_ID,
)


def _solution(rank_weight: int, *builds: tuple[str, int]) -> RankedShipBuilds:
    return RankedShipBuilds(
        rank_weight=rank_weight,
        ship_builds=tuple(
            InferenceSolutionShipBuild(combo_id=combo_id, label=combo_id, count=count)
            for combo_id, count in builds
        ),
    )


def _combos_and_weights(
    slots: list[tuple[FleetBuildOptionSet, ...]],
) -> list[list[tuple[str | None, int]]]:
    return [
        [(option_set.combo_id, option_set.solution_rank_weight) for option_set in slot]
        for slot in slots
    ]


@pytest.mark.parametrize(
    ("solutions", "slot_count", "expected"),
    [
        pytest.param(
            [_solution(5, ("a", 1), ("b", 1)), _solution(9, ("c", 1), ("d", 1))],
            2,
            [[("c", 9), ("a", 5)], [("d", 9), ("b", 5)]],
            id="several slots, best solution first",
        ),
        pytest.param(
            [_solution(9, ("a", 2), ("b", 1))],
            3,
            [[("a", 9)], [("a", 9)], [("b", 9)]],
            id="count above one fills consecutive slots",
        ),
        pytest.param(
            [_solution(3, ("a", 1)), _solution(5, ("b", 1)), _solution(9, ("a", 1))],
            1,
            [[("a", 9), ("b", 5)]],
            id="repeated combo keeps its best weight",
        ),
        pytest.param(
            [_solution(5, ("b", 1)), _solution(5, ("a", 1)), _solution(5, ("b", 1))],
            1,
            [[("b", 5), ("a", 5)]],
            id="ties keep input order",
        ),
        pytest.param(
            [_solution(9, ("a", 1)), _solution(5, ("b", 2))],
            3,
            [[("a", 9), ("b", 5)], [("b", 5)], []],
            id="short solutions leave later slots to others or empty",
        ),
        pytest.param([_solution(9, ("a", 3))], 1, [[("a", 9)]], id="extra ships are dropped"),
        pytest.param([], 2, [[], []], id="no solutions"),
    ],
)
def test_option_sets_by_slot(
    solutions: list[RankedShipBuilds],
    slot_count: int,
    expected: list[list[tuple[str, int]]],
) -> None:
    slots = option_sets_by_slot(solutions, ship_class="warship", slot_count=slot_count)
    assert _combos_and_weights(slots) == expected


def test_option_sets_by_slot_numbers_each_ship_class_separately() -> None:
    solutions = [_solution(9, (GENERIC_FREIGHTER_COMBO_ID, 1), ("a", 1))]

    warships = option_sets_by_slot(solutions, ship_class="warship", slot_count=1)
    freighters = option_sets_by_slot(solutions, ship_class="freighter", slot_count=1)

    assert _combos_and_weights(warships) == [[("a", 9)]]
    assert _combos_and_weights(freighters) == [[(GENERIC_FREIGHTER_COMBO_ID, 9)]]


def test_option_sets_by_slot_tells_builds_without_a_combo_id_apart_by_label() -> None:
    solution_builds = [
        InferenceSolutionShipBuild(combo_id="", label=label, count=1)
        for label in ("First", "Second", "First")
    ]
    solutions = [RankedShipBuilds(rank_weight=1, ship_builds=(build,)) for build in solution_builds]

    [slot] = option_sets_by_slot(solutions, ship_class="warship", slot_count=1)

    assert [(option_set.combo_id, option_set.label) for option_set in slot] == [
        (None, "First"),
        (None, "Second"),
    ]


@pytest.mark.parametrize(
    ("hull_id", "expected_hull_id"),
    [
        (UNKNOWN_MILITARY_SHIP_SENTINEL_HULL_ID, UNKNOWN_MILITARY_SHIP_SENTINEL_HULL_ID),
        (GENERIC_FREIGHTER_SENTINEL_HULL_ID, GENERIC_FREIGHTER_SENTINEL_HULL_ID),
        (13, 13),
        (-2, None),
        (None, None),
    ],
)
def test_fleet_build_option_set_from_inference_preserves_hull_sentinels(
    hull_id: int | None,
    expected_hull_id: int | None,
) -> None:
    option_set = fleet_build_option_set_from_inference_ship_build(
        InferenceSolutionShipBuild(
            combo_id="combo_mapped",
            label="Mapped hull",
            count=1,
            hull_id=hull_id,
            engine_id=1,
        ),
        solution_rank_weight=1,
    )
    assert option_set.hull_id == expected_hull_id
