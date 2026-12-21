"""Possible receivers of a row's departures: pairing, result builders, and durable copies."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.military_score_inference import analytic
from api.analytics.military_score_inference.accelerated_segment_result import (
    AcceleratedSegmentResult,
)
from api.analytics.military_score_inference.actions import ActionCatalog, build_inference_problem
from api.analytics.military_score_inference.host_turn_targets import (
    functional_host_turn_target_from_segment_payload,
    host_turn_functional_target_from_persistence_dict,
    host_turn_functional_target_to_persistence_dict,
    host_turn_functional_target_to_wire_dict,
)
from api.analytics.military_score_inference.inference_accelerated import (
    build_accelerated_backfill_stream_row_complete,
    build_accelerated_segment_payload,
    build_accelerated_split_stream_row_complete,
)
from api.analytics.military_score_inference.inference_api_payload import inference_api_payload
from api.analytics.military_score_inference.inference_target import AcceleratedBackfillSource
from api.analytics.military_score_inference.models import InferenceResult
from api.analytics.military_score_inference.policy_ladder import (
    finalize_policy_ladder_result,
    solve_with_policy_ladder,
)
from api.analytics.military_score_inference.policy_ladder_state import PolicyLadderState
from api.analytics.military_score_inference.policy_ladder_tier_step import (
    run_policy_ladder_tier_step,
)
from api.analytics.military_score_inference.public_scoreboard_pairing import (
    PublicScoreboardPairing,
    TradeMatch,
    TransferLimits,
    TransferMatch,
    departure_receivers,
)
from api.analytics.military_score_inference.row_complete_factory import (
    row_complete_stopped,
    row_complete_with_summary,
)
from api.analytics.military_score_inference.solver import (
    STATUS_EXACT,
    STATUS_NO_EXACT_SOLUTION,
    STATUS_STOPPED,
)
from api.analytics.military_score_inference.tier_policy import resolve_tier_policies
from api.analytics.military_score_inference.uncharacterized_roster import (
    STATUS_UNCHARACTERIZED_ROSTER,
)
from api.analytics.military_score_inference.uncharacterized_roster_types import DepartureReceiver
from api.serialization.uncharacterized_roster import (
    UncharacterizedRosterCodecError,
    departure_receivers_from_json,
    departure_receivers_to_json,
)
from api.transport.inference_stream_wire import inference_api_payload_to_wire_complete

from tests.accelerated_segment_helpers import TWO_SEGMENTS, backfill_orchestration
from tests.fixtures.military_score_inference import (
    _observation,
    prior_fleet_without_max_tech,
    without_player_minefields,
)
from tests.fixtures.pp_gap_transfer import _score
from tests.fixtures.ship_transfer_families import (
    _known_warship_record,
    _singleton_unknown_hull_warship,
)

RECEIVER_PLAYER_ID = 3
ONE_WARSHIP = (
    DepartureReceiver(
        ship_class="warship", player_id=RECEIVER_PLAYER_ID, max_count=1, shared_total=None
    ),
)
ONE_WARSHIP_WIRE = [{"shipClass": "warship", "playerId": RECEIVER_PLAYER_ID, "maxCount": 1}]
EITHER_CLASS = (
    DepartureReceiver(ship_class="warship", player_id=5, max_count=1, shared_total=1),
    DepartureReceiver(ship_class="freighter", player_id=5, max_count=1, shared_total=1),
)

RECORDED_RECEIVERS = pytest.mark.parametrize(
    "receivers",
    [
        pytest.param(EITHER_CLASS, id="populated"),
        pytest.param((), id="none found"),
        pytest.param(None, id="not recorded"),
    ],
)


def _transfer(family, player_id, *, warship=0, freighter=0, total=None) -> TransferMatch:
    return TransferMatch(
        family=family,
        source="raw_drop",
        counterparty_player_id=player_id,
        counterparty_military_delta_2x=40,
        limits=TransferLimits(
            warship_max=warship,
            freighter_max=freighter,
            total=warship + freighter if total is None else total,
        ),
    )


def _pairing(*matches) -> PublicScoreboardPairing:
    return PublicScoreboardPairing(
        matches=matches, unmatched_warship_drop=0, unmatched_freighter_drop=0
    )


def _wire(receivers) -> dict[str, object]:
    """The wire entry a recorded list makes; no entry at all when it was not recorded."""
    if receivers is None:
        return {}
    return {"departureReceivers": departure_receivers_to_json(receivers)}


def _receivers_entry(payload: dict[str, object]) -> dict[str, object]:
    return {key: value for key, value in payload.items() if key == "departureReceivers"}


def _exact_result(receivers) -> InferenceResult:
    return InferenceResult(
        status=STATUS_EXACT, solutions=(), diagnostics={}, departure_receivers=receivers
    )


def test_receivers_are_each_gift_class_in_match_order():
    pairing = _pairing(
        _transfer("gift", 3, warship=2),
        TradeMatch(counterparty_player_id=4, warship_delta=-1, freighter_delta=1),
        _transfer("gift", 5, warship=1, freighter=1, total=1),
        _transfer("acquired", 6, warship=1),
        _transfer("gift", 7, warship=1, freighter=1),
    )
    assert departure_receivers(pairing) == (
        DepartureReceiver(ship_class="warship", player_id=3, max_count=2, shared_total=None),
        *EITHER_CLASS,
        DepartureReceiver(ship_class="warship", player_id=7, max_count=1, shared_total=None),
        DepartureReceiver(ship_class="freighter", player_id=7, max_count=1, shared_total=None),
    )


def test_a_pairing_without_gifts_has_no_receivers():
    assert departure_receivers(_pairing(_transfer("acquired", 6, warship=1))) == ()


def test_codec_writes_the_shared_total_only_when_there_is_one():
    receivers = (*ONE_WARSHIP, *EITHER_CLASS)
    encoded = departure_receivers_to_json(receivers)
    assert encoded[0] == ONE_WARSHIP_WIRE[0]
    assert encoded[1] == {"shipClass": "warship", "playerId": 5, "maxCount": 1, "sharedTotal": 1}
    assert departure_receivers_from_json(encoded) == receivers


@pytest.mark.parametrize(
    "malformed",
    [
        None,
        {},
        ["warship"],
        [{"shipClass": "base", "playerId": 3, "maxCount": 1}],
        [{"shipClass": "warship", "maxCount": 1}],
        [{"shipClass": "warship", "playerId": 3, "maxCount": 0}],
        [{"shipClass": "warship", "playerId": 3, "maxCount": 1, "sharedTotal": 0}],
    ],
)
def test_codec_rejects_malformed_receivers(malformed):
    with pytest.raises(UncharacterizedRosterCodecError):
        departure_receivers_from_json(malformed)


def _departure_row(sample_turn, *, has_receiver: bool = True):
    """Player 8 loses one warship; one peer gained a warship it did not build."""
    observation = _observation(warship_delta=-1, freighter_delta=0, military_delta_2x=-40)
    receiver = _score(
        RECEIVER_PLAYER_ID,
        shipchange=1,
        freighterchange=0,
        militarychange=20,
        starbases=1,
        prioritypointchange=2,
    )
    turn = replace(
        without_player_minefields(sample_turn, observation.player_id),
        scores=(receiver,) if has_receiver else (),
        ships=(),
    )
    return observation, turn


def _patch_solver(monkeypatch, status: str) -> None:
    package = "api.analytics.military_score_inference"

    def _solve(problem, **_kwargs):
        return InferenceResult(status=status, solutions=(), diagnostics={})

    for module in ("policy_ladder_tier_step", "analytic"):
        monkeypatch.setattr(f"{package}.{module}.solve_inference_problem", _solve)
    monkeypatch.setattr(
        f"{package}.policy_ladder_tier_step.build_action_catalog_from_turn",
        lambda *_args, **_kwargs: ActionCatalog((), (), {}),
    )


def _admitted_ladder(observation, turn, record) -> PolicyLadderState:
    """A ladder after its first tier, so it holds the row's pairing."""
    state = PolicyLadderState(policy_steps=tuple(resolve_tier_policies(None)[:1]))
    run_policy_ladder_tier_step(
        state,
        observation,
        turn,
        prior_fleet=prior_fleet_without_max_tech(record),
        time_limit_seconds=1.0,
    )
    assert state.sat_admission is not None and state.sat_admission.admitted
    return state


