"""One stored military value per warship arrival, read by every later step."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

import pytest
from api.analytics.military_score_inference import solver
from api.analytics.military_score_inference.actions import ActionCatalog
from api.analytics.military_score_inference.arrival_assignment import (
    ArrivalAssignment,
    ArrivalRecord,
)
from api.analytics.military_score_inference.catalog_model import build_catalog_merge_plan
from api.analytics.military_score_inference.constraints import (
    solution_satisfies_exact_hard_equalities,
)
from api.analytics.military_score_inference.held_score_equivalent_relabel import (
    relabeled_solutions_for_widened_classes,
)
from api.analytics.military_score_inference.military_score_window import (
    ExactMilitaryScoreWindow,
    MilitaryScoreWindow,
    OvershootMilitaryScoreWindow,
)
from api.analytics.military_score_inference.military_totals import MilitaryTotals
from api.analytics.military_score_inference.models import (
    CandidateAction,
    InferenceObservation,
    InferenceProblem,
    InferenceSolution,
    InferenceSolutionAction,
    ShipBuildCombo,
)
from api.analytics.military_score_inference.ranked_solution_buffer import solution_signature
from api.analytics.military_score_inference.recorded_arrivals import RecordedArrivals
from api.analytics.military_score_inference.score_arithmetic import (
    catalog_explained_military_delta_2x,
    solution_military_score_arithmetic_payload,
)
from api.analytics.military_score_inference.ship_first_family import (
    non_torp_military_2x,
    tag_ship_first_near_solution,
)
from api.analytics.military_score_inference.ship_first_overshoot import (
    catalog_score_lookups,
    leftover_military_2x,
)
from api.analytics.military_score_inference.solver import (
    expand_structural_hits_to_top_k,
    solve_inference_problem,
)
from api.exceptions import InferenceSearchInvariantError

from tests.fixtures.military_score_inference import (
    _observation,
    interval_warship_arrival,
    recorded_warship_arrival,
)

_ARRIVAL_ID = "acquired:warship:from:3"
_TORP_ID = "ship_torps_loaded_6"
_OVERSHOOT = OvershootMilitaryScoreWindow(cap_2x=600)


def _recorded_action(**values_by_record: tuple[int, ...]) -> CandidateAction:
    return replace(recorded_warship_arrival(3, **values_by_record), upper_bound=1)


def _torp_action() -> CandidateAction:
    return CandidateAction(
        id=_TORP_ID, label="Load Mark 7 Photon", score_delta_2x=40, upper_bound=40
    )


def _combo(combo_id: str = "build", *, score_delta_2x: int = 600, weight: int = 0):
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
        upper_bound=1,
        probability_weight=weight,
    )


def _catalog(
    *actions: CandidateAction, combos: tuple[ShipBuildCombo, ...] = (_combo(),)
) -> ActionCatalog:
    return ActionCatalog(
        aggregate_actions=actions,
        ship_build_combos=combos,
        probability_buckets_by_action_id={},
    )


def _row(*, slack: int = 1) -> InferenceObservation:
    """A rise of 1000 over two warships: one build and one arrival."""
    return _observation(military_delta_2x=1000, warship_delta=2, military_partition_slack_2x=slack)


def _expand(
    catalog: ActionCatalog,
    window: MilitaryScoreWindow,
    *,
    torps: Sequence[int] = (0,),
    max_solutions: int = 20,
) -> list[InferenceSolution]:
    """Solutions of one hit per torpedo count, with the arrival and every build class."""
    problem = InferenceProblem(
        observation=_row(),
        aggregate_actions=catalog.aggregate_actions,
        ship_build_combos=catalog.ship_build_combos,
        military_score_window=window,
    )
    merged = build_catalog_merge_plan(catalog.ship_build_combos).unconstrained
    builds = dict.fromkeys(merged.members_by_merged_id, 1)
    return expand_structural_hits_to_top_k(
        problem,
        [({_ARRIVAL_ID: 1} | ({_TORP_ID: count} if count else {}), builds) for count in torps],
        merged,
        max_solutions=max_solutions,
    )


def _arrival(solution: InferenceSolution) -> ArrivalAssignment | None:
    return next(action.arrival for action in solution.actions if action.action_id == _ARRIVAL_ID)


def _arithmetic(
    solution: InferenceSolution, catalog: ActionCatalog, *, exact: bool
) -> tuple[dict[str, object], dict[str, object]]:
    lookups = catalog_score_lookups(catalog)
    payload = solution_military_score_arithmetic_payload(
        solution,
        _row(),
        dict(lookups.actions_by_id),
        dict(lookups.combos_by_id),
        assign_intervals_to_observed_slack=exact,
    )
    line = next(item for item in payload["lineItems"] if item.get("actionId") == _ARRIVAL_ID)
    return payload, line


def test_interval_arrival_in_overshoot_only_is_tagged_as_overshoot() -> None:
    catalog = _catalog(interval_warship_arrival(3, max_2x=1000))
    observation = _row()
    result = solve_inference_problem(
        InferenceProblem(
            observation=observation,
            aggregate_actions=catalog.aggregate_actions,
            ship_build_combos=catalog.ship_build_combos,
            military_score_window=_OVERSHOOT,
        )
    )
    lookups = catalog_score_lookups(catalog)
    solution = next(
        solution
        for solution in result.solutions
        if any(action.action_id == _ARRIVAL_ID for action in solution.actions)
    )

    tagged = tag_ship_first_near_solution(solution, observation, lookups)

    assert tagged.ship_first_family == "mine_overshoot"
    # The lowest total above the slack is the closest one the window allows.
    assert leftover_military_2x(tagged, observation, lookups) == 2


def test_overshoot_assigns_the_record_whose_total_is_closest_above_the_rise() -> None:
    catalog = _catalog(_recorded_action(small=(380,), large=(500,)))
    (solution,) = _expand(catalog, _OVERSHOOT)

    assert _arrival(solution) == ArrivalAssignment(
        total_2x=500, records=(ArrivalRecord(record_id="large", total_2x=500),)
    )
    assert leftover_military_2x(solution, _row(), catalog_score_lookups(catalog)) == 100
    payload, line = _arithmetic(solution, catalog, exact=False)
    assert payload["explainedMilitaryDelta2x"] == 1100
    assert payload["matchesObserved"] is False
    assert line["scoreDelta2xSubtotal"] == 500
    assert "scoreDelta2xSubtotalMin" not in line


def test_torpedoes_beside_a_recorded_arrival_are_left_out_of_its_ship_score() -> None:
    catalog = _catalog(_recorded_action(ship=(380,)), _torp_action())
    lookups = catalog_score_lookups(catalog)
    (solution,) = _expand(catalog, _OVERSHOOT, torps=(2,))

    assert leftover_military_2x(solution, _row(), lookups) == 60
    assert non_torp_military_2x(solution, lookups) == 980
    tagged = tag_ship_first_near_solution(solution, _row(), lookups)
    assert tagged.ship_first_family == "ammo_top_up"


def test_exact_check_reads_the_stored_total_not_the_records_range() -> None:
    catalog = _catalog(_recorded_action(small=(380,), large=(500,)))
    (overshoot,) = _expand(catalog, _OVERSHOOT)
    assert solution_satisfies_exact_hard_equalities(overshoot, _row(), catalog) is False

    exact_catalog = _catalog(_recorded_action(fits=(400,), large=(500,)))
    (exact,) = _expand(exact_catalog, ExactMilitaryScoreWindow())
    assert solution_satisfies_exact_hard_equalities(exact, _row(), exact_catalog) is True
    payload, line = _arithmetic(exact, exact_catalog, exact=True)
    assert payload["matchesObserved"] is True
    assert line["scoreDelta2xSubtotal"] == 400


def test_solutions_with_the_same_arrival_share_the_work_on_its_records(monkeypatch) -> None:
    counts: list[int] = []
    totals_with_each_record = RecordedArrivals.totals_with_each_record

    def counted(recorded: RecordedArrivals, count: int) -> tuple[MilitaryTotals, ...]:
        counts.append(count)
        return totals_with_each_record(recorded, count)

    monkeypatch.setattr(RecordedArrivals, "totals_with_each_record", counted)
    catalog = _catalog(_recorded_action(ship=(500,)), _torp_action())
    solutions = _expand(catalog, _OVERSHOOT, torps=(0, 1, 2))

    assert len(solutions) == 3
    assert {_arrival(solution).total_2x for solution in solutions} == {500}
    assert counts == [1]


def test_exact_interval_arrival_keeps_its_minimum_and_maximum() -> None:
    catalog = _catalog(interval_warship_arrival(3, max_2x=1000))
    (solution,) = _expand(catalog, ExactMilitaryScoreWindow())

    assert _arrival(solution) == ArrivalAssignment(total_2x=400, records=())
    payload, line = _arithmetic(solution, catalog, exact=True)
    assert payload["explainedMilitaryDelta2x"] == 1000
    assert line["scoreDelta2xSubtotal"] == 400
    assert line["scoreDelta2xSubtotalMin"] == 399
    assert line["scoreDelta2xSubtotalMax"] == 401


def test_two_interval_arrivals_show_their_stored_split() -> None:
    first = interval_warship_arrival(3, max_2x=1000)
    second = replace(first, id="acquired:warship:from:4", counterparty_player_id=4)
    catalog = _catalog(first, second)
    solution = InferenceSolution(
        objective_value=0,
        actions=tuple(
            InferenceSolutionAction(
                action_id=action.id,
                label=action.label,
                count=1,
                counterparty_player_id=action.counterparty_player_id,
                arrival=ArrivalAssignment(total_2x=total_2x, records=()),
            )
            for action, total_2x in ((first, 250), (second, 750))
        ),
    )
    lookups = catalog_score_lookups(catalog)

    assert (
        catalog_explained_military_delta_2x(solution, lookups.actions_by_id, lookups.combos_by_id)
        == 1000
    )
    payload, _line = _arithmetic(solution, catalog, exact=True)
    assert [item["scoreDelta2xSubtotal"] for item in payload["lineItems"]] == [250, 750]


def test_only_warship_arrivals_carry_an_assignment() -> None:
    catalog = _catalog(_recorded_action(ship=(380,)), _torp_action())
    (solution,) = _expand(catalog, _OVERSHOOT, torps=(2,))
    assert {action.action_id: action.arrival is not None for action in solution.actions} == {
        _ARRIVAL_ID: True,
        _TORP_ID: False,
    }


def test_arrivals_are_assigned_once_for_each_structural_hit(monkeypatch) -> None:
    calls: list[int] = []
    assign = solver.assign_arrivals

    def counted(arrivals, **kwargs):
        calls.append(len(arrivals))
        return assign(arrivals, **kwargs)

    monkeypatch.setattr(solver, "assign_arrivals", counted)
    catalog = _catalog(
        _recorded_action(ship=(400,)), combos=(_combo("a", weight=-1), _combo("b", weight=-2))
    )
    solutions = _expand(catalog, ExactMilitaryScoreWindow())
    assert len(solutions) == 2
    assert calls == [1]


def test_a_hit_whose_arrival_fits_no_record_is_an_invariant_error() -> None:
    with pytest.raises(InferenceSearchInvariantError, match=_ARRIVAL_ID):
        _expand(_catalog(_recorded_action(ship=(380,))), ExactMilitaryScoreWindow())


def test_relabelling_a_held_solution_keeps_its_assignment() -> None:
    arrival = _recorded_action(fits=(400,), other=(500,))
    held_combo = _combo("held", weight=-500)
    better_combo = _combo("better", weight=-10)
    (held,) = _expand(_catalog(arrival, combos=(held_combo,)), ExactMilitaryScoreWindow())

    relabeled = relabeled_solutions_for_widened_classes(
        [held],
        _catalog(arrival, combos=(held_combo, better_combo)),
        _row(),
        added_combo_ids=frozenset({better_combo.combo_id}),
        overshoot_signatures=frozenset(),
        race_id=1,
        max_solutions=20,
    )

    assert {solution.ship_builds[0].combo_id for solution in relabeled} == {"held", "better"}
    assert _arrival(held) is not None
    assert all(_arrival(solution) == _arrival(held) for solution in relabeled)


def test_solution_identity_ignores_the_assignment() -> None:
    (solution,) = _expand(
        _catalog(_recorded_action(a=(400,), b=(400,))), ExactMilitaryScoreWindow()
    )
    unassigned = replace(
        solution, actions=tuple(replace(action, arrival=None) for action in solution.actions)
    )
    assert solution_signature(solution) == solution_signature(unassigned)
