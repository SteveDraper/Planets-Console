"""When a row reports its donors' ledgers, and which arrivals name donor records."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.fleet.types import CounterpartyFleet, CounterpartyFleetLoader
from api.analytics.military_score_inference import analytic
from api.analytics.military_score_inference.actions import ActionCatalog
from api.analytics.military_score_inference.arrival_assignment import (
    ArrivalAssignment,
    ArrivalRecord,
)
from api.analytics.military_score_inference.inference_api_payload import (
    serialize_solution_without_arithmetic,
)
from api.analytics.military_score_inference.inference_stream_domain_events import (
    HeldSolutionsUpdated,
)
from api.analytics.military_score_inference.models import (
    InferenceObservation,
    InferenceResult,
    InferenceSolution,
    InferenceSolutionAction,
)
from api.analytics.military_score_inference.policy_ladder import finalize_policy_ladder_result
from api.analytics.military_score_inference.policy_ladder_state import PolicyLadderState
from api.analytics.military_score_inference.policy_ladder_tier_step import (
    run_policy_ladder_tier_step,
)
from api.analytics.military_score_inference.row_complete_factory import (
    row_complete_with_summary,
    stopped_row_complete_from_ladder,
)
from api.analytics.military_score_inference.solver import (
    STATUS_EXACT,
    STATUS_NO_EXACT_SOLUTION,
    STATUS_STOPPED,
)
from api.analytics.military_score_inference.tier_policy import resolve_tier_policies
from api.analytics.military_score_inference.uncharacterized_roster_types import DonorLedgerCoverage
from api.analytics.scores.exports import PATH_PREFIX_SCOPE_RULES
from api.analytics.scores.tier_row_run_registry import new_tier_row_run
from api.models.game import TurnInfo
from api.models.player import Score
from api.serialization.inference_row_persistence import (
    persisted_inference_row_from_json,
    persisted_inference_row_to_json,
    wire_complete_from_persisted_row,
)
from api.serialization.uncharacterized_roster import (
    UncharacterizedRosterCodecError,
    donor_ledgers_from_json,
    donor_ledgers_to_json,
)
from api.transport.inference_stream_wire import domain_event_to_wire_events

from tests.fixtures.military_sat_admission import (
    donor_score,
    turn_with_peers,
    unpinned_warship_drop_turn,
)
from tests.fixtures.military_score_inference import (
    _observation,
    prior_fleet_without_max_tech,
    refused_ladder_result,
)
from tests.fixtures.ship_transfer_families import (
    _singleton_unknown_hull_warship,
    known_spec_warship_record,
)
from tests.scores_exports_helpers import inference_target_player_id
from tests.scores_ladder_helpers import ladder_session

DONOR_ID = 3
RECORDED = DonorLedgerCoverage(
    player_id=DONOR_ID, status="recorded", unpriced_warships=0, inferred_warships=0
)
RECORDED_WIRE = {
    "playerId": DONOR_ID,
    "status": "recorded",
    "unpricedWarships": 0,
    "inferredWarships": 0,
}


# --- donorLedgers codec ---


def test_ledgers_survive_the_codec() -> None:
    ledgers = (
        RECORDED,
        DonorLedgerCoverage(
            player_id=4, status="partial", unpriced_warships=2, inferred_warships=1
        ),
    )
    encoded = donor_ledgers_to_json(ledgers)
    assert encoded[0] == RECORDED_WIRE
    assert donor_ledgers_from_json(encoded) == ledgers


@pytest.mark.parametrize(
    "malformed",
    [
        None,
        {},
        ["recorded"],
        [{**RECORDED_WIRE, "status": "unknown"}],
        [{**RECORDED_WIRE, "status": ["recorded"]}],
        [{**RECORDED_WIRE, "playerId": None}],
        [{**RECORDED_WIRE, "unpricedWarships": -1}],
        [{**RECORDED_WIRE, "inferredWarships": True}],
    ],
)
def test_the_codec_rejects_malformed_ledgers(malformed) -> None:
    with pytest.raises(UncharacterizedRosterCodecError):
        donor_ledgers_from_json(malformed)


# --- donorLedgers by how far the row got ---


def _load_recorded(_player_id: int) -> CounterpartyFleet:
    ship = known_spec_warship_record("given", hull_id=24, beam_count=2)
    return CounterpartyFleet(status="final", active_records=(ship,))


@pytest.fixture
def unsolved_step(monkeypatch) -> None:
    """Every solve ends without a solution, over the row's real catalog."""
    for module in ("policy_ladder_tier_step", "analytic"):
        monkeypatch.setattr(
            f"api.analytics.military_score_inference.{module}.solve_inference_problem",
            lambda _problem, **_kwargs: InferenceResult(
                status=STATUS_NO_EXACT_SOLUTION, solutions=(), diagnostics={}
            ),
        )