@pytest.mark.parametrize("status", [STATUS_EXACT, STATUS_NO_EXACT_SOLUTION])
@pytest.mark.parametrize(
    ("has_receiver", "expected"), [(True, ONE_WARSHIP), (False, ())], ids=["receiver", "none"]
)
def test_solved_row_carries_receivers_at_every_status(
    sample_turn, synthetic_catalog_context, monkeypatch, status, has_receiver, expected
):
    _patch_solver(monkeypatch, status)
    observation, turn = _departure_row(sample_turn, has_receiver=has_receiver)
    record, _ = _known_warship_record(synthetic_catalog_context)
    result, *_ = finalize_policy_ladder_result(
        _admitted_ladder(observation, turn, record), observation, turn
    )
    assert result.departure_receivers == expected


def test_refused_row_carries_receivers_to_the_ladder_and_batch_payloads(sample_turn):
    observation, turn = _departure_row(sample_turn)
    prior_fleet = prior_fleet_without_max_tech(_singleton_unknown_hull_warship())
    result, *_ = solve_with_policy_ladder(observation, turn, prior_fleet=prior_fleet)
    assert result.status == STATUS_UNCHARACTERIZED_ROSTER
    assert result.departure_receivers == ONE_WARSHIP

    run = analytic._run_solver_inference_path(
        lambda: solve_with_policy_ladder(observation, turn, prior_fleet=prior_fleet),
        turn,
        observation,
        catalog=None,
    )
    assert run.payload["departureReceivers"] == ONE_WARSHIP_WIRE


