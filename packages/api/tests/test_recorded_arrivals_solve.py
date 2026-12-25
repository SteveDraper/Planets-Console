"""The solver gives a recorded arrival exactly the totals its records allow."""

from __future__ import annotations

from dataclasses import replace
from itertools import product

import pytest
from api.analytics.military_score_inference import constraints
from api.analytics.military_score_inference.catalog_model import (
    ComboPins,
    build_catalog_merge_plan,
)
from api.analytics.military_score_inference.constraints import FIGHTERS_SHIP_TO_STARBASE_ID
from api.analytics.military_score_inference.military_score_window import (
    ExactMilitaryScoreWindow,
    MilitaryScoreWindow,
    OvershootMilitaryScoreWindow,
)
from api.analytics.military_score_inference.models import (
    CandidateAction,
    InferenceProblem,
    InferenceSolution,
    ShipBuildCombo,
)
from api.analytics.military_score_inference.pinned_seed_screen import (
    negative_band_upper_bound_is_unreachable,
    pinned_counts_cannot_explain,
)
from api.analytics.military_score_inference.solver import solve_inference_problem
from ortools.sat.python import cp_model

from tests.fixtures.military_score_inference import _observation, recorded_warship_arrival


def _solve(
    *actions: CandidateAction,
    military_delta_2x: int,
    warship_delta: int,
    window: MilitaryScoreWindow | None = None,
) -> tuple[InferenceSolution, ...]:
    return solve_inference_problem(
        InferenceProblem(
            observation=_observation(
                military_delta_2x=military_delta_2x, warship_delta=warship_delta
            ),
            aggregate_actions=actions,
            military_score_window=window or ExactMilitaryScoreWindow(),
        )
    ).solutions


def _counts(solution: InferenceSolution) -> dict[str, int]:
    return {action.action_id: action.count for action in solution.actions}


def _stored_totals(solution: InferenceSolution) -> list[int]:
    return [action.arrival.total_2x for action in solution.actions if action.arrival is not None]


# The transfer catalog scores an arrival by the donor's public change, which can be
# zero or negative. Recorded values replace that score.
@pytest.mark.parametrize("public_score_2x", [0, -7, 7])
def test_solved_totals_are_the_totals_of_that_many_records(public_score_2x: int) -> None:
    arrival = replace(
        recorded_warship_arrival(3, a=(3, 5), b=(4,), c=(9, 12)),
        score_delta_2x=public_score_2x,
        upper_bound=2,
    )
    solved = {
        count: {
            total
            for total in range(-8, 28)
            if _solve(arrival, military_delta_2x=total, warship_delta=count)
        }
        for count in range(4)
    }
    assert solved == {
        0: {0},
        1: {3, 4, 5, 9, 12},
        2: {7, 9, 12, 13, 14, 15, 16, 17},
        3: set(),
    }


def test_the_contribution_starts_from_the_totals_some_count_allows() -> None:
    arrival = replace(recorded_warship_arrival(3, a=(3, 5), b=(4,), c=(900,)), upper_bound=2)
    model = cp_model.CpModel()
    contribution = constraints._recorded_military_contribution(
        model, arrival, model.new_int_var(0, 2, "count")
    )

    domain = list(contribution.proto.domain)
    allowed = {
        total
        for lowest, highest in zip(domain[::2], domain[1::2], strict=True)
        for total in range(lowest, highest + 1)
    }
    assert allowed == {0, 3, 4, 5, 7, 9, 900, 903, 904, 905}


def test_more_arrivals_than_priced_records_have_no_solution() -> None:
    arrival = recorded_warship_arrival(3, a=(100,), b=(200,))

    assert _solve(arrival, military_delta_2x=300, warship_delta=2)
    assert not _solve(arrival, military_delta_2x=400, warship_delta=3)
    assert not _solve(arrival, military_delta_2x=300, warship_delta=3)


