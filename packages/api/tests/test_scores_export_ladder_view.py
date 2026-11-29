"""How a scores export sees a scheduler run's ladder against the export's scores epoch.

A ladder serves an export only when it was computed for the export's scores
epoch (``CurrentLadder``). Any other ladder (``StaleLadder``) exports as
``in_progress`` with nothing held. Probe decisions do not depend on the view.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.export_types import ExportScope
from api.analytics.military_score_inference.hull_catalog_mask import resolve_hull_catalog_mask
from api.analytics.military_score_inference.inference_scheduler import (
    InferenceRowScheduler,
    reset_inference_row_scheduler_for_tests,
)
from api.analytics.military_score_inference.solver import STATUS_STOPPED
from api.analytics.scores.export_precedence import (
    is_scores_export_ensure_satisfied_from_snapshot,
    is_scores_export_in_progress_from_snapshot,
    is_scores_export_turn_evidence_closed_from_snapshot,
    resolve_scores_export,
)
from api.analytics.scores.export_services import resolve_scores_services
from api.analytics.scores.export_snapshot import (
    CurrentLadder,
    StaleLadder,
    scheduler_ladder_view,
)
from api.analytics.scores.exports import build_scores_export_materialized_tree
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID

from tests.scores_exports_helpers import (
    FRESH_SCORES_EPOCH,
    GAME_ID,
    inference_solution,
    inference_target_player_id,
    materialize_scores_tree,
    minimal_scores_export_resolution_context,
    perspective,
    schedule_row_with_ladder,
    scores_inference_snapshot,
    scores_query_context,
    stream_scope_for_turn,
)

STEP_DIAGNOSTICS = [
    {
        "policyStepId": "full_components",
        "policyStepIndex": 0,
        "durationMs": 1.0,
        "newlyAdmittedCount": 1,
        "newlyAdmitted": [],
    }
]


@pytest.fixture
def scheduled_run(sample_turn):
    """A scheduler run whose ladder holds one solution and step diagnostics at the fresh epoch."""
    reset_inference_row_scheduler_for_tests()
    scheduler = InferenceRowScheduler(worker_count=0)
    player_id = inference_target_player_id(sample_turn)
    schedule_row_with_ladder(
        scheduler,
        sample_turn,
        player_id,
        merged_solutions=[inference_solution(objective_value=40)],
    )
    run = scheduler.row_run_for_player(stream_scope_for_turn(sample_turn), player_id)
    assert run is not None
    run.ladder.ladder_state.step_diagnostics = list(STEP_DIAGNOSTICS)
    run.ladder.ladder_state.last_diagnostics = {"source": "scheduler_ladder"}
    return scheduler, run, player_id


def _mask_branch(sample_turn, player_id, override) -> dict[str, list[int]]:
    resolved = resolve_hull_catalog_mask(sample_turn, player_id, user_enabled_hull_ids=override)
    return {"enabledHullIds": sorted(resolved.effective_enabled_hull_ids)}


def _override_unlike_the_default(sample_turn, player_id) -> frozenset[int]:
    """An override whose effective mask differs from the player's default mask."""
    default = resolve_hull_catalog_mask(sample_turn, player_id, user_enabled_hull_ids=None)
    override = frozenset({min(default.effective_enabled_hull_ids)})
    assert _mask_branch(sample_turn, player_id, override) != _mask_branch(
        sample_turn, player_id, None
    )
    return override


def _resolution_context(sample_turn, player_id):
    return minimal_scores_export_resolution_context(sample_turn, player_id=player_id)


# --- The view ---


def test_a_ladder_at_the_export_epoch_is_current_and_carries_the_ladder_read(scheduled_run):
    _, run, _ = scheduled_run
    ladder = run.ladder

    view = scheduler_ladder_view(run, FRESH_SCORES_EPOCH)

    assert view == CurrentLadder(run, ladder)
    assert view.ladder is ladder


@pytest.mark.parametrize("ladder_epoch", [None, FRESH_SCORES_EPOCH + 1])
def test_a_ladder_from_another_epoch_or_never_claimed_is_stale(scheduled_run, ladder_epoch):
    _, run, _ = scheduled_run
    run.ladder = replace(run.ladder, scores_epoch=ladder_epoch)

    assert scheduler_ladder_view(run, FRESH_SCORES_EPOCH) == StaleLadder(run)


# --- Precedence and payload ---


