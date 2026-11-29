"""Every scores epoch reader forms the epoch from the scores bundle alone.

The bundle's ``fleet_term`` reader and its hull mask overrides are the epoch's
two terms. The wire build, the persist guard, the orchestrator and fleet's
held read of scores solutions therefore agree on one epoch, including a
query context that carries no fleet services.
"""

from __future__ import annotations

import pytest
from api.analytics.fleet import held_solutions
from api.analytics.fleet.injected_services import resolve_fleet_services
from api.analytics.scores.compute_orchestration import (
    CLAIM_EPOCH_WIRE_FIELD,
    SCORES_PERSISTENCE_POLICY,
    ClaimEpochPersistGuard,
)
from api.analytics.scores.epoch import (
    SCORES_SCOPE_KEY_SPEC,
    current_scores_epoch,
    scores_epoch_from,
)
from api.analytics.scores.export_services import resolve_scores_services
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute.scope import normalize_export_scope_to_compute_scope
from api.exceptions import DiscardedWorkRefused

from tests.scores_exports_helpers import GAME_ID
from tests.scores_ladder_helpers import ShellLadder

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")


def _prior_fleet_turn_generation(ladder: ShellLadder) -> int:
    return resolve_fleet_services(ladder.ctx).persistence.turn_invalidation_generation(
        GAME_ID, ladder.scope.perspective, ladder.player_id, ladder.scope.turn - 1
    )


def test_fleets_held_read_sees_the_fleet_prior_turn_term(ladder, monkeypatch):
    ladder.bump_prior_fleet_turn()
    fleet_term = _prior_fleet_turn_generation(ladder)
    assert fleet_term > 0
    held_read_epochs: list[int] = []
    held_scores_for_scope = held_solutions.held_scores_for_scope

    def record_epoch(held_ctx, scope, *, turn):
        assert "fleet" not in held_ctx.export_services
        compute_scope = normalize_export_scope_to_compute_scope(
            scope, analytic_id=SCORES_ANALYTIC_ID, scope_key_spec=SCORES_SCOPE_KEY_SPEC
        )
        held_read_epochs.append(current_scores_epoch(held_ctx, compute_scope))
        return held_scores_for_scope(held_ctx, scope, turn=turn)

    monkeypatch.setattr(held_solutions, "held_scores_for_scope", record_epoch)
    inference = resolve_fleet_services(ladder.ctx).inference_materialization.inference
    inference.held_inference_for_scoreboard_turn(
        game_id=GAME_ID,
        perspective=ladder.scope.perspective,
        scoreboard_turn=ladder.scope.turn,
        player_id=ladder.player_id,
        turn=ladder.sample_turn,
        load_turn=ladder.ctx.load_turn,
    )

    assert held_read_epochs == [fleet_term]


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
