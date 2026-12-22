"""How a scores export sees a scheduler run's ladder against the export's scores epoch.

A ladder serves an export only when it was computed for the export's scores
epoch (``CurrentLadder``). Any other ladder (``StaleLadder``) exports as
``in_progress`` with nothing held. Probe decisions do not depend on the view.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.export_types import ExportScope
from api.analytics.military_score_inference.actions import ActionCatalog
from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
from api.analytics.military_score_inference.solver import STATUS_STOPPED
from api.analytics.scores.export_precedence import (
    is_scores_export_ensure_satisfied_from_snapshot,
    is_scores_export_in_progress_from_snapshot,
    is_scores_export_turn_evidence_closed_from_snapshot,
    resolve_scores_export,
)
from api.analytics.scores.export_services import resolve_scores_services
from api.analytics.scores.exports import build_scores_export_materialized_tree
from api.analytics.scores.scheduler_ladder_view import (
    CurrentLadder,
    StaleLadder,
    scheduler_ladder_view,
)
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID

from tests.accelerated_segment_helpers import (
    ACCELERATED_ROWS,
    REPORTED_SEGMENT_INDEX,
    ROW_WHILE_ITS_OWN_SEGMENT_SOLVES,
    TWO_SEGMENTS,
    WINDOW_SEGMENT_INDEX,
    accelerated_split_orchestration,
    orchestration_at_segment,
    window_backfill_orchestration,
)
from tests.scores_exports_helpers import (
    FRESH_SCORES_EPOCH,
    GAME_ID,
    hull_catalog_mask_branch,
    inference_solution,
    inference_target_player_id,
    materialize_scores_tree,
    minimal_scores_export_resolution_context,
    override_unlike_the_default_mask,
    perspective,
    schedule_row_with_ladder,
    scores_inference_snapshot,
    scores_query_context,
    stream_scope_for_turn,
)

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")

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


# --- A row that solves in accelerated segments ---

FINISHED_SOLUTION = inference_solution(objective_value=30)


def _materialized_tree(resolved, sample_turn, player_id):
    return build_scores_export_materialized_tree(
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


@pytest.fixture
def export_at_segment(sample_turn, scheduled_run):
    """Export the scheduled run's row while it solves one segment, its live ladder holding 40.

    Each earlier segment is finished and holds ``FINISHED_SOLUTION``.
    """
    _, run, player_id = scheduled_run
    score = next(row for row in sample_turn.scores if row.ownerid == player_id)

    def export(build_orchestration, segment_index):
        run.ladder = replace(
            run.ladder,
            orchestration=orchestration_at_segment(
                build_orchestration,
                segment_index,
                sample_turn,
                score,
                finished_solutions=(FINISHED_SOLUTION,),
            ),
        )
        run.ladder.ladder_state.catalog = ActionCatalog((), (), {})
        resolved = resolve_scores_export(
            scores_inference_snapshot(scheduler=CurrentLadder(run, run.ladder)),
            resolution_context=_resolution_context(sample_turn, player_id),
        )
        return resolved, _materialized_tree(resolved, sample_turn, player_id)

    return export


def _assert_exports_one_solution_of_segment(resolved, segment, *, objective_value):
    payload = resolved.payload
    assert resolved.decision.search_status == "in_progress"
    assert payload.solutions_held == 1
    assert [solution["objectiveValue"] for solution in payload.solutions] == [objective_value]
    constraints = payload.diagnostics["constraints"]
    assert constraints["militaryDelta2x"] == segment.military_delta_2x
    assert constraints["scoreboardDeltaSource"] == "accelerated_segment"


@pytest.mark.parametrize(("build_orchestration", "segment_index"), ROW_WHILE_ITS_OWN_SEGMENT_SOLVES)
def test_a_row_solving_its_own_segment_exports_its_live_ladder(
    export_at_segment, build_orchestration, segment_index
):
    resolved, tree = export_at_segment(build_orchestration, segment_index)

    _assert_exports_one_solution_of_segment(
        resolved, TWO_SEGMENTS[segment_index], objective_value=40
    )
    assert "tierEmissions" in tree


def test_a_backfill_row_exports_its_finished_window_while_the_reported_turn_solves(
    export_at_segment,
):
    resolved, tree = export_at_segment(window_backfill_orchestration, REPORTED_SEGMENT_INDEX)

    _assert_exports_one_solution_of_segment(
        resolved, TWO_SEGMENTS[WINDOW_SEGMENT_INDEX], objective_value=30
    )
    assert "tierEmissions" not in tree


def test_a_split_row_exports_nothing_held_while_its_window_solves(export_at_segment):
    resolved, tree = export_at_segment(accelerated_split_orchestration, WINDOW_SEGMENT_INDEX)

    assert resolved.decision.search_status == "in_progress"
    assert resolved.payload.solutions == []
    assert resolved.payload.solutions_held == 0
    assert resolved.payload.diagnostics is None
    assert "tierEmissions" not in tree


@pytest.mark.parametrize("build_orchestration", ACCELERATED_ROWS)
@pytest.mark.parametrize(
    ("segment_index", "search_status"),
    [(WINDOW_SEGMENT_INDEX, "in_progress"), (REPORTED_SEGMENT_INDEX, "stopped")],
)
def test_a_time_limit_stops_an_accelerated_row_only_on_its_last_segment(
    scheduled_run, export_at_segment, build_orchestration, segment_index, search_status
):
    _, run, _ = scheduled_run
    run.ladder.ladder_state.time_limited = True

    resolved, _ = export_at_segment(build_orchestration, segment_index)

    assert resolved.decision.search_status == search_status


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
    override = override_unlike_the_default_mask(sample_turn, player_id)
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
        tree = _materialized_tree(resolved, sample_turn, player_id)

        assert ("tierEmissions" in tree) is expected_emissions
        assert tree["hullCatalogMask"] == hull_catalog_mask_branch(sample_turn, player_id, override)


def test_an_export_after_a_mask_change_holds_nothing_from_the_old_ladder(
    scheduled_run, sample_turn
):
    scheduler, _, player_id = scheduled_run
    ctx = scores_query_context(sample_turn, scheduler=scheduler)
    before, scope = materialize_scores_tree(ctx, player_id)
    assert before["meta"]["solutionsHeld"] == 1

    override = override_unlike_the_default_mask(sample_turn, player_id)
    resolve_scores_services(ctx).mask_overrides.change(GAME_ID, player_id, override)
    ctx.invalidate_export_scope_cache(SCORES_ANALYTIC_ID, scope)
    after, _ = materialize_scores_tree(ctx, player_id)

    assert after["meta"]["searchStatus"] == "in_progress"
    assert after["meta"].get("solutionsHeld", 0) == 0
    assert after["solutions"] == []
    assert "tierEmissions" not in after
    assert "diagnostics" not in after
    assert before["hullCatalogMask"] == hull_catalog_mask_branch(sample_turn, player_id, None)
    assert after["hullCatalogMask"] == hull_catalog_mask_branch(sample_turn, player_id, override)