def test_stopped_row_carries_receivers_once_its_pairing_is_held(
    sample_turn, synthetic_catalog_context, monkeypatch
):
    _patch_solver(monkeypatch, STATUS_NO_EXACT_SOLUTION)
    observation, turn = _departure_row(sample_turn)
    record, _ = _known_warship_record(synthetic_catalog_context)
    state = _admitted_ladder(observation, turn, record)

    stopped = row_complete_stopped(ladder_state=state, observation=observation, turn=turn)
    assert stopped.result.departure_receivers == ONE_WARSHIP
    assert stopped.wire_payload.departure_receivers == ONE_WARSHIP_WIRE

    without_catalog = replace(state, catalog=None, problem=None, cancelled=True)
    result, *_ = finalize_policy_ladder_result(without_catalog, observation, turn)
    assert result.status == STATUS_STOPPED
    assert result.departure_receivers == ONE_WARSHIP


def test_row_stopped_before_admission_records_no_receivers(sample_turn):
    observation, turn = _departure_row(sample_turn)
    state = PolicyLadderState(policy_steps=(), cancelled=True)
    result, *_ = finalize_policy_ladder_result(state, observation, turn)
    assert result.status == STATUS_STOPPED
    assert result.departure_receivers is None
    stopped = row_complete_stopped(ladder_state=state, observation=observation, turn=turn)
    assert stopped.wire_payload.departure_receivers is None


@RECORDED_RECEIVERS
def test_row_stopped_from_a_finished_one_keeps_its_receivers(receivers):
    stopped = row_complete_stopped(base=row_complete_with_summary(_exact_result(receivers)))
    assert stopped.result.departure_receivers == receivers
    assert stopped.wire_payload.departure_receivers == _wire(receivers).get("departureReceivers")


