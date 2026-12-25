"""An incoming warship is named by the donor's recorded values, without a solve."""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import replace

import pytest
from api.analytics.fleet.types import CounterpartyFleet
from api.analytics.military_score_inference.actions import (
    ActionCatalog,
    build_action_catalog_from_turn,
)
from api.analytics.military_score_inference.arrival_assignment import (
    ArrivalAssignment,
    ArrivalRecord,
)
from api.analytics.military_score_inference.incoming_warship_floor import (
    INCOMING_WARSHIP_FLOOR_STOP_REASON,
    fitting_incoming_warship_transfers,
)
from api.analytics.military_score_inference.incoming_warship_floor_step import (
    consider_incoming_warship_floor,
    incoming_warship_floor_diagnostics,
)
from api.analytics.military_score_inference.inference_api_payload import (
    inference_result_to_api_payload,
)
from api.analytics.military_score_inference.models import (
    CandidateAction,
    InferenceProblem,
    InferenceSolution,
    ShipBuildCombo,
)
from api.analytics.military_score_inference.policy_ladder import finalize_policy_ladder_result
from api.analytics.military_score_inference.policy_ladder_state import PolicyLadderState
from api.analytics.military_score_inference.policy_ladder_tier_finish import (
    TierStepFinishMode,
    close_tier_without_solve,
    finish_tier_step,
)
from api.analytics.military_score_inference.policy_ladder_tier_step import (
    run_policy_ladder_tier_step,
)
from api.analytics.military_score_inference.ranked_solution_buffer import solution_signature
from api.analytics.military_score_inference.ship_first_overshoot import (
    ShipFirstOvershootPlan,
    catalog_score_lookups,
)
from api.analytics.military_score_inference.solver import STATUS_MINE_SCORE_RESIDUAL
from api.analytics.military_score_inference.tier_policy import resolve_tier_policies

from tests.fixtures.military_sat_admission import donor_score, turn_with_peers
from tests.fixtures.military_score_inference import _observation, recorded_warship_arrival
from tests.fixtures.ship_transfer_families import (
    known_spec_warship_military_2x,
    known_spec_warship_record,
)

_RISE_2X = 2000
_CAP_2X = 24


def _interval_arrival(player_id: int) -> CandidateAction:
    return replace(
        recorded_warship_arrival(player_id, ship=(1900,)),
        recorded_arrivals=None,
        score_delta_2x_min=0,
        score_delta_2x_max=_RISE_2X,
    )


def _transfers(
    *actions: CandidateAction, military_delta_2x: int = _RISE_2X, window_top_2x: int = _RISE_2X
) -> tuple[InferenceSolution, ...]:
    return fitting_incoming_warship_transfers(
        actions, military_delta_2x=military_delta_2x, window_top_2x=window_top_2x
    )


def _donor_ids(solutions: Sequence[InferenceSolution]) -> list[int | None]:
    return [solution.actions[0].counterparty_player_id for solution in solutions]


def test_a_fitting_donor_gives_one_transfer_at_its_closest_recorded_value() -> None:
    (solution,) = _transfers(recorded_warship_arrival(16, near=(1200, 1900), far=(700,)))

    assert solution.ship_builds == ()
    assert solution.ship_first_family == "mine_overshoot"
    (action,) = solution.actions
    assert (action.action_id, action.count) == ("acquired:warship:from:16", 1)
    assert action.arrival == ArrivalAssignment(
        total_2x=1900, records=(ArrivalRecord(record_id="near", total_2x=1900),)
    )


@pytest.mark.parametrize(
    ("ship_2x", "fits"),
    [
        pytest.param(1, True, id="far-below-the-rise"),
        pytest.param(_RISE_2X + _CAP_2X, True, id="window-top"),
        pytest.param(_RISE_2X + _CAP_2X + 1, False, id="above-the-window"),
    ],
)
def test_a_ship_fits_up_to_the_top_of_the_solve_window(ship_2x, fits) -> None:
    solutions = _transfers(
        recorded_warship_arrival(16, ship=(ship_2x,)), window_top_2x=_RISE_2X + _CAP_2X
    )
    assert _donor_ids(solutions) == ([16] if fits else [])


@pytest.mark.parametrize(
    ("military_delta_2x", "donors"), [(0, [16]), (-10, [16]), (-20, []), (-100, [])]
)
def test_without_a_rise_only_the_window_decides(military_delta_2x, donors) -> None:
    solutions = _transfers(
        recorded_warship_arrival(16, ship=(20,)),
        military_delta_2x=military_delta_2x,
        window_top_2x=military_delta_2x + 30,
    )
    assert _donor_ids(solutions) == donors


