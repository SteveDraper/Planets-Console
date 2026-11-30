"""``enqueue_tier_ladder`` decides stream ownership once and always registers the RowRun."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace

import pytest
from api.analytics.export_types import ExportScope
from api.analytics.military_score_inference.inference_scheduler import (
    InferenceRowScheduler,
    TierLadderRegistration,
)
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.military_score_inference.inference_table_stream_controller import (
    InferenceTableStreamController,
)
from api.analytics.military_score_inference.inference_table_stream_registry import (
    reset_inference_table_stream_registry_for_tests,
)
from api.analytics.scores.compute_orchestration import build_scores_tier_solve_job_wire
from api.analytics.scores.export_snapshot import scores_inference_stream_scope
from api.analytics.scores.exports import admit_scores_export_work
from api.analytics.scores.tier_row_run_registry import retained_row_run_ids_for_tests
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute.scope import ComputeScope
from api.compute.wire import DependencyOutputs
from api.streaming.table_stream.row_run_admission import RowRunPhase

from tests.export_chain_test_fixtures import export_chain_query_context
from tests.scores_exports_helpers import (
    GAME_ID,
    inference_target_player_id,
    minimal_stream_query_context,
)
from tests.scores_row_lifecycle_test_helpers import _session_for_player, schedule_row_admission
from tests.submission_open_helpers import explicit_submission_open, live_execution

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")

PERSPECTIVE = 1


@pytest.fixture(autouse=True)
def _clean_registries() -> Iterator[None]:
    reset_inference_table_stream_registry_for_tests()
    yield
    reset_inference_table_stream_registry_for_tests()


def _stream_scope(sample_turn, *, perspective: int = PERSPECTIVE) -> InferenceStreamScope:
    return InferenceStreamScope(
        game_id=GAME_ID,
        perspective=perspective,
        turn_number=sample_turn.settings.turn,
    )


def _record_background_generations(
    monkeypatch: pytest.MonkeyPatch,
    scheduler: InferenceRowScheduler,
) -> list[ComputeScope]:
    """Scopes whose node execution a background registration remembers for ``cancel_run``."""
    remembered: list[ComputeScope] = []
    monkeypatch.setattr(
        scheduler,
        "_remember_execution_generation_for_scope",
        lambda root_scope, **_kwargs: remembered.append(root_scope),
    )
    return remembered


def _record_tier_submits(
    monkeypatch: pytest.MonkeyPatch,
    scheduler: InferenceRowScheduler,
) -> list[ComputeScope]:
    submitted: list[ComputeScope] = []
    monkeypatch.setattr(
        scheduler,
        "_submit_tier_solve",
        lambda _binding, root_scope: submitted.append(root_scope),
    )
    return submitted


class _InjectedFailure(RuntimeError):
    pass


def _fail_at(monkeypatch: pytest.MonkeyPatch, owner: object, name: str) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise _InjectedFailure(name)

    monkeypatch.setattr(owner, name, fail)


def _assert_nothing_registered(scheduler: InferenceRowScheduler) -> None:
    assert scheduler._runs == {}
    assert retained_row_run_ids_for_tests() == frozenset()


def _switch_scope_before_enqueue(
    monkeypatch: pytest.MonkeyPatch,
    scheduler: InferenceRowScheduler,
    switch_to: InferenceStreamScope,
) -> None:
    """Another stream takes the scheduler between the caller's token and the enqueue."""
    enqueue = scheduler.enqueue_tier_ladder

    def switch_then_enqueue(session, **kwargs) -> TierLadderRegistration:
        scheduler.begin_scope(switch_to)
        return enqueue(session, **kwargs)

    monkeypatch.setattr(scheduler, "enqueue_tier_ladder", switch_then_enqueue)


def test_an_owning_stream_token_binds_the_run(sample_turn, monkeypatch):
    scheduler = InferenceRowScheduler()
    remembered = _record_background_generations(monkeypatch, scheduler)
    submitted = _record_tier_submits(monkeypatch, scheduler)
    token = scheduler.begin_scope(_stream_scope(sample_turn))
    session = _session_for_player(sample_turn, player_id=sample_turn.scores[1].ownerid)

    registration = scheduler.enqueue_tier_ladder(session, stream_token=token)
    scheduler.accept_pending_run(session.run_id)

    assert registration is TierLadderRegistration.STREAM_BOUND
    assert remembered == []
    assert submitted == [scheduler._runs[session.run_id].root_scope]


def test_no_stream_registers_a_background_run_and_remembers_its_scope(sample_turn, monkeypatch):
    scheduler = InferenceRowScheduler()
    remembered = _record_background_generations(monkeypatch, scheduler)
    session = _session_for_player(sample_turn, player_id=sample_turn.scores[1].ownerid)

    registration = scheduler.enqueue_tier_ladder(session)

    assert registration is TierLadderRegistration.BACKGROUND
    assert remembered == [scheduler._runs[session.run_id].root_scope]


