"""Shared helpers for scores row-lifecycle cancel / detach / preempt tests."""

from __future__ import annotations

import queue
import threading
import time

from api.analytics import export_turn_fill
from api.analytics.export_dependency_walk import (
    DependencyWalkResult,
    PendingEnsure,
    walk_dependency_tree,
)
from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
from api.analytics.military_score_inference.inference_stream_domain_events import RowComplete
from api.analytics.military_score_inference.inference_stream_rows import (
    ScheduledInferenceRow,
    ScheduleRowAdmission,
)
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.military_score_inference.inference_stream_session import (
    InferenceRowStreamSession,
)
from api.analytics.military_score_inference.inference_table_stream_controller import (
    InferenceTableStreamController,
)
from api.analytics.military_score_inference.search_effort import DEFAULT_SEARCH_EFFORT_LEVEL
from api.analytics.military_score_inference.tier_ladder_registration import (
    StreamBoundRegistration,
)
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.models.game import Score, TurnInfo
from api.services.inference_row_persistence_service import InferenceRowPersistenceService

from tests.inference_observation_helpers import reported_row_observation
from tests.scores_exports_helpers import (
    minimal_stream_query_context,
    schedule_connect_row,
)
from tests.table_stream_test_helpers import install_scheduled_row


def score_for_player(turn: TurnInfo, player_id: int) -> Score:
    return next(row for row in turn.scores if row.ownerid == player_id)


def schedule_row_admission(turn: TurnInfo, player_id: int) -> ScheduleRowAdmission:
    """The admission ``resolve_row_stream_admission`` gives a row that must solve at ``turn``."""
    return ScheduleRowAdmission(
        score=score_for_player(turn, player_id), turn=turn, improves_stored_row=False
    )


def _session_for_player(
    sample_turn,
    *,
    player_id: int,
    game_id: int = 628580,
    perspective: int = 1,
) -> InferenceRowStreamSession:
    score = score_for_player(sample_turn, player_id)
    return InferenceRowStreamSession(
        player_id=player_id,
        observation=reported_row_observation(score, sample_turn),
        turn=sample_turn,
        game_id=game_id,
        perspective=perspective,
        turn_number=sample_turn.settings.turn,
        query_context=minimal_stream_query_context(
            sample_turn,
            game_id=game_id,
            perspective=perspective,
        ),
    )


def stream_scope(sample_turn) -> InferenceStreamScope:
    return InferenceStreamScope(
        game_id=628580,
        perspective=1,
        turn_number=sample_turn.settings.turn,
    )


def schedule_player_row(
    scheduler: InferenceRowScheduler,
    sample_turn,
    *,
    player_id: int,
    stream_token: str,
) -> ScheduledInferenceRow:
    score = score_for_player(sample_turn, player_id)
    plan, registration = schedule_connect_row(
        scheduler,
        score=score,
        turn=sample_turn,
        player_id=player_id,
        game_id=628580,
        perspective=1,
        stream_token=stream_token,
        query_context=minimal_stream_query_context(sample_turn),
    )
    # A submit-deferred scheduler's registration has no submit to run.
    if isinstance(registration, StreamBoundRegistration):
        registration.admission_submit.accept()
    return ScheduledInferenceRow(player_id=player_id, session=plan.session)


def open_table_stream_controller(
    sample_turn,
    scheduler: InferenceRowScheduler,
    player_ids: tuple[int, ...],
    *,
    persistence: InferenceRowPersistenceService | None = None,
) -> InferenceTableStreamController:
    """A controller for ``sample_turn``'s stream scope, begun on ``scheduler``; not attached.

    Its host-turn reload returns ``sample_turn``.
    """
    scope = stream_scope(sample_turn)
    return InferenceTableStreamController(
        scope=scope,
        stream_token=scheduler.begin_scope(scope),
        turn=sample_turn,
        reload_host_turn=lambda: sample_turn,
        player_ids=player_ids,
        scheduler=scheduler,
        game_id=628580,
        perspective=1,
        persistence=persistence,
        query_context=minimal_stream_query_context(sample_turn),
        search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
    )


def attach_active_table_stream(
    sample_turn,
    scheduler: InferenceRowScheduler,
    player_ids: tuple[int, ...],
) -> tuple[
    InferenceTableStreamController,
    dict[int, ScheduledInferenceRow],
    threading.Event,
]:
    controller = open_table_stream_controller(sample_turn, scheduler, player_ids)

    for player_id in player_ids:
        scheduled = schedule_player_row(
            scheduler,
            sample_turn,
            player_id=player_id,
            stream_token=controller.stream_token,
        )
        install_scheduled_row(controller, player_id, scheduled)

    controller.attach()
    return (
        controller,
        controller.scheduled_rows,
        controller.wake_multiplex,
    )


def _wait_until(predicate, *, timeout_seconds: float = 2.0) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition not met before timeout")


def wait_for_row_complete(session: InferenceRowStreamSession) -> RowComplete:
    """Read ``session``'s queue until a ``RowComplete`` arrives; return it."""
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        try:
            event = session.event_queue.get(timeout=0.05)
        except queue.Empty:
            continue
        if isinstance(event, RowComplete):
            return event
    raise AssertionError(f"run {session.run_id} reached no RowComplete")


def _patch_scores_dag_without_fleet_deps(monkeypatch) -> None:
    """Isolate scores RowRun from fleet ``ENSURE_DEPENDENCIES``.

    A walk of a scores root queues that root alone, with no edges, so the plan
    has none either. A single-turn fixture then demand-loads no
    ``fleet@T-1``. A root of any other analytic is walked for real.
    """

    def scores_root_alone(ctx, analytic_id, scope, **kwargs) -> DependencyWalkResult:
        if analytic_id != SCORES_ANALYTIC_ID:
            return walk_dependency_tree(ctx, analytic_id, scope, **kwargs)
        catalog = ctx.export_registry[SCORES_ANALYTIC_ID]
        return DependencyWalkResult(
            pending_ensure=[PendingEnsure(analytic_id, scope, catalog, dependencies=())]
        )

    monkeypatch.setattr(export_turn_fill, "walk_dependency_tree", scores_root_alone)
