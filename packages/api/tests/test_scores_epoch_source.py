"""Every scores epoch reader forms the epoch from the scores bundle alone.

The bundle's ``fleet_term`` reader and its hull mask overrides are the epoch's
two terms. The wire build, the persist guard, the orchestrator, both probe gathers
and fleet's held read of scores solutions therefore agree on one epoch,
including a query context that carries no fleet services.
"""

from __future__ import annotations

import pytest
from api.analytics.fleet import held_solutions
from api.analytics.fleet.injected_services import resolve_fleet_services
from api.analytics.military_score_inference.inference_row_runner import TierJobContinue
from api.analytics.military_score_inference.row_run import RowRun
from api.analytics.scores.compute_orchestration import (
    CLAIM_EPOCH_WIRE_FIELD,
    SCORES_PERSISTENCE_POLICY,
    ClaimEpochPersistGuard,
)
from api.analytics.scores.epoch import (
    current_scores_epoch,
    scores_epoch_from,
)
from api.analytics.scores.export_services import resolve_scores_services
from api.analytics.scores.export_snapshot import (
    gather_scores_ensure_probe_snapshot,
    gather_scores_materialization_probe_snapshot,
)
from api.analytics.scores.exports import ScoresExportResolved
from api.analytics.scores.scheduler_ladder_view import CurrentLadder
from api.compute.scope import compute_scope_to_export_scope
from api.exceptions import DiscardedWorkRefused

from tests.scores_exports_helpers import GAME_ID, inference_solution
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
    with ClaimEpochPersistGuard(ctx=ladder.ctx, scope=ladder.scope, claim_epoch=epoch).admitted():
        pass
    with (
        pytest.raises(DiscardedWorkRefused),
        ClaimEpochPersistGuard(
            ctx=ladder.ctx, scope=ladder.scope, claim_epoch=epoch + 1
        ).admitted(),
    ):
        pass