@pytest.mark.parametrize("is_stream_paused", [False, True], ids=["running", "paused"])
def test_no_token_registers_a_background_run_while_a_stream_at_another_turn_is_active(
    make_inference_scheduler, sample_turn, monkeypatch, is_stream_paused
):
    scheduler = make_inference_scheduler()
    remembered = _record_background_generations(monkeypatch, scheduler)
    submitted = _record_tier_submits(monkeypatch, scheduler)
    other_turn = replace(_stream_scope(sample_turn), turn_number=sample_turn.settings.turn + 1)
    scheduler.begin_scope(other_turn)
    if is_stream_paused:
        scheduler.pause_globally(other_turn)
    session = _session_for_player(sample_turn, player_id=sample_turn.scores[1].ownerid)

    registration = scheduler.enqueue_tier_ladder(session)
    scheduler.accept_pending_run(session.run_id)

    assert registration is TierLadderRegistration.BACKGROUND
    assert remembered == [scheduler._runs[session.run_id].root_scope]
    assert scheduler._stream_bindings == {}
    assert submitted == []


def test_a_paused_streams_run_is_stream_bound_and_its_accept_submits(
    make_inference_scheduler, sample_turn, monkeypatch
):
    scheduler = make_inference_scheduler()
    remembered = _record_background_generations(monkeypatch, scheduler)
    submitted = _record_tier_submits(monkeypatch, scheduler)
    scope = _stream_scope(sample_turn)
    token = scheduler.begin_scope(scope)
    scheduler.pause_globally(scope)
    session = _session_for_player(sample_turn, player_id=sample_turn.scores[1].ownerid)

    registration = scheduler.enqueue_tier_ladder(session, stream_token=token)
    scheduler.accept_pending_run(session.run_id)

    assert registration is TierLadderRegistration.STREAM_BOUND
    assert remembered == []
    assert submitted == [scheduler._runs[session.run_id].root_scope]


@pytest.mark.parametrize("is_stream_first", [True, False], ids=["stream-first", "background-first"])
def test_the_owning_streams_run_holds_the_scope_index_whatever_registers_first(
    sample_turn, monkeypatch, is_stream_first
):
    scheduler = InferenceRowScheduler()
    _record_background_generations(monkeypatch, scheduler)
    scope = _stream_scope(sample_turn)
    token = scheduler.begin_scope(scope)
    player_id = sample_turn.scores[1].ownerid
    stream_session = _session_for_player(sample_turn, player_id=player_id)
    background_session = _session_for_player(sample_turn, player_id=player_id)
    registrations = [
        lambda: scheduler.enqueue_tier_ladder(stream_session, stream_token=token),
        lambda: scheduler.enqueue_tier_ladder(background_session),
    ]

    for register in registrations if is_stream_first else reversed(registrations):
        register()

    assert scheduler.row_run_for_player(scope, player_id).run_id == stream_session.run_id
    assert set(scheduler._runs) == {stream_session.run_id, background_session.run_id}


def test_a_submit_deferred_scheduler_only_registers_the_run(sample_turn, monkeypatch):
    scheduler = InferenceRowScheduler(defer_orchestrator_submit=True)
    remembered = _record_background_generations(monkeypatch, scheduler)
    token = scheduler.begin_scope(_stream_scope(sample_turn))
    session = _session_for_player(sample_turn, player_id=sample_turn.scores[1].ownerid)

    registration = scheduler.enqueue_tier_ladder(session, stream_token=token)

    assert registration is TierLadderRegistration.SUBMIT_DEFERRED
    assert remembered == []
    assert scheduler.row_run_for_player(_stream_scope(sample_turn), session.player_id) is not None


def test_connect_admission_that_loses_the_scope_registers_one_background_run(
    sample_turn,
    monkeypatch,
):
    scheduler = InferenceRowScheduler()
    remembered = _record_background_generations(monkeypatch, scheduler)
    submitted = _record_tier_submits(monkeypatch, scheduler)
    player_id = inference_target_player_id(sample_turn)
    scope = _stream_scope(sample_turn)
    stream_token = scheduler.begin_scope(scope)
    controller = InferenceTableStreamController(
        scope=scope,
        stream_token=stream_token,
        turn=sample_turn,
        player_ids=(player_id,),
        scheduler=scheduler,
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        query_context=minimal_stream_query_context(sample_turn),
    )
    _switch_scope_before_enqueue(
        monkeypatch,
        scheduler,
        replace(scope, turn_number=scope.turn_number - 1),
    )

    dispatch = controller.dispatch_admission(
        player_id, schedule_row_admission(sample_turn, player_id)
    )

    assert dispatch.schedule_failed
    assert dispatch.scheduled is None
    run = scheduler.row_run_for_player(scope, player_id)
    assert run is not None
    assert run.phase is RowRunPhase.REGISTERED
    assert list(scheduler._runs) == [run.run_id]
    assert controller.scheduled_rows == {}
    assert remembered == [scheduler._runs[run.run_id].root_scope]
    scheduler.accept_pending_run(run.run_id)
    assert submitted == []


