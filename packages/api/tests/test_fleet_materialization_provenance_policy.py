"""Unit tests for fleet materialization provenance policy edges."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import MagicMock, patch

import pytest
from api.analytics.fleet.held_solutions import FleetInferenceMaterialization, FleetInferenceSupport
from api.analytics.fleet.materialization_provenance import (
    resolve_fleet_materialization_provenance,
)
from api.analytics.fleet.turn_context import FleetTurnContext
from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
from api_test_support.export_chain_test_fixtures import fixed_turn_settings
from api_test_support.fleet_compute_services_helpers import fleet_turn_reads_over

from tests.fleet_fixtures import fleet_turn_context
from tests.scores_exports_helpers import (
    GAME_ID,
    first_player_id,
    inference_solution,
    perspective,
    schedule_row_with_ladder,
    scores_export_context,
)

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")


def _turn_context() -> FleetTurnContext:
    turn = MagicMock()
    turn.scores = []
    turn.settings.acceleratedturns = 0
    return replace(fleet_turn_context(turn), max_ship_id_bound=100)


def _load_only_turn_two(turn_number: int):
    return MagicMock() if turn_number == 2 else None


def _resolve(**overrides):
    defaults = {
        "materialize_turn": 2,
        "prior_is_ensure_final": False,
        "turn_context": _turn_context(),
        "player_id": 8,
        "game_id": 628580,
        "perspective": 1,
        "turns": fleet_turn_reads_over(_load_only_turn_two),
        "inference_materialization": MagicMock(),
    }
    defaults.update(overrides)
    return resolve_fleet_materialization_provenance(**defaults)


def test_prior_leg_follows_caller_ensure_final_boolean():
    """priorLedgerAtNMinus1 follows the caller's ensure-final boolean."""
    with patch(
        "api.analytics.fleet.materialization_provenance._scores_turn_evidence_closed_for_player",
        return_value=True,
    ):
        closed = _resolve(prior_is_ensure_final=True)
        open_prior = _resolve(prior_is_ensure_final=False)

    assert closed.prior_ledger_at_n_minus_1 is True
    assert closed.turn_evidence_at_n is True
    assert open_prior.prior_ledger_at_n_minus_1 is False
    assert open_prior.turn_evidence_at_n is True


def test_scheduler_row_run_does_not_close_turn_evidence(sample_turn):
    """In-progress scores RowRun is ensure-satisfied but must not close turnEvidenceAtN."""
    scheduler = InferenceRowScheduler(worker_count=0)
    player_id = first_player_id(sample_turn)
    schedule_row_with_ladder(
        scheduler,
        sample_turn,
        player_id,
        merged_solutions=[inference_solution(objective_value=12)],
    )
    scores_services = scores_export_context(
        fleet_persistence=None,
        scheduler=scheduler,
        persistence=None,
        turn_settings=fixed_turn_settings(sample_turn.settings),
    )
    turn_number = sample_turn.settings.turn
    perspective_id = perspective(sample_turn)

    def load_turn(stored_turn_number: int):
        return sample_turn if stored_turn_number == turn_number else None

    inference_materialization = FleetInferenceMaterialization(
        inference=FleetInferenceSupport(scores_services=scores_services),
        load_turn=load_turn,
    )
    turn_context = replace(fleet_turn_context(sample_turn), max_ship_id_bound=100)

    provenance = resolve_fleet_materialization_provenance(
        materialize_turn=turn_number,
        prior_is_ensure_final=False,
        turn_context=turn_context,
        player_id=player_id,
        game_id=GAME_ID,
        perspective=perspective_id,
        turns=fleet_turn_reads_over(load_turn),
        inference_materialization=inference_materialization,
    )

    assert provenance.turn_evidence_at_n is False


def test_turn_one_prior_ledger_baseline_leg_is_true():
    provenance = _resolve(materialize_turn=1)

    assert provenance.prior_ledger_at_n_minus_1 is True


def test_missing_inference_materialization_closes_turn_evidence_at_turn_gt_one():
    provenance = _resolve(materialize_turn=2, inference_materialization=None)

    assert provenance.turn_evidence_at_n is False


def test_missing_rst_at_materialize_turn_closes_turn_evidence():
    provenance = _resolve(turns=fleet_turn_reads_over(lambda _turn_number: None))

    assert provenance.turn_evidence_at_n is False
