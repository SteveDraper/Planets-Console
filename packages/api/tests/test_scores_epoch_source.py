"""Every scores epoch reader forms the epoch from the scores bundle alone.

The bundle's ``fleet_term`` reader and its hull mask overrides are the epoch's
two terms. The wire build, the persist guard, the orchestrator, both probe gathers
and fleet's held read of scores solutions therefore agree on one epoch,
including a query context that carries no fleet services.

The fleet term reads the scope's prior chain turn, so at an accelerated game's
first reliable scoreboard turn N, fleet@(N-1) reaches neither the epoch nor,
through the fleet ledger callback, the stored row.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.fleet import held_solutions
from api.analytics.fleet.constants import FLEET_MATERIALIZATION_VERSION
from api.analytics.fleet.injected_services import resolve_fleet_services
from api.analytics.fleet.ledger_persisted_event import FleetLedgerPersistedEvent
from api.analytics.military_score_inference.inference_row_runner import TierJobContinue
from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
from api.analytics.military_score_inference.row_run import RowRun
from api.analytics.scores.compute_orchestration import (
    CLAIM_EPOCH_WIRE_FIELD,
    SCORES_PERSISTENCE_POLICY,
    SCORES_TIER_SOLVE,
)
from api.analytics.scores.epoch import (
    ScoresEpochPersistGuard,
    current_scores_epoch,
    scores_epoch_from,
)
from api.analytics.scores.export_services import resolve_scores_services
from api.analytics.scores.export_snapshot import (
    gather_scores_ensure_probe_snapshot,
    gather_scores_materialization_probe_snapshot,
)
from api.analytics.scores.exports import ScoresExportResolved
from api.analytics.scores.scheduler_ladder_view import CurrentLadder, StaleLadder
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute import ComputeRequest
from api.compute.scope import compute_scope_to_export_scope
from api.exceptions import DiscardedWorkRefused, NotFoundError
from api.services.inference_invalidation_service import InferenceInvalidationService
from api_test_support.export_chain_test_fixtures import (
    NO_STORED_TURNS,
    SettingsOnlyTurnFacts,
    fixed_turn_settings,
)

from tests.scores_exports_helpers import GAME_ID, cached_inference_row, inference_solution
from tests.scores_ladder_helpers import ShellLadder

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")


def _prior_fleet_turn_generation(ladder: ShellLadder) -> int:
    return resolve_fleet_services(ladder.ctx).persistence.turn_invalidation_generation(
        GAME_ID, ladder.scope.perspective, ladder.player_id, ladder.scope.turn - 1
    )


def test_fleets_held_read_serves_a_ladder_claimed_at_the_fleet_prior_turn_term(ladder, monkeypatch):
    ladder.bump_prior_fleet_turn()
    fleet_term = _prior_fleet_turn_generation(ladder)
    assert fleet_term > 0
    ladder.submit()

    def hold_one_solution(run: RowRun) -> None:
        run.ladder.ladder_state.merged_solutions = [inference_solution(objective_value=40)]

    ladder.execute_tier(TierJobContinue(), on_tier_step=hold_one_solution)
    held_reads: list[ScoresExportResolved] = []
    held_scores_for_scope = held_solutions.held_scores_for_scope

    def record_held_read(held_ctx, scope, *, turn):
        assert "fleet" not in held_ctx.export_services
        resolved = held_scores_for_scope(held_ctx, scope, turn=turn)
        held_reads.append(resolved)
        return resolved

    monkeypatch.setattr(held_solutions, "held_scores_for_scope", record_held_read)
    inference = resolve_fleet_services(ladder.ctx).inference_materialization.inference
    held = inference.held_inference_for_scoreboard_turn(
        game_id=GAME_ID,
        perspective=ladder.scope.perspective,
        scoreboard_turn=ladder.scope.turn,
        player_id=ladder.player_id,
        turn=ladder.sample_turn,
        load_turn=ladder.ctx.load_turn,
    )

    [resolved] = held_reads
    assert resolved.snapshot.mask_snapshot.revision == 0
    assert resolved.snapshot.scores_epoch == fleet_term
    assert isinstance(resolved.snapshot.scheduler, CurrentLadder)
    assert [solution["objectiveValue"] for solution in held.solutions] == [40]


@pytest.mark.parametrize(
    "gather_probe",
    [
        pytest.param(
            lambda ctx, scope: gather_scores_materialization_probe_snapshot(
                resolve_scores_services(ctx), scope
            ),
            id="materialization_probe",
        ),
        pytest.param(
            lambda ctx, scope: gather_scores_ensure_probe_snapshot(
                ctx, resolve_scores_services(ctx), scope
            ),
            id="ensure_probe",
        ),
    ],
)
def test_each_probe_gather_forms_the_epoch_with_the_fleet_prior_turn_term(ladder, gather_probe):
    ladder.bump_prior_fleet_turn()
    epoch = current_scores_epoch(ladder.ctx, ladder.scope)
    assert epoch == _prior_fleet_turn_generation(ladder) > 0

    snapshot = gather_probe(ladder.ctx, compute_scope_to_export_scope(ladder.scope))

    assert snapshot.scores_epoch == epoch


def test_the_wire_build_the_guard_and_the_orchestrator_share_one_epoch(ladder):
    ladder.bump_prior_fleet_turn()
    ladder.change_mask()
    epoch, mask_snapshot = scores_epoch_from(resolve_scores_services(ladder.ctx), ladder.scope)
    assert mask_snapshot.revision == 1
    assert epoch == _prior_fleet_turn_generation(ladder) + mask_snapshot.revision

    ladder.submit()
    wire = ladder.build_wire()

    assert wire[CLAIM_EPOCH_WIRE_FIELD] == epoch
    assert SCORES_PERSISTENCE_POLICY.invalidation_generation(ladder.ctx, ladder.scope) == epoch
    with ScoresEpochPersistGuard(ctx=ladder.ctx, scope=ladder.scope, epoch=epoch).admitted():
        pass
    with (
        pytest.raises(DiscardedWorkRefused),
        ScoresEpochPersistGuard(ctx=ladder.ctx, scope=ladder.scope, epoch=epoch + 1).admitted(),
    ):
        pass


@pytest.mark.parametrize(
    ("ladder_fixture", "fleet_bump_moves_the_epoch"),
    [("ladder", True), ("first_reliable_turn_ladder", False)],
)
def test_a_fleet_prior_turn_bump_moves_the_epoch_only_past_the_accelerated_floor(
    request, ladder_fixture, fleet_bump_moves_the_epoch
):
    ladder: ShellLadder = request.getfixturevalue(ladder_fixture)
    before = current_scores_epoch(ladder.ctx, ladder.scope)

    ladder.bump_prior_fleet_turn()

    assert _prior_fleet_turn_generation(ladder) > 0
    after = current_scores_epoch(ladder.ctx, ladder.scope)
    assert (after != before) is fleet_bump_moves_the_epoch


@pytest.mark.parametrize(
    ("ladder_fixture", "view_after_bump"),
    [("ladder", StaleLadder), ("first_reliable_turn_ladder", CurrentLadder)],
)
def test_a_claimed_ladder_goes_stale_on_a_fleet_prior_turn_bump_only_past_the_accelerated_floor(
    request, ladder_fixture, view_after_bump
):
    ladder: ShellLadder = request.getfixturevalue(ladder_fixture)
    ladder.submit()
    ladder.execute_tier(TierJobContinue())

    ladder.bump_prior_fleet_turn()

    snapshot = gather_scores_materialization_probe_snapshot(
        resolve_scores_services(ladder.ctx), compute_scope_to_export_scope(ladder.scope)
    )
    assert type(snapshot.scheduler) is view_after_bump


@pytest.mark.parametrize(
    ("fleet_turn_offset", "reaches_the_row"),
    [
        pytest.param(-1, False, id="fleet_at_N_minus_1_reaches_no_row_at_N"),
        pytest.param(0, True, id="fleet_at_N_reaches_the_row_at_N_plus_1"),
    ],
)
def test_a_fleet_ledger_persist_reaches_the_next_scores_row_only_past_the_accelerated_floor(
    sample_turn, persistence, monkeypatch, fleet_turn_offset, reaches_the_row
):
    first_reliable_turn = sample_turn.settings.acceleratedturns
    fleet_turn = first_reliable_turn + fleet_turn_offset
    host_turn, perspective, player_id = fleet_turn + 1, 1, 8
    persistence.put_row_without_notify(
        GAME_ID, perspective, host_turn, player_id, cached_inference_row()
    )
    rescheduled_players: list[int] = []
    monkeypatch.setattr(
        "api.services.inference_invalidation_service.reschedule_inference_row",
        lambda _scope, rescheduled_player_id: rescheduled_players.append(rescheduled_player_id),
    )
    invalidation = InferenceInvalidationService(
        persistence,
        scheduler=InferenceRowScheduler(worker_count=0),
        stored_turn_facts=SettingsOnlyTurnFacts(fixed_turn_settings(sample_turn.settings)),
    )

    invalidation.on_fleet_ledger_persisted(
        FleetLedgerPersistedEvent(
            game_id=GAME_ID,
            perspective=perspective,
            fleet_turn=fleet_turn,
            player_id=player_id,
            materialization_version=FLEET_MATERIALIZATION_VERSION,
            evidence_generation=0,
        )
    )

    row = persistence.get_row(GAME_ID, perspective, host_turn, player_id)
    assert (row is None) is reaches_the_row
    assert rescheduled_players == ([player_id] if reaches_the_row else [])


def test_a_scores_scope_whose_turn_is_not_stored_fails_its_node_at_dispatch(ladder):
    services = ladder.ctx.export_services[SCORES_ANALYTIC_ID]
    ladder.ctx.export_services[SCORES_ANALYTIC_ID] = replace(
        services, turn_settings=NO_STORED_TURNS
    )

    ladder.orchestrator.submit(
        ComputeRequest(ctx=ladder.ctx, scope=ladder.scope, step_kind=SCORES_TIER_SOLVE)
    )

    node = ladder.orchestrator.nodes[ladder.scope]
    assert node.state == "failed"
    assert isinstance(node.error, NotFoundError)
    assert ladder.submitted_work == []