def _arrival_row(sample_turn: TurnInfo, *donors: Score) -> tuple[InferenceObservation, TurnInfo]:
    """One warship more on a row that built nothing."""
    observation = _observation(military_delta_2x=20_000, warship_delta=1, starbases_owned=0)
    return observation, turn_with_peers(sample_turn, observation, *donors)


def _ladder_after_one_step(
    observation: InferenceObservation,
    turn: TurnInfo,
    load: CounterpartyFleetLoader | None = _load_recorded,
) -> PolicyLadderState:
    state = PolicyLadderState(
        policy_steps=tuple(resolve_tier_policies(None)[:1]), load_counterparty_fleet=load
    )
    run_policy_ladder_tier_step(
        state,
        observation,
        turn,
        prior_fleet=prior_fleet_without_max_tech(),
        time_limit_seconds=1.0,
    )
    assert state.catalog is not None
    return state


def _wire_ledgers(result: InferenceResult) -> list[dict[str, object]] | None:
    return row_complete_with_summary(result).wire_payload.donor_ledgers


@pytest.mark.parametrize(
    ("load", "status"),
    [(_load_recorded, "recorded"), (None, "missing")],
    ids=["ledger", "no way to read one"],
)
def test_a_row_with_a_donor_reports_its_ledger(sample_turn, unsolved_step, load, status) -> None:
    observation, turn = _arrival_row(sample_turn, donor_score(sample_turn, DONOR_ID, warship=-1))
    state = _ladder_after_one_step(observation, turn, load)
    result, *_ = finalize_policy_ladder_result(state, observation, turn)
    assert result.donor_ledgers == (replace(RECORDED, status=status),)
    assert _wire_ledgers(result) == [{**RECORDED_WIRE, "status": status}]


def test_a_row_without_a_donor_reports_none(sample_turn, unsolved_step) -> None:
    observation, turn = _arrival_row(sample_turn)
    result, *_ = finalize_policy_ladder_result(
        _ladder_after_one_step(observation, turn), observation, turn
    )
    assert _wire_ledgers(result) == []


def test_a_row_that_can_take_no_arrival_reports_none(sample_turn, unsolved_step) -> None:
    observation = _observation(military_delta_2x=20_000, warship_delta=1, starbases_owned=1)
    turn = turn_with_peers(sample_turn, observation, donor_score(sample_turn, DONOR_ID, warship=-1))
    state = _ladder_after_one_step(observation, turn)
    assert state.catalog.acquired_warship_cap == 0
    result, *_ = finalize_policy_ladder_result(state, observation, turn)
    assert _wire_ledgers(result) == []


def test_a_refused_row_omits_its_ledgers(sample_turn) -> None:
    observation, turn = unpinned_warship_drop_turn(sample_turn)
    refused = refused_ladder_result(observation, turn, _singleton_unknown_hull_warship())
    assert refused.donor_ledgers is None
    assert _wire_ledgers(refused) is None


