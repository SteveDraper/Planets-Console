"""Tier ladder registration: a connect's ``enqueue_tier_ladder`` and an in-step admit's
``enqueue_step_tier_ladder`` decide stream ownership once when they register a RowRun."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace

import pytest
from api.analytics.export_context import AnalyticQueryContext
from api.analytics.export_types import ExportScope
from api.analytics.military_score_inference.inference_scheduler import (
    InferenceRowScheduler,
    StepAdmission,
)
from api.analytics.military_score_inference.inference_stream_domain_events import WorkAccepted
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.military_score_inference.inference_stream_session import (
    InferenceRowStreamSession,
)
from api.analytics.military_score_inference.inference_table_stream_controller import (
    InferenceTableStreamController,
)
from api.analytics.military_score_inference.inference_table_stream_registry import (
    reset_inference_table_stream_registry_for_tests,
)
from api.analytics.military_score_inference.row_run import RowRun
from api.analytics.military_score_inference.search_effort import DEFAULT_SEARCH_EFFORT_LEVEL
from api.analytics.military_score_inference.tier_ladder_registration import (
    BackgroundRegistration,
    StreamBoundRegistration,
    SubmitDeferredRegistration,
)
from api.analytics.scores.compute_orchestration import (
    build_scores_materialize_job_wire,
    build_scores_tier_solve_job_wire,
)
from api.analytics.scores.export_snapshot import scores_inference_stream_scope
from api.analytics.scores.exports import admit_scores_export_work
from api.analytics.scores.tier_row_run_registry import retained_row_run_ids_for_tests
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute import ComputeOrchestrator, orchestrator_submission
from api.compute.scope import ComputeScope, compute_scope_to_export_scope
from api.compute.wire import DependencyOutputs
from api.streaming.table_stream.row_run_admission import RowRunPhase
from api_test_support.export_chain_test_fixtures import export_chain_query_context

from tests.scores_exports_helpers import (
    GAME_ID,
    accept_stream_bound,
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
        lambda _binding, root_scope, *, session: submitted.append(root_scope),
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
    *,
    enqueue_name: str = "enqueue_tier_ladder",
) -> None:
    """Another stream takes the scheduler between the caller's token and the enqueue."""
    enqueue = getattr(scheduler, enqueue_name)

    def switch_then_enqueue(session, **kwargs):
        scheduler.begin_scope(switch_to)
        return enqueue(session, **kwargs)

    monkeypatch.setattr(scheduler, enqueue_name, switch_then_enqueue)


def test_an_owning_stream_token_binds_the_run(sample_turn, monkeypatch):
    scheduler = InferenceRowScheduler()
    remembered = _record_background_generations(monkeypatch, scheduler)
    submitted = _record_tier_submits(monkeypatch, scheduler)
    token = scheduler.begin_scope(_stream_scope(sample_turn))
    session = _session_for_player(sample_turn, player_id=sample_turn.scores[1].ownerid)

    registration = scheduler.enqueue_tier_ladder(session, stream_token=token)
    accept_stream_bound(registration)

    assert isinstance(registration, StreamBoundRegistration)
    assert remembered == []
    assert submitted == [scheduler._runs[session.run_id].root_scope]


def test_no_stream_registers_a_background_run_and_remembers_its_scope(sample_turn, monkeypatch):
    scheduler = InferenceRowScheduler()
    remembered = _record_background_generations(monkeypatch, scheduler)
    session = _session_for_player(sample_turn, player_id=sample_turn.scores[1].ownerid)

    registration = scheduler.enqueue_tier_ladder(session)

    assert isinstance(registration, BackgroundRegistration)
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

    assert isinstance(registration, BackgroundRegistration)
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
    accept_stream_bound(registration)

    assert isinstance(registration, StreamBoundRegistration)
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

    assert isinstance(registration, SubmitDeferredRegistration)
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
        reload_host_turn=lambda: sample_turn,
        player_ids=(player_id,),
        scheduler=scheduler,
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        query_context=minimal_stream_query_context(sample_turn),
        search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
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
    assert submitted == []


@dataclass(frozen=True)
class _InStepAdmit:
    """A scores row ready for an in-step admit at its root scope, with a stream at its turn."""

    ctx: AnalyticQueryContext
    scope: ComputeScope
    export_scope: ExportScope
    stream_scope: InferenceStreamScope
    stream_token: str | None


