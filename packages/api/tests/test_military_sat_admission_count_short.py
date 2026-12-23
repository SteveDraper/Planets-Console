"""SAT admission when too few prior ships can have left, for a class drop or a same-class swap."""

from __future__ import annotations

import pytest
from api.analytics.military_score_inference.actions import (
    ActionCatalog,
    build_action_catalog_from_turn,
)
from api.analytics.military_score_inference.analytic import (
    _run_corpus_prebuilt_inference,
)
from api.analytics.military_score_inference.count_lattice import (
    DeparturePin,
)
from api.analytics.military_score_inference.military_sat_admission import (
    military_sat_admission,
    pairing_and_idle_dock_from_turn,
)
from api.analytics.military_score_inference.models import InferenceObservation, InferenceResult
from api.analytics.military_score_inference.policy_ladder import (
    solve_with_policy_ladder,
)
from api.analytics.military_score_inference.prior_turn_fleet_resolution import (
    PriorTurnFleetTorpResolution,
    resolution_from_fleet_records,
)
from api.analytics.military_score_inference.ship_transfer_families import TRADE_ACTION_PREFIX
from api.analytics.military_score_inference.solver import STATUS_EXACT
from api.analytics.military_score_inference.tier_policy import resolve_tier_policies
from api.models.game import TurnInfo

from tests.fixtures.military_sat_admission import (
    column_lattice,
    pairing_and_idle_dock,
    peer_score,
    resolve_admission,
    turn_with_peer,
    unpinned_warship_drop_turn,
)
from tests.fixtures.military_score_inference import (
    _observation,
    prior_fleet_without_max_tech,
    refused_ladder_result,
    without_player_minefields,
)
from tests.fixtures.ship_transfer_families import (
    _peer_row,
    _singleton_unknown_hull_warship,
)

SWAP_GAIN_2X = 110


@pytest.mark.parametrize(
    ("lattice", "ship_class"),
    [(column_lattice(warship=-1), "warship"), (column_lattice(freighter=-1), "freighter")],
    ids=["warship", "freighter"],
)
def test_a_count_short_class_refuses_sat_with_its_own_reason(lattice, ship_class):
    admission = military_sat_admission(
        lattice, (DeparturePin(kind="count_short", ship_class=ship_class),)
    )
    assert admission.admitted is False
    assert admission.refusal_reason == "departure_count_short"
    assert admission.refused_class == ship_class


@pytest.mark.parametrize(
    ("records", "refusal_reason"),
    [
        ((), "departure_count_short"),
        ((_singleton_unknown_hull_warship(),), None),
    ],
    ids=["no prior warship", "one unknown-spec prior warship"],
)
def test_a_same_class_swap_needs_a_warship_that_can_have_left(
    synthetic_catalog_context, records, refusal_reason
):
    observation = _observation(warship_delta=0, freighter_delta=0, military_delta_2x=-40)
    peer = _peer_row(3, warship=0, military_2x=40)
    pairing, _idle_dock = pairing_and_idle_dock(observation, peer_rows=(peer,))
    assert [trade.is_same_class_swap for trade in pairing.trades] == [True]
    admission = resolve_admission(
        observation,
        records,
        synthetic_catalog_context["hulls_by_id"],
        peer_rows=(peer,),
    )
    assert admission.refusal_reason == refusal_reason
    assert admission.admitted is (refusal_reason is None)


def _same_class_swap_turn(sample_turn) -> tuple[InferenceObservation, TurnInfo]:
    """A flat row whose military gain one peer lost, and that planet posts also explain."""
    observation = _observation(warship_delta=0, freighter_delta=0, military_delta_2x=SWAP_GAIN_2X)
    peer = peer_score(
        sample_turn,
        ownerid=3,
        shipchange=0,
        freighterchange=0,
        militarychange=-SWAP_GAIN_2X // 2,
    )
    return observation, turn_with_peer(sample_turn, observation, peer)