def test_a_stale_ladder_exports_in_progress_with_nothing_held(sample_turn, scheduled_run):
    _, run, player_id = scheduled_run
    run.ladder.ladder_state.last_status = STATUS_STOPPED
    snapshot = scores_inference_snapshot(scheduler=StaleLadder(run))

    resolved = resolve_scores_export(
        snapshot, resolution_context=_resolution_context(sample_turn, player_id)
    )

    assert resolved.decision.branch == "scheduler"
    assert resolved.decision.search_status == "in_progress"
    assert resolved.payload.solutions == []
    assert resolved.payload.diagnostics is None
    assert resolved.payload.solutions_held == 0


def test_a_current_ladder_exports_its_held_solutions_and_diagnostics(sample_turn, scheduled_run):
    _, run, player_id = scheduled_run
    snapshot = scores_inference_snapshot(scheduler=CurrentLadder(run, run.ladder))

    resolved = resolve_scores_export(
        snapshot, resolution_context=_resolution_context(sample_turn, player_id)
    )

    assert resolved.decision.search_status == "in_progress"
    assert resolved.payload.solutions_held == 1
    assert [solution["objectiveValue"] for solution in resolved.payload.solutions] == [40]
    assert resolved.payload.diagnostics is not None
    assert resolved.payload.diagnostics["solver"]["source"] == "scheduler_ladder"


@pytest.mark.parametrize("view_kind", [CurrentLadder, StaleLadder])
def test_a_global_pause_wins_over_either_view(sample_turn, scheduled_run, view_kind):
    _, run, player_id = scheduled_run
    view = CurrentLadder(run, run.ladder) if view_kind is CurrentLadder else StaleLadder(run)
    snapshot = scores_inference_snapshot(scheduler=view, globally_paused=True)

    resolved = resolve_scores_export(
        snapshot, resolution_context=_resolution_context(sample_turn, player_id)
    )

    assert resolved.decision.search_status == "paused"


def test_probe_decisions_do_not_depend_on_the_view(sample_turn, scheduled_run):
    _, run, player_id = scheduled_run
    context = _resolution_context(sample_turn, player_id)
    decisions = []
    for view in (CurrentLadder(run, run.ladder), StaleLadder(run)):
        snapshot = scores_inference_snapshot(scheduler=view)
        decisions.append(
            (
                is_scores_export_ensure_satisfied_from_snapshot(
                    snapshot, resolution_context=context
                ),
                is_scores_export_in_progress_from_snapshot(snapshot, resolution_context=context),
                is_scores_export_turn_evidence_closed_from_snapshot(
                    snapshot, resolution_context=context
                ),
            )
        )

    assert decisions == [(True, True, False), (True, True, False)]


# --- The materialized tree ---


def test_a_stale_ladder_tree_has_no_tier_emissions_and_the_snapshots_mask(
    sample_turn, scheduled_run
):
    _, run, player_id = scheduled_run
    override = _override_unlike_the_default(sample_turn, player_id)
    for view, expected_emissions in (
        (CurrentLadder(run, run.ladder), True),
        (StaleLadder(run), False),
    ):
        snapshot = scores_inference_snapshot(scheduler=view)
        snapshot = replace(
            snapshot, mask_snapshot=replace(snapshot.mask_snapshot, user_override=override)
        )
        resolved = resolve_scores_export(
            snapshot, resolution_context=_resolution_context(sample_turn, player_id)
        )
        tree = build_scores_export_materialized_tree(
            resolved,
            ExportScope(
                game_id=GAME_ID,
                perspective=perspective(sample_turn),
                turn=sample_turn.settings.turn,
                player_id=player_id,
            ),
            player_id=player_id,
            turn=sample_turn,
        )

        assert ("tierEmissions" in tree) is expected_emissions
        assert tree["hullCatalogMask"] == _mask_branch(sample_turn, player_id, override)


def test_an_export_after_a_mask_change_holds_nothing_from_the_old_ladder(
    scheduled_run, sample_turn
):
    scheduler, _, player_id = scheduled_run
    ctx = scores_query_context(sample_turn, scheduler=scheduler)
    before, scope = materialize_scores_tree(ctx, player_id)
    assert before["meta"]["solutionsHeld"] == 1

    override = _override_unlike_the_default(sample_turn, player_id)
    resolve_scores_services(ctx).mask_overrides.change(GAME_ID, player_id, override)
    ctx.invalidate_export_scope_cache(SCORES_ANALYTIC_ID, scope)
    after, _ = materialize_scores_tree(ctx, player_id)

    assert after["meta"]["searchStatus"] == "in_progress"
    assert after["meta"].get("solutionsHeld", 0) == 0
    assert after["solutions"] == []
    assert "tierEmissions" not in after
    assert "diagnostics" not in after
    assert before["hullCatalogMask"] == _mask_branch(sample_turn, player_id, None)
    assert after["hullCatalogMask"] == _mask_branch(sample_turn, player_id, override)