def _in_step_admit(
    sample_turn,
    persistence,
    scheduler: InferenceRowScheduler,
    *,
    is_stream_owned: bool = True,
) -> _InStepAdmit:
    """Seed fleet for the row and, when ``is_stream_owned``, open a stream at its turn.

    The ctx's scores services resolve that stream's token, so the admit
    registers a stream-owned run; with no stream it registers a background run.
    """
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
    export_scope = compute_scope_to_export_scope(scope)
    stream_scope = scores_inference_stream_scope(export_scope)
    stream_token = scheduler.begin_scope(stream_scope) if is_stream_owned else None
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
    return _InStepAdmit(ctx, scope, export_scope, stream_scope, stream_token)


def _materialize_admit(admit: _InStepAdmit, step: StepAdmission) -> None:
    build_scores_materialize_job_wire(
        admit.scope,
        dependency_outputs=DependencyOutputs(),
        ctx=admit.ctx,
        submission_open=explicit_submission_open(),
        execution_generation=step.execution_generation,
        is_execution_live=step.is_execution_live,
    )


def _tier_solve_admit(admit: _InStepAdmit, step: StepAdmission) -> None:
    build_scores_tier_solve_job_wire(
        admit.scope,
        dependency_outputs=DependencyOutputs(),
        ctx=admit.ctx,
        submission_open=explicit_submission_open(),
        execution_generation=step.execution_generation,
        is_execution_live=step.is_execution_live,
    )


def _export_admit(admit: _InStepAdmit, step: StepAdmission) -> bool:
    return admit_scores_export_work(
        admit.ctx,
        admit.export_scope,
        step=step,
        backfill_earlier_turns=admit.ctx.backfill_earlier_turns_enabled(),
    )


ADMITTING_STEP = StepAdmission(execution_generation=7, is_execution_live=live_execution)

IN_STEP_BUILDERS = pytest.mark.parametrize(
    "build_wire",
    [_materialize_admit, _tier_solve_admit],
    ids=["materialize", "tier_solve"],
)


def _refuse_submits_and_fetches(monkeypatch: pytest.MonkeyPatch) -> None:
    _fail_at(monkeypatch, ComputeOrchestrator, "submit")
    _fail_at(monkeypatch, orchestrator_submission, "prepare_dependency_chain_turns")


def _record_aborts(
    monkeypatch: pytest.MonkeyPatch,
    scheduler: InferenceRowScheduler,
) -> list[tuple[ComputeScope, int]]:
    """The (scope, execution generation) pairs a row-run cancel aborts."""
    aborts: list[tuple[ComputeScope, int]] = []
    monkeypatch.setattr(
        scheduler,
        "_abort_orchestrator_scope",
        lambda root_scope, generation: aborts.append((root_scope, generation)),
    )
    return aborts


def _record_reopens(
    monkeypatch: pytest.MonkeyPatch,
    scheduler: InferenceRowScheduler,
) -> list[ComputeScope]:
    reopened: list[ComputeScope] = []
    monkeypatch.setattr(scheduler, "_reopen_stream_row_for_force_fresh", reopened.append)
    return reopened


def _queued_events(session: InferenceRowStreamSession) -> list[object]:
    events: list[object] = []
    while not session.event_queue.empty():
        events.append(session.event_queue.get_nowait())
    return events


def _admitted_run(scheduler: InferenceRowScheduler, admit: _InStepAdmit) -> RowRun:
    run = scheduler.row_run_for_player(admit.stream_scope, admit.scope.player_id)
    assert run is not None
    assert list(scheduler._runs) == [run.run_id]
    return run


@IN_STEP_BUILDERS
def test_a_live_in_step_admit_registers_for_its_own_execution_and_submits_nothing(
    make_inference_scheduler, sample_turn, persistence, monkeypatch, build_wire
):
    scheduler = make_inference_scheduler()
    admit = _in_step_admit(sample_turn, persistence, scheduler)
    _refuse_submits_and_fetches(monkeypatch)
    reopened = _record_reopens(monkeypatch, scheduler)
    aborts = _record_aborts(monkeypatch, scheduler)

    build_wire(admit, ADMITTING_STEP)

    run = _admitted_run(scheduler, admit)
    assert scheduler._runs[run.run_id].owning_token == admit.stream_token
    assert reopened == [admit.scope]
    assert any(isinstance(event, WorkAccepted) for event in _queued_events(run.session))
    scheduler.cancel_run(run.run_id)
    assert aborts == [(admit.scope, ADMITTING_STEP.execution_generation)]