def test_admit_whose_stream_token_loses_the_scope_still_runs_the_hop(
    sample_turn,
    persistence,
    monkeypatch,
):
    scheduler = InferenceRowScheduler()
    remembered = _record_background_generations(monkeypatch, scheduler)
    player_id = inference_target_player_id(sample_turn)
    ctx = export_chain_query_context(
        sample_turn,
        persistence=persistence,
        scheduler=scheduler,
        seed_fleet_prerequisites_for=player_id,
    )
    scope = ComputeScope(
        analytic_id=SCORES_ANALYTIC_ID,
        game_id=GAME_ID,
        perspective=sample_turn.player.id,
        turn=sample_turn.settings.turn,
        player_id=player_id,
    )
    export_scope = ExportScope(
        game_id=scope.game_id,
        perspective=scope.perspective,
        turn=scope.turn,
        player_id=player_id,
    )
    stream_scope = scores_inference_stream_scope(export_scope)
    stream_token = scheduler.begin_scope(stream_scope)
    ctx = replace(
        ctx,
        export_services={
            **ctx.export_services,
            "scores": replace(
                ctx.export_services["scores"],
                resolve_stream_token=lambda _scope: stream_token,
            ),
        },
    )
    _switch_scope_before_enqueue(
        monkeypatch,
        scheduler,
        replace(stream_scope, turn_number=stream_scope.turn_number - 1),
    )

    assert admit_scores_export_work(
        ctx,
        export_scope,
        backfill_earlier_turns=ctx.backfill_earlier_turns_enabled(),
    )

    run = scheduler.row_run_for_player(stream_scope, player_id)
    assert run is not None
    assert run.phase is RowRunPhase.REGISTERED
    assert remembered == [scope]

    wire = build_scores_tier_solve_job_wire(
        scope,
        dependency_outputs=DependencyOutputs(),
        ctx=ctx,
        submission_open=explicit_submission_open(),
        execution_generation=1,
        is_execution_live=live_execution,
    )

    assert wire["runId"] == run.run_id


@pytest.mark.parametrize("is_stream_bound", [True, False], ids=["stream-bound", "background"])
def test_a_failure_at_ensure_registered_leaves_nothing_registered(sample_turn, is_stream_bound):
    scheduler = InferenceRowScheduler()
    token = scheduler.begin_scope(_stream_scope(sample_turn))
    session = _session_for_player(sample_turn, player_id=sample_turn.scores[1].ownerid)

    with pytest.MonkeyPatch.context() as monkeypatch:
        _fail_at(monkeypatch, scheduler._orchestrator_attachment, "ensure_registered")
        with pytest.raises(_InjectedFailure):
            scheduler.enqueue_tier_ladder(session, stream_token=token if is_stream_bound else None)

    _assert_nothing_registered(scheduler)


def test_a_failure_building_the_stream_binding_leaves_nothing_registered(sample_turn, monkeypatch):
    scheduler = InferenceRowScheduler()
    token = scheduler.begin_scope(_stream_scope(sample_turn))
    session = _session_for_player(sample_turn, player_id=sample_turn.scores[1].ownerid)
    _fail_at(monkeypatch, scheduler, "_binding_for_stream_locked")

    with pytest.raises(_InjectedFailure):
        scheduler.enqueue_tier_ladder(session, stream_token=token)

    _assert_nothing_registered(scheduler)


@pytest.mark.parametrize("is_stream_bound", [True, False], ids=["stream-bound", "background"])
def test_a_submit_deferred_enqueue_never_reaches_the_process_orchestrator(
    sample_turn, monkeypatch, is_stream_bound
):
    scheduler = InferenceRowScheduler(defer_orchestrator_submit=True)
    token = scheduler.begin_scope(_stream_scope(sample_turn))
    session = _session_for_player(sample_turn, player_id=sample_turn.scores[1].ownerid)
    _fail_at(monkeypatch, scheduler._orchestrator_attachment, "ensure_registered")
    _fail_at(monkeypatch, scheduler, "_binding_for_stream_locked")

    registration = scheduler.enqueue_tier_ladder(
        session, stream_token=token if is_stream_bound else None
    )

    assert registration is TierLadderRegistration.SUBMIT_DEFERRED
    assert list(scheduler._runs) == [session.run_id]


def test_scheduling_uses_the_admissions_score_and_turn_after_the_host_turn_is_swapped(
    sample_turn,
):
    scheduler = InferenceRowScheduler(defer_orchestrator_submit=True)
    player_id = inference_target_player_id(sample_turn)
    scope = _stream_scope(sample_turn)
    controller = InferenceTableStreamController(
        scope=scope,
        stream_token=scheduler.begin_scope(scope),
        turn=sample_turn,
        player_ids=(player_id,),
        scheduler=scheduler,
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        query_context=minimal_stream_query_context(sample_turn),
    )
    admission = schedule_row_admission(sample_turn, player_id)
    controller.turn = replace(
        sample_turn,
        scores=[],
        settings=replace(sample_turn.settings, turn=sample_turn.settings.turn + 1),
    )

    dispatch = controller.dispatch_admission(player_id, admission)

    assert not dispatch.schedule_failed
    assert dispatch.scheduled is not None
    session = dispatch.scheduled.session
    assert session.turn is sample_turn
    assert session.turn_number == sample_turn.settings.turn