def test_corpus_solve_carries_receivers_only_with_a_turn(
    sample_turn, synthetic_catalog_context, monkeypatch
):
    _patch_solver(monkeypatch, STATUS_EXACT)
    observation, turn = _departure_row(sample_turn)
    record, _ = _known_warship_record(synthetic_catalog_context)
    catalog = ActionCatalog((), (), {})
    result, *_ = analytic._run_corpus_prebuilt_inference(
        observation, catalog, turn=turn, prior_fleet=prior_fleet_without_max_tech(record)
    )
    assert result.status == STATUS_EXACT
    assert result.departure_receivers == ONE_WARSHIP

    result, *_ = analytic._run_corpus_prebuilt_inference(observation, catalog)
    assert result.departure_receivers is None


def _solved_segment(segment, receivers) -> AcceleratedSegmentResult:
    observation = _observation(
        military_delta_2x=segment.military_delta_2x,
        warship_delta=segment.warship_delta,
        freighter_delta=segment.freighter_delta,
    )
    catalog = ActionCatalog((), (), {})
    result = _exact_result(receivers)
    return AcceleratedSegmentResult(
        segment=segment,
        observation=observation,
        result=result,
        catalog=catalog,
        problem=build_inference_problem(observation, catalog),
        policy_steps_attempted=[],
        step_diagnostics=[],
        payload=build_accelerated_segment_payload(
            segment,
            observation,
            result,
            catalog,
            policy_steps_attempted=[],
            step_diagnostics=[],
        ),
    )


@RECORDED_RECEIVERS
def test_accelerated_rows_carry_their_segment_receivers(sample_turn, receivers):
    window, reported = TWO_SEGMENTS
    score = sample_turn.scores[0]
    split = build_accelerated_split_stream_row_complete(
        score,
        sample_turn,
        segment_solves=(_solved_segment(window, None), _solved_segment(reported, receivers)),
        combined_time_limited=False,
    )
    backfill = build_accelerated_backfill_stream_row_complete(
        score,
        sample_turn,
        target_host_turn=window.host_turn,
        source_turn_number=3,
        source_turn=sample_turn,
        segment_solves=(_solved_segment(window, receivers),),
    )
    for complete in (split, backfill):
        assert complete.result.departure_receivers == receivers
        assert complete.wire_payload.departure_receivers == _wire(receivers).get(
            "departureReceivers"
        )


@RECORDED_RECEIVERS
def test_batch_backfill_row_carries_its_segment_receivers(sample_turn, monkeypatch, receivers):
    window, _reported = TWO_SEGMENTS
    score = sample_turn.scores[0]
    solved = _solved_segment(window, receivers)
    source = AcceleratedBackfillSource(
        source_turn_number=3, source_turn=sample_turn, source_score=score, segments=TWO_SEGMENTS
    )
    path = backfill_orchestration(
        sample_turn, score, source, target_host_turn=window.host_turn
    ).path
    monkeypatch.setattr(
        analytic,
        "run_accelerated_split_inference",
        lambda *_args, **_kwargs: (
            {"diagnostics": {"accelerated_segments": [solved.payload]}},
            solved.observation,
            solved.catalog,
            {window.host_turn: (solved.observation, solved.catalog)},
        ),
    )
    run = analytic._run_accelerated_backfill_inference(score, sample_turn, path)
    assert _receivers_entry(run.payload) == _wire(receivers)


@RECORDED_RECEIVERS
def test_host_turn_target_keeps_receivers_in_storage_and_on_the_wire(receivers):
    window, _reported = TWO_SEGMENTS
    target = functional_host_turn_target_from_segment_payload(
        _solved_segment(window, receivers).payload
    )
    stored = host_turn_functional_target_to_persistence_dict(target)
    assert _receivers_entry(stored) == _wire(receivers)
    restored = host_turn_functional_target_from_persistence_dict(stored)
    assert _receivers_entry(host_turn_functional_target_to_wire_dict(restored)) == _wire(receivers)


@RECORDED_RECEIVERS
def test_batch_payload_keeps_receivers_in_a_complete_event(receivers):
    payload = inference_api_payload(
        status=STATUS_EXACT,
        summary="exact",
        solutions=(),
        diagnostics={},
        departure_receivers=receivers,
    )
    assert _receivers_entry(payload) == _wire(receivers)
    assert _receivers_entry(inference_api_payload_to_wire_complete(payload)) == _wire(receivers)