def test_a_row_stopped_before_its_catalog_omits_its_ledgers(sample_turn) -> None:
    observation, turn = _arrival_row(sample_turn, donor_score(sample_turn, DONOR_ID, warship=-1))
    state = PolicyLadderState(policy_steps=(), cancelled=True)
    result, *_ = finalize_policy_ladder_result(state, observation, turn)
    assert result.status == STATUS_STOPPED
    assert result.donor_ledgers is None
    stopped = stopped_row_complete_from_ladder(state, observation, turn, prior_fleet=None)
    assert stopped.wire_payload.donor_ledgers is None


def test_a_row_stopped_after_its_catalog_keeps_its_ledgers(sample_turn, unsolved_step) -> None:
    observation, turn = _arrival_row(sample_turn, donor_score(sample_turn, DONOR_ID, warship=-1))
    state = _ladder_after_one_step(observation, turn)
    stopped = stopped_row_complete_from_ladder(state, observation, turn, prior_fleet=None)
    assert stopped.result.donor_ledgers == (RECORDED,)
    assert stopped.wire_payload.donor_ledgers == [RECORDED_WIRE]


def test_a_solve_over_a_given_catalog_reports_its_ledgers(unsolved_step) -> None:
    catalog = ActionCatalog((), (), {}, donor_ledgers=(RECORDED,))
    result, *_ = analytic._run_corpus_prebuilt_inference(_observation(), catalog)
    assert result.donor_ledgers == (RECORDED,)


def test_an_unfinished_row_omits_its_ledgers(sample_turn) -> None:
    catalog = ActionCatalog((), (), {}, donor_ledgers=(RECORDED,))
    run = new_tier_row_run(ladder_session(sample_turn, inference_target_player_id(sample_turn)))
    run.ladder.ladder_state.catalog = catalog

    held = run.ladder.held_row_solve(run.session)
    assert held.catalog is catalog
    assert held.result.donor_ledgers is None

    (event,) = domain_event_to_wire_events(
        HeldSolutionsUpdated(solutions=(), catalog=catalog),
        observation=run.session.observation,
        turn=run.session.turn,
    )
    assert event["type"] == "solution"
    assert "donorLedgers" not in event


# --- donorRecords ---


def _action(arrival: ArrivalAssignment | None) -> InferenceSolutionAction:
    return InferenceSolutionAction(
        action_id="acquired:warship:from:3",
        label="Acquired warship from player 3",
        count=1,
        counterparty_player_id=DONOR_ID,
        arrival=arrival,
    )


def test_only_a_recorded_arrival_names_donor_records() -> None:
    recorded = ArrivalAssignment(
        total_2x=500,
        records=(
            ArrivalRecord(record_id="given", total_2x=500),
            ArrivalRecord(record_id="other", total_2x=380),
        ),
    )
    solution = InferenceSolution(
        objective_value=0,
        actions=(
            _action(recorded),
            _action(ArrivalAssignment(total_2x=400, records=())),
            _action(None),
        ),
    )
    named, interval, other = serialize_solution_without_arithmetic(solution)["actions"]
    assert named["donorRecords"] == [
        {"recordId": "given", "total2x": 500},
        {"recordId": "other", "total2x": 380},
    ]
    assert "donorRecords" not in interval
    assert "donorRecords" not in other


# --- Stored rows and export ---


def test_a_stored_row_without_the_donor_fields_loads_without_them() -> None:
    action = {"actionId": "acquired:warship:from:3", "label": "Acquired warship", "count": 1}
    row = persisted_inference_row_from_json(
        {
            "status": STATUS_EXACT,
            "summary": "stored",
            "solution_count": 1,
            "is_complete": True,
            "solutions": [{"objectiveValue": 1, "actions": [action], "shipBuilds": []}],
            "persistence_version": 2,
        }
    )
    assert row.donor_ledgers is None
    assert "donorLedgers" not in persisted_inference_row_to_json(row)
    replayed = wire_complete_from_persisted_row(row)
    assert "donorLedgers" not in replayed
    assert replayed["solutions"][0]["actions"] == [action]


def test_the_ledgers_export_path_needs_a_player() -> None:
    rules = {rule.prefix: rule.requires for rule in PATH_PREFIX_SCOPE_RULES}
    assert rules["$.donorLedgers"] == ("player_id",)