def test_a_donor_on_the_interval_gives_no_transfer() -> None:
    assert _transfers(_interval_arrival(16)) == ()
    assert _donor_ids(
        _transfers(_interval_arrival(14), recorded_warship_arrival(16, ship=(1900,)))
    ) == [16]


def test_floor_row_finalizes_closest_donor_first_without_a_solve(sample_turn, monkeypatch) -> None:
    def fail_solve(*_args, **_kwargs):
        raise AssertionError("the floor must not call the solver")

    monkeypatch.setattr(
        "api.analytics.military_score_inference.policy_ladder_tier_step.solve_inference_problem",
        fail_solve,
    )
    below_2x, above_2x = (
        known_spec_warship_military_2x(sample_turn, hull_id=24, beam_count=beam_count)
        for beam_count in (1, 2)
    )
    # Donor 3's ship is further below the rise than donor 4's is above it.
    observation = _observation(military_delta_2x=above_2x - 2, warship_delta=1, starbases_owned=0)
    assert observation.military_delta_2x - below_2x > 2
    turn = turn_with_peers(
        sample_turn,
        observation,
        donor_score(sample_turn, 3, warship=-1),
        donor_score(sample_turn, 4, warship=-1),
    )
    beam_count_by_donor = {3: 1, 4: 2}
    state = PolicyLadderState(
        policy_steps=tuple(resolve_tier_policies(None)[:1]),
        ship_first_overshoot=_overlay(),
        load_counterparty_fleet=lambda player_id: CounterpartyFleet(
            status="final",
            active_records=(
                known_spec_warship_record(
                    f"ship-{player_id}", hull_id=24, beam_count=beam_count_by_donor[player_id]
                ),
            ),
        ),
    )
    run_policy_ladder_tier_step(state, observation, turn, prior_fleet=None, time_limit_seconds=1.0)
    result, catalog, problem, _attempted, steps = finalize_policy_ladder_result(
        state,
        observation,
        turn,
    )
    assert result.status == STATUS_MINE_SCORE_RESIDUAL
    assert problem is not None
    assert problem.military_overshoot_cap_2x == _CAP_2X
    assert [
        (action.action_id, action.arrival)
        for solution in result.solutions
        for action in solution.actions
    ] == [
        (
            f"acquired:warship:from:{player_id}",
            ArrivalAssignment(
                total_2x=ship_2x,
                records=(ArrivalRecord(record_id=f"ship-{player_id}", total_2x=ship_2x),),
            ),
        )
        for player_id, ship_2x in ((4, above_2x), (3, below_2x))
    ]
    assert catalog is not None
    payload = inference_result_to_api_payload(
        result,
        catalog,
        observation,
        turn,
        problem,
        step_diagnostics=steps,
    )
    assert payload["summary"] == "Mine-score leftover (1)"
    assert payload["status"] == STATUS_MINE_SCORE_RESIDUAL
    emissions = payload["tierEmissions"]
    assert isinstance(emissions, list) and emissions
    assert emissions[0]["ladderEarlyStopReason"] == "incoming_warship_floor"
    assert emissions[0]["timeLimited"] is False


def _overlay() -> ShipFirstOvershootPlan:
    return ShipFirstOvershootPlan(
        mode="overshoot_only",
        cap_2x=_CAP_2X,
        overshoot_window_empty=False,
    )


def _arrival_catalog(*arrivals: CandidateAction) -> ActionCatalog:
    """A catalog without ship builds, by default with one donor whose ship fits."""
    return ActionCatalog(
        aggregate_actions=arrivals or (recorded_warship_arrival(16, ship=(1900,)),),
        ship_build_combos=(),
        probability_buckets_by_action_id={},
        acquired_warship_cap=1,
    )


def _consider(**overrides):
    catalog = overrides.pop("catalog", None) or _arrival_catalog()
    merged: list[InferenceSolution] = overrides.pop("merged_solutions", [])
    seen = overrides.pop("seen_signatures", set())
    overshoot = overrides.pop("overshoot_signatures", set())
    newly: list[InferenceSolution] = overrides.pop("newly_admitted", [])
    notified: list[InferenceSolution] = []
    outcome = consider_incoming_warship_floor(
        observation=overrides.pop(
            "observation", _observation(military_delta_2x=_RISE_2X, warship_delta=1)
        ),
        catalog=catalog,
        overlay=overrides.pop("overlay", _overlay()),
        score_lookups=catalog_score_lookups(catalog),
        merged_solutions=merged,
        seen_signatures=seen,
        overshoot_signatures=overshoot,
        newly_admitted=newly,
        max_solutions=overrides.pop("max_solutions", 20),
        on_admitted=notified.append,
    )
    if overrides:
        unexpected = ", ".join(sorted(overrides))
        raise AssertionError(f"unexpected floor overrides: {unexpected}")
    return outcome, merged, overshoot, newly, notified


