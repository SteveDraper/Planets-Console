"""A root its walk passes but its persistence policy fails, on the production DAG.

The walk's catalog check passes a scores scope while a ``REGISTERED`` RowRun
holds it with no node (the scheduler branch), or while an ensure-ephemeral
admission skip stands in for its row. The root's own ``PersistencePolicy`` is
not satisfied in either, so its walk is forced: the root is planned with its
dependency edges and runs.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator

import pytest
from api.analytics.export_types import ExportScope, ExportScopeOverrides
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.military_score_inference.inference_scheduler import (
    BackgroundRegistration,
    InferenceRowScheduler,
)
from api.analytics.military_score_inference.inference_stream_rows import (
    ImmediateRowAdmission,
    immediate_row_inference_events,
)
from api.analytics.military_score_inference.inference_table_stream_connect_policy import (
    InferenceTableStreamConnectPolicy,
)
from api.analytics.scores.tier_row_run_registry import get_row_run_for_scope
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute import ComputeRequest
from api.compute.export_ensure import admit_export_scope_at_background
from api.compute.scope import ComputeScope

from tests.production_dag_harness import (
    STREAM_TURN,
    WAIT_SECONDS,
    ProductionDag,
    build_production_dag,
    wait_until,
)
from tests.production_dag_streams import is_compute_settled, run_until
from tests.scores_exports_helpers import schedule_connect_row
from tests.turn_stored_harness_helpers import GAME_ID, PERSPECTIVE

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")

PRIOR_TURN = STREAM_TURN - 1


@pytest.fixture
def dag(sample_turn, monkeypatch) -> Iterator[ProductionDag]:
    yield from build_production_dag(sample_turn, monkeypatch)


def _run_until_settled(dag: ProductionDag) -> None:
    run_until(dag, lambda: is_compute_settled(dag))


def _finalize_prior_fleet_on_the_walk(dag: ProductionDag) -> None:
    """Make the prior turn's fleet chain final on the walk, which stores the player's mark."""
    with dag.orchestrator.permit_turn_fetch():
        dag.orchestrator.submit(dag.request(FLEET_ANALYTIC_ID, PRIOR_TURN))
    _run_until_settled(dag)
    assert dag.is_mark_stored()
    dag.executed_steps.clear()


def _register_background_scores_run(dag: ProductionDag) -> str:
    """Register a scores RowRun at the stream turn that no stream owns and nothing submits."""
    turn = dag.game.turns.turn_at(STREAM_TURN)
    plan, registration = schedule_connect_row(
        dag.scores_scheduler,
        score=next(row for row in turn.scores if row.ownerid == dag.player_id),
        turn=turn,
        player_id=dag.player_id,
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        query_context=dag.game.query_context(STREAM_TURN),
    )
    assert isinstance(registration, BackgroundRegistration)
    return plan.session.run_id


def _admit_scores(dag: ProductionDag) -> None:
    """Admit scores at the stream turn for the harness player, as MCP does."""
    outcome = admit_export_scope_at_background(
        dag.game.query_context(STREAM_TURN),
        SCORES_ANALYTIC_ID,
        ExportScopeOverrides(player_id=dag.player_id),
    )
    assert outcome == "accepted"


def _assert_walk_passes_and_policy_fails(dag: ProductionDag, ctx, scope: ComputeScope) -> None:
    catalog = ctx.export_registry[scope.analytic_id]
    export_scope = ExportScope(
        game_id=scope.game_id,
        perspective=scope.perspective,
        turn=scope.turn,
        player_id=scope.player_id,
    )
    assert catalog.is_ensure_satisfied(ctx, export_scope)
    policy = dag.orchestrator._compute_registry[scope.analytic_id].persistence_policy
    assert not policy.is_satisfied(ctx, scope)


# --- T3: an MCP admit of a scores scope its background run holds ---


def test_an_mcp_admit_runs_the_scores_root_its_background_run_holds(dag):
    """The admit's node claims the background run and solves it, on the walk.

    The forced root is offered to its on-walk root plan, which keeps the
    stored mark: the plan's earliest turn is already inside it.
    """
    _finalize_prior_fleet_on_the_walk(dag)
    mark_before = dag.fleet.evidence_mark(GAME_ID, PERSPECTIVE, dag.player_id)
    run_id = _register_background_scores_run(dag)
    scope = dag.scope(SCORES_ANALYTIC_ID, STREAM_TURN)
    assert scope not in dag.orchestrator.nodes
    _assert_walk_passes_and_policy_fails(dag, dag.game.query_context(STREAM_TURN), scope)

    _admit_scores(dag)
    _run_until_settled(dag)

    node = dag.orchestrator.nodes[scope]
    assert dag.executed_steps == [(scope, "tier_solve")]
    assert node.state == "complete"
    assert node.result_wire["runId"] == run_id
    assert node.submission_open.on_walk is True
    assert get_row_run_for_scope(scope) is None
    assert dag.is_mark_stored()
    assert dag.fleet.evidence_mark(GAME_ID, PERSPECTIVE, dag.player_id) == mark_before


# --- T6: with Backfill on, the forced root waits on its unsatisfied prior fleet ---


def test_a_forced_scores_root_runs_after_its_unsatisfied_prior_fleet(dag):
    _register_background_scores_run(dag)
    scope = dag.scope(SCORES_ANALYTIC_ID, STREAM_TURN)
    prior_fleet = dag.scope(FLEET_ANALYTIC_ID, PRIOR_TURN)

    _admit_scores(dag)

    assert dag.orchestrator.nodes[scope].dependency_scopes == (prior_fleet,)
    _run_until_settled(dag)
    ran = [step_scope for step_scope, _step_kind in dag.executed_steps]
    assert ran.index(scope) > max(
        index for index, step_scope in enumerate(ran) if step_scope == prior_fleet
    )
    assert dag.orchestrator.nodes[scope].state == "complete"


# --- T7: an ensure-ephemeral admission skip with no row ---


def test_a_forced_root_writes_an_ephemeral_admission_skip_row(dag):
    """An admission skip stands in for its row only on this context.

    The walk's probe reads that ensure-ephemeral skip; the policy reads the
    missing row. The forced root's ``materialize`` writes the row, so its
    ``tier_solve`` is short-circuited as satisfied instead of running.
    """
    dag.set_backfill_earlier_turns(False)
    ctx = dag.game.query_context(STREAM_TURN)
    turn = dag.game.turns.turn_at(STREAM_TURN)
    # The perspective's player is not on this game's scoreboard: an admission skip.
    skipped_player = PERSPECTIVE
    scope = ComputeScope(
        analytic_id=SCORES_ANALYTIC_ID,
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        turn=STREAM_TURN,
        player_id=skipped_player,
    )
    immediate = immediate_row_inference_events(
        turn, skipped_player, perspective=PERSPECTIVE, load_scoreboard_turn=ctx.load_turn
    )
    assert immediate is not None
    ctx.record_ensure_ephemeral(
        SCORES_ANALYTIC_ID,
        ExportScope(
            game_id=GAME_ID, perspective=PERSPECTIVE, turn=STREAM_TURN, player_id=skipped_player
        ),
        ImmediateRowAdmission(events=immediate),
    )
    _assert_walk_passes_and_policy_fails(dag, ctx, scope)
    short_circuits_before = dag.orchestrator.metrics.satisfaction_short_circuits

    with dag.orchestrator.permit_turn_fetch():
        dag.orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope))
    _run_until_settled(dag)

    row = dag.scores_rows.get_row(GAME_ID, PERSPECTIVE, STREAM_TURN, skipped_player)
    assert row is not None
    assert row.status == "player_not_found"
    node = dag.orchestrator.nodes[scope]
    assert node.state == "complete"
    assert node.error is None
    assert dag.orchestrator.metrics.satisfaction_short_circuits == short_circuits_before + 1
    assert (scope, "tier_solve") not in dag.executed_steps


# --- T5: an MCP admit during a scores stream's connect ---


def test_an_mcp_admit_during_connect_is_joined_by_the_streams_accept(dag, monkeypatch):
    """The admit's node claims the stream's run; the accept joins it; the row gets one terminal."""
    _finalize_prior_fleet_on_the_walk(dag)
    scope = dag.scope(SCORES_ANALYTIC_ID, STREAM_TURN)
    admitted_generations: list[int] = []
    real_run_admission_submit = InferenceTableStreamConnectPolicy.run_admission_submit

    def admit_then_accept(policy, attempt, dispatch) -> None:
        _admit_scores(dag)
        admitted_generations.append(dag.orchestrator.nodes[scope].execution_generation)
        real_run_admission_submit(policy, attempt, dispatch)

    monkeypatch.setattr(
        InferenceTableStreamConnectPolicy, "run_admission_submit", admit_then_accept
    )

    dag.open_stream()
    _run_until_settled(dag)
    run_id = dag.bound_run_id()
    dag.end_stream_once_its_row_is_read()

    node = dag.orchestrator.nodes[scope]
    assert [node.execution_generation] == admitted_generations
    assert node.state == "complete"
    assert node.result_wire["runId"] == run_id
    assert [terminal["type"] for terminal in dag.stream.terminals_after(0)] == ["complete"]


def test_an_accept_that_submits_after_the_admitted_run_completed_joins_its_node(dag, monkeypatch):
    """The accept reads its run live, then submits only once the admit's node has completed it.

    The accept joins that completed node instead of replacing it with a fresh
    execution, and the row still gets one terminal.
    """
    _finalize_prior_fleet_on_the_walk(dag)
    scope = dag.scope(SCORES_ANALYTIC_ID, STREAM_TURN)
    admitted_generations: list[int] = []
    accept_submitted = threading.Event()
    real_run_admission_submit = InferenceTableStreamConnectPolicy.run_admission_submit
    real_submit_tier_solve = InferenceRowScheduler._submit_tier_solve

    def admit_then_accept(policy, attempt, dispatch) -> None:
        _admit_scores(dag)
        admitted_generations.append(dag.orchestrator.nodes[scope].execution_generation)
        real_run_admission_submit(policy, attempt, dispatch)

    def submit_once_the_admitted_node_completed(scheduler, binding, root_scope, *, session):
        wait_until(lambda: dag.orchestrator.nodes[root_scope].state == "complete")
        real_submit_tier_solve(scheduler, binding, root_scope, session=session)
        accept_submitted.set()

    monkeypatch.setattr(
        InferenceTableStreamConnectPolicy, "run_admission_submit", admit_then_accept
    )
    monkeypatch.setattr(
        InferenceRowScheduler, "_submit_tier_solve", submit_once_the_admitted_node_completed
    )

    dag.open_stream()
    _run_until_settled(dag)
    assert accept_submitted.wait(timeout=WAIT_SECONDS)
    _run_until_settled(dag)
    run_id = dag.bound_run_id()
    dag.end_stream_once_its_row_is_read()

    node = dag.orchestrator.nodes[scope]
    assert [node.execution_generation] == admitted_generations
    assert dag.executed_steps == [(scope, "tier_solve")]
    assert node.result_wire["runId"] == run_id
    assert [terminal["type"] for terminal in dag.stream.terminals_after(0)] == ["complete"]