def test_an_in_step_admit_no_stream_owns_records_its_execution_without_reopen_or_emit(
    make_inference_scheduler, sample_turn, persistence, monkeypatch
):
    scheduler = make_inference_scheduler()
    admit = _in_step_admit(sample_turn, persistence, scheduler, is_stream_owned=False)
    _refuse_submits_and_fetches(monkeypatch)
    reopened = _record_reopens(monkeypatch, scheduler)

    assert _export_admit(admit, ADMITTING_STEP)

    run = _admitted_run(scheduler, admit)
    assert scheduler._runs[run.run_id].owning_token is None
    assert reopened == []
    assert not any(isinstance(event, WorkAccepted) for event in _queued_events(run.session))
    assert scheduler._execution_generation_by_run_id == {
        run.run_id: ADMITTING_STEP.execution_generation
    }


def test_an_in_step_admit_registers_the_schedulers_orchestrator_callbacks(
    make_inference_scheduler, sample_turn, persistence
):
    scheduler = make_inference_scheduler()
    admit = _in_step_admit(sample_turn, persistence, scheduler, is_stream_owned=False)
    assert scheduler._orchestrator_attachment.registered_orchestrator() is None

    assert _export_admit(admit, ADMITTING_STEP)

    assert scheduler._orchestrator_attachment.registered_orchestrator() is not None


def test_an_in_step_admit_on_a_submit_deferred_scheduler_records_its_execution(
    sample_turn, persistence, monkeypatch
):
    scheduler = InferenceRowScheduler(defer_orchestrator_submit=True)
    admit = _in_step_admit(sample_turn, persistence, scheduler)
    _fail_at(monkeypatch, scheduler._orchestrator_attachment, "ensure_registered")
    _fail_at(monkeypatch, scheduler, "_reopen_stream_row_for_force_fresh")
    _fail_at(monkeypatch, scheduler, "_emit_work_accepted")
    aborts = _record_aborts(monkeypatch, scheduler)

    assert _export_admit(admit, ADMITTING_STEP)

    run = _admitted_run(scheduler, admit)
    scheduler.cancel_run(run.run_id)
    assert aborts == [(admit.scope, ADMITTING_STEP.execution_generation)]


def test_an_in_step_admit_whose_execution_ended_registers_nothing(
    make_inference_scheduler, sample_turn, persistence, monkeypatch
):
    scheduler = make_inference_scheduler()
    admit = _in_step_admit(sample_turn, persistence, scheduler)
    _refuse_submits_and_fetches(monkeypatch)
    ended = StepAdmission(execution_generation=7, is_execution_live=lambda: False)

    assert not _export_admit(admit, ended)

    _assert_nothing_registered(scheduler)
    assert scheduler._execution_generation_by_run_id == {}


def test_admit_whose_stream_token_loses_the_scope_still_runs_the_hop(
    sample_turn,
    persistence,
    monkeypatch,
):
    scheduler = InferenceRowScheduler()
    admit = _in_step_admit(sample_turn, persistence, scheduler)
    _switch_scope_before_enqueue(
        monkeypatch,
        scheduler,
        replace(admit.stream_scope, turn_number=admit.stream_scope.turn_number - 1),
        enqueue_name="enqueue_step_tier_ladder",
    )

    assert _export_admit(admit, ADMITTING_STEP)

    run = scheduler.row_run_for_player(admit.stream_scope, admit.scope.player_id)
    assert run is not None
    assert run.phase is RowRunPhase.REGISTERED
    assert scheduler._runs[run.run_id].owning_token is None
    assert scheduler._execution_generation_by_run_id == {
        run.run_id: ADMITTING_STEP.execution_generation
    }

    wire = build_scores_tier_solve_job_wire(
        admit.scope,
        dependency_outputs=DependencyOutputs(),
        ctx=admit.ctx,
        submission_open=explicit_submission_open(),
        execution_generation=ADMITTING_STEP.execution_generation,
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

    assert isinstance(registration, SubmitDeferredRegistration)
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
        reload_host_turn=lambda: sample_turn,
        player_ids=(player_id,),
        scheduler=scheduler,
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        query_context=minimal_stream_query_context(sample_turn),
        search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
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