@pytest.mark.parametrize(
    ("max_solutions", "donors"), [(20, [16, 12, 14]), (2, [16, 12]), (1, [16]), (0, [])]
)
def test_the_closest_donors_are_admitted_first_and_none_is_dropped_again(
    max_solutions, donors
) -> None:
    outcome, merged, _overshoot, newly, notified = _consider(
        catalog=_arrival_catalog(
            recorded_warship_arrival(12, below=(_RISE_2X - 8,)),
            recorded_warship_arrival(14, far_below=(_RISE_2X - 900,)),
            recorded_warship_arrival(16, above=(_RISE_2X + 4,)),
        ),
        max_solutions=max_solutions,
    )
    assert _donor_ids(notified) == donors
    assert merged == notified
    assert newly == notified
    assert outcome.admitted == tuple(notified)


def test_donors_at_the_same_distance_keep_donor_order() -> None:
    _outcome, merged, *_rest = _consider(
        catalog=_arrival_catalog(
            recorded_warship_arrival(16, ship=(_RISE_2X - 6,)),
            recorded_warship_arrival(9, ship=(_RISE_2X + 6,)),
            recorded_warship_arrival(12, ship=(_RISE_2X - 6,)),
        )
    )
    assert _donor_ids(merged) == [9, 12, 16]


def test_the_floor_window_ends_where_the_row_solves() -> None:
    catalog = _arrival_catalog(
        recorded_warship_arrival(14, ship=(_RISE_2X + _CAP_2X + 2,)),
        recorded_warship_arrival(48, ship=(_RISE_2X + _CAP_2X,)),
    )
    _outcome, merged, *_rest = _consider(catalog=catalog)
    assert _donor_ids(merged) == [48]

    no_overshoot = ShipFirstOvershootPlan(
        mode="overshoot_only", cap_2x=None, overshoot_window_empty=True
    )
    _outcome, merged, *_rest = _consider(catalog=catalog, overlay=no_overshoot)
    assert merged == []


def test_floor_outcome_stays_open_for_a_row_on_the_interval() -> None:
    outcome, merged, *_rest = _consider(catalog=_arrival_catalog(_interval_arrival(16)))
    assert outcome.closes_tier is False
    assert merged == []


def test_floor_outcome_closes_when_a_transfer_is_admitted() -> None:
    outcome, merged, overshoot, newly, notified = _consider()
    assert outcome.closes_tier is True
    assert outcome.admitted == tuple(merged)
    assert newly == merged
    assert notified == merged
    assert overshoot == {solution_signature(outcome.admitted[0])}


def test_floor_outcome_stays_open_when_the_catalog_has_ship_builds() -> None:
    catalog = replace(
        _arrival_catalog(),
        ship_build_combos=(
            ShipBuildCombo(
                combo_id="combo",
                hull_id=24,
                engine_id=1,
                beam_id=None,
                torp_id=None,
                beam_count=0,
                launcher_count=0,
                labels=("hull",),
                score_delta_2x=10,
            ),
        ),
    )
    outcome, merged, overshoot, newly, notified = _consider(catalog=catalog)
    assert outcome.closes_tier is False
    assert outcome.admitted == ()
    assert merged == []
    assert overshoot == set()
    assert newly == []
    assert notified == []


def test_floor_outcome_stays_open_without_an_overlay() -> None:
    outcome, merged, *_rest = _consider(overlay=None)
    assert outcome.closes_tier is False
    assert merged == []