def _solve_on_both_paths(
    observation: InferenceObservation,
    turn: TurnInfo,
    prior_fleet: PriorTurnFleetTorpResolution | None,
) -> tuple[InferenceResult, InferenceResult]:
    ladder_result, *_ = solve_with_policy_ladder(observation, turn, prior_fleet=prior_fleet)
    prebuilt_result, *_ = _run_corpus_prebuilt_inference(
        observation,
        build_action_catalog_from_turn(observation, turn, policy_step=resolve_tier_policies()[-1]),
        turn=turn,
        prior_fleet=prior_fleet,
    )
    return ladder_result, prebuilt_result


@pytest.mark.parametrize(
    "prior_fleet",
    [
        None,
        PriorTurnFleetTorpResolution(overlay=None, input_status="not_applicable"),
        PriorTurnFleetTorpResolution(overlay=None, input_status="pending"),
        PriorTurnFleetTorpResolution(overlay=None, input_status="applied"),
    ],
    ids=["no prior fleet", "not applicable", "pending", "window evidence only"],
)
def test_a_swap_with_no_loaded_fleet_solves_without_a_swap_action(sample_turn, prior_fleet):
    observation, turn = _same_class_swap_turn(sample_turn)
    pairing, _idle_dock = pairing_and_idle_dock_from_turn(observation, turn)
    assert [trade.is_same_class_swap for trade in pairing.trades] == [True]
    for result in _solve_on_both_paths(observation, turn, prior_fleet):
        assert result.status == STATUS_EXACT
        assert result.solutions
        assert not any(
            action.action_id.startswith(TRADE_ACTION_PREFIX)
            for solution in result.solutions
            for action in solution.actions
        )


def test_a_swap_with_a_loaded_empty_fleet_is_refused(sample_turn):
    observation, turn = _same_class_swap_turn(sample_turn)
    loaded_empty = resolution_from_fleet_records([], catalog_turn=turn)
    ladder_result, prebuilt_result = _solve_on_both_paths(observation, turn, loaded_empty)
    assert ladder_result.diagnostics == {"reason": "departure_count_short", "satAdmitted": False}
    assert prebuilt_result == ladder_result


def test_a_drop_is_refused_alike_with_no_loaded_fleet_and_with_an_empty_one(sample_turn):
    """No ship is known either way, so the leftover bound is the same too."""
    observation, turn = unpinned_warship_drop_turn(sample_turn)
    loaded_empty = resolution_from_fleet_records([], catalog_turn=turn)
    refusals = [
        refusal
        for prior_fleet in (None, loaded_empty)
        for refusal in _solve_on_both_paths(observation, turn, prior_fleet)
    ]
    assert refusals[0].diagnostics == {"reason": "departure_count_short", "satAdmitted": False}
    assert all(refusal == refusals[0] for refusal in refusals)


@pytest.mark.parametrize(
    ("warship_delta", "freighter_delta", "records", "reason"),
    [
        (-1, 0, (_singleton_unknown_hull_warship(),), "unpinned_military_departure"),
        (-1, 0, (), "departure_count_short"),
        (0, -1, (), "departure_count_short"),
    ],
    ids=["unpinned warship", "count-short warship", "count-short freighter"],
)
def test_ladder_and_prebuilt_refusals_report_the_same_reason(
    sample_turn, warship_delta, freighter_delta, records, reason
):
    observation = _observation(
        warship_delta=warship_delta, freighter_delta=freighter_delta, military_delta_2x=-40
    )
    turn = without_player_minefields(sample_turn, observation.player_id)
    ladder_result = refused_ladder_result(observation, turn, *records)
    prebuilt_result, *_ = _run_corpus_prebuilt_inference(
        observation,
        ActionCatalog((), (), {}),
        turn=turn,
        prior_fleet=prior_fleet_without_max_tech(*records),
    )
    assert ladder_result.diagnostics == {"reason": reason, "satAdmitted": False}
    assert prebuilt_result == ladder_result