def test_two_recorded_donors_split_the_arrivals_every_way_that_fits() -> None:
    first = recorded_warship_arrival(3, a=(10,), b=(20, 25))
    second = recorded_warship_arrival(4, c=(10, 15), d=(30,))
    for total, count in product(range(5, 60, 5), (1, 2)):
        expected = {
            (taken, count - taken)
            for taken in range(count + 1)
            if total in first.totals_2x(taken).plus(second.totals_2x(count - taken))
        }
        solutions = _solve(first, second, military_delta_2x=total, warship_delta=count)

        assert {
            (_counts(solution).get(first.id, 0), _counts(solution).get(second.id, 0))
            for solution in solutions
        } == expected
        assert len(solutions) == len(expected)
        assert all(sum(_stored_totals(solution)) == total for solution in solutions)


def test_an_arrival_can_be_worth_more_than_the_rise() -> None:
    arrival = recorded_warship_arrival(3, ship=(380,))
    to_starbase = CandidateAction(
        id=FIGHTERS_SHIP_TO_STARBASE_ID,
        label="Fighters ship to starbase",
        score_delta_2x=-10,
        upper_bound=50,
    )

    assert not _solve(arrival, military_delta_2x=330, warship_delta=1)
    (overshoot,) = _solve(
        arrival,
        military_delta_2x=330,
        warship_delta=1,
        window=OvershootMilitaryScoreWindow(cap_2x=60),
    )
    assert _stored_totals(overshoot) == [380]
    (moved,) = _solve(arrival, to_starbase, military_delta_2x=-20, warship_delta=1)
    assert _counts(moved) == {arrival.id: 1, to_starbase.id: 40}
    assert _stored_totals(moved) == [380]


def _warship(combo_id: str, score_delta_2x: int) -> ShipBuildCombo:
    return ShipBuildCombo(
        combo_id=combo_id,
        hull_id=24,
        engine_id=1,
        beam_id=None,
        torp_id=None,
        beam_count=0,
        launcher_count=0,
        labels=(combo_id,),
        score_delta_2x=score_delta_2x,
        warship_delta=1,
        upper_bound=2,
    )


def test_seed_screen_rejects_only_pins_no_recorded_total_can_finish() -> None:
    arrival = replace(
        recorded_warship_arrival(3, a=(30, 45), b=(60,), c=(90,)),
        score_delta_2x=-7,
        upper_bound=2,
    )
    plan = build_catalog_merge_plan((_warship("seed", 100),))
    pins = ComboPins({"seed": 1}, 0)

    def is_rejected(military_delta_2x: int, warship_delta: int) -> bool:
        return pinned_counts_cannot_explain(
            plan,
            _observation(military_delta_2x=military_delta_2x, warship_delta=warship_delta),
            (arrival,),
            pins,
        )

    for count in range(3):
        totals = arrival.totals_2x(count)
        for arrived in range(totals.lowest, totals.highest + 1):
            if arrived in totals:
                assert not is_rejected(100 + arrived, 1 + count)
    # The two costliest records add 150; nothing takes the row below the build alone.
    assert is_rejected(251, 3)
    assert is_rejected(99, 2)
    assert is_rejected(190, 4)


def test_a_recorded_arrival_does_not_make_a_negative_ceiling_reachable() -> None:
    arrival = replace(recorded_warship_arrival(3, ship=(380,)), score_delta_2x=-20)
    loss = CandidateAction(
        id="ship_departure:warship:point:400",
        label="Lost warship",
        score_delta_2x=-400,
        warship_delta=-1,
        upper_bound=1,
    )
    observation = _observation(military_delta_2x=-20, warship_delta=0)

    assert negative_band_upper_bound_is_unreachable(observation, (arrival,))
    # The arrival replaces the lost ship, so the loss can be taken.
    assert negative_band_upper_bound_is_unreachable(observation, (loss,))
    assert not negative_band_upper_bound_is_unreachable(observation, (arrival, loss))