@pytest.mark.parametrize(
    ("warship", "freighter", "starbases", "warship_cap", "answers"),
    [
        pytest.param(1, 0, 0, 1, True, id="one-forced-warship-arrival"),
        pytest.param(1, 0, 3, 0, False, id="builds-explain-the-rise"),
        pytest.param(2, 0, 0, 2, False, id="two-arrivals"),
        pytest.param(2, 0, 1, 1, False, id="one-arrival-beside-a-build"),
        pytest.param(2, -1, 0, 2, False, id="two-arrivals-beside-a-freighter-drop"),
        pytest.param(1, -1, 0, 1, False, id="one-arrival-beside-a-freighter-drop"),
        pytest.param(1, 1, 0, 1, False, id="an-arrival-in-each-class"),
    ],
)
def test_floor_answers_only_when_one_forced_warship_arrival_meets_both_columns(
    sample_turn, warship, freighter, starbases, warship_cap, answers
) -> None:
    # An odd priority-point change leaves the build count unknown, so pairing
    # names the raw-drop donor whether or not the builds can explain the rise.
    observation = _observation(
        military_delta_2x=2000,
        warship_delta=warship,
        freighter_delta=freighter,
        starbases_owned=starbases,
        priority_point_delta=1,
    )
    built = build_action_catalog_from_turn(
        observation,
        turn_with_peers(sample_turn, observation, donor_score(sample_turn, 3, warship=-1)),
    )
    assert "acquired:warship:from:3" in {action.id for action in built.aggregate_actions}
    assert built.acquired_warship_cap == warship_cap
    # The donor's ship fits every row, so only the counts can decide.
    catalog = replace(
        built,
        aggregate_actions=(recorded_warship_arrival(3, ship=(1900,)),),
        ship_build_combos=(),
    )

    outcome, merged, *_rest = _consider(observation=observation, catalog=catalog)
    assert outcome.closes_tier is answers
    assert [
        [(action.action_id, action.count) for action in solution.actions] for solution in merged
    ] == ([[("acquired:warship:from:3", 1)]] if answers else [])


def test_floor_outcome_stays_open_for_a_catalog_without_transfer_limits() -> None:
    catalog = replace(_arrival_catalog(), acquired_warship_cap=None)
    outcome, merged, *_rest = _consider(catalog=catalog)
    assert outcome.closes_tier is False
    assert merged == []


def test_floor_outcome_stays_open_when_the_hold_already_has_the_transfer() -> None:
    first, merged, _overshoot, _newly, _notified = _consider()
    assert first.closes_tier is True
    outcome, held, overshoot, newly, notified = _consider(
        merged_solutions=merged,
        seen_signatures={solution_signature(first.admitted[0])},
        overshoot_signatures={solution_signature(first.admitted[0])},
    )
    assert outcome.closes_tier is False
    assert held == merged
    assert len(overshoot) == 1
    assert newly == []
    assert notified == []


def test_close_tier_without_solve_passes_the_stop_reason_to_finish() -> None:
    observation = _observation(military_delta_2x=2000, warship_delta=1)
    problem = InferenceProblem(observation=observation, aggregate_actions=())
    state = PolicyLadderState(policy_steps=())
    diagnostics = incoming_warship_floor_diagnostics(1)
    seen: list[str] = []

    def finish(*, early_stop_reason: str) -> None:
        seen.append(early_stop_reason)

    close_tier_without_solve(
        state,
        problem=problem,
        status=STATUS_MINE_SCORE_RESIDUAL,
        diagnostics=diagnostics,
        stop_reason=INCOMING_WARSHIP_FLOOR_STOP_REASON,
        finish=finish,
    )
    assert state.problem is problem
    assert state.last_status == STATUS_MINE_SCORE_RESIDUAL
    assert state.time_limited is False
    assert state.last_diagnostics == diagnostics
    assert state.last_diagnostics is not diagnostics
    assert state.ladder_early_stop_reason is None
    assert state.step_diagnostics == []
    assert seen == [INCOMING_WARSHIP_FLOOR_STOP_REASON]


def test_finish_tier_step_writes_the_explicit_early_stop_reason(sample_turn) -> None:
    steps = tuple(resolve_tier_policies(None)[:2])
    state = PolicyLadderState(policy_steps=steps)
    finish_tier_step(
        state,
        policy_step=steps[0],
        policy_step_index=0,
        catalog=None,
        turn=sample_turn,
        observation=_observation(military_delta_2x=2000, warship_delta=1),
        seed_count=0,
        band_residual_2x=None,
        step_started_at=time.monotonic(),
        held_count_before=0,
        newly_admitted=[],
        finish_mode=TierStepFinishMode.COMPLETE,
        new_exact_before_step=0,
        early_stop_reason=INCOMING_WARSHIP_FLOOR_STOP_REASON,
    )
    assert state.ladder_complete is True
    assert state.ladder_early_stop_reason == INCOMING_WARSHIP_FLOOR_STOP_REASON
    assert state.next_step_index == 1
    assert state.step_diagnostics[-1]["ladderEarlyStopReason"] == INCOMING_WARSHIP_FLOOR_STOP_REASON
