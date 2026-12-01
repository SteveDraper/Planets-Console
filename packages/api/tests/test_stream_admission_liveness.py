"""A stream-bound accept submits only while its run is still in its scheduler's ``_runs``.

Scheduling returns a typed registration: scores maps each tier-ladder
registration variant to one admission dispatch, and fleet returns the run's
``AdmissionSubmit``. A cancel, detach or stream end before the accept runs, on
the caller's thread, leaves the accept submitting nothing.
"""

from __future__ import annotations

import pytest
from api.analytics.fleet.compute_services import build_ephemeral_fleet_compute_services
from api.analytics.fleet.fleet_table_stream_rows import schedule_fleet_player_run
from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope
from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.military_score_inference.inference_table_stream_controller import (
    InferenceTableStreamController,
)
from api.analytics.military_score_inference.tier_ladder_registration import (
    BackgroundRegistration,
    StreamBoundRegistration,
    SubmitDeferredRegistration,
    TierLadderRegistration,
)
from api.analytics.scores.tier_row_run_registry import get_row_run, get_row_run_phase
from api.compute.orchestrator import ComputeOrchestrator
from api.compute.scope import ComputeScope
from api.streaming.table_stream.connect import AdmissionSubmit
from api.streaming.table_stream.row_run_admission import RowRunPhase

from tests.export_chain_test_fixtures import memory_fleet_persistence
from tests.fleet_table_stream_test_helpers import query_context_for_fleet_services
from tests.scores_exports_helpers import (
    GAME_ID,
    inference_target_player_id,
    minimal_stream_query_context,
)
from tests.scores_ladder_helpers import stamp_run_ladder
from tests.scores_row_lifecycle_test_helpers import _session_for_player, schedule_row_admission

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")

PERSPECTIVE = 1


def _scores_scope(sample_turn) -> InferenceStreamScope:
    return InferenceStreamScope(
        game_id=GAME_ID, perspective=PERSPECTIVE, turn_number=sample_turn.settings.turn
    )


def _record_tier_submits(
    monkeypatch: pytest.MonkeyPatch, scheduler: InferenceRowScheduler
) -> list[ComputeScope]:
    submitted: list[ComputeScope] = []
    monkeypatch.setattr(
        scheduler,
        "_submit_tier_solve",
        lambda _binding, root_scope: submitted.append(root_scope),
    )
    return submitted


def _stream_bound_scores_run(sample_turn, scheduler: InferenceRowScheduler):
    """Register a run the scores stream owns; return its session, accept and stream token."""
    scope = _scores_scope(sample_turn)
    token = scheduler.begin_scope(scope)
    session = _session_for_player(sample_turn, player_id=inference_target_player_id(sample_turn))
    registration = scheduler.enqueue_tier_ladder(session, stream_token=token)
    assert isinstance(registration, StreamBoundRegistration)
    return session, registration.admission_submit, token


# --- T7: the caller-thread accept after the run left --------------------------


def test_a_scores_accept_after_its_runs_cancel_submits_nothing(sample_turn, monkeypatch):
    scheduler = InferenceRowScheduler()
    submitted = _record_tier_submits(monkeypatch, scheduler)
    session, admission_submit, _token = _stream_bound_scores_run(sample_turn, scheduler)

    scheduler.cancel_run(session.run_id)
    admission_submit.accept()

    assert submitted == []
    assert session.run_id not in scheduler._execution_generation_by_run_id


def test_a_scores_accept_after_its_streams_detach_submits_nothing(sample_turn, monkeypatch):
    scheduler = InferenceRowScheduler()
    submitted = _record_tier_submits(monkeypatch, scheduler)
    session, admission_submit, token = _stream_bound_scores_run(sample_turn, scheduler)

    scheduler.detach_inference_stream(_scores_scope(sample_turn), stream_token=token)
    admission_submit.accept()

    assert submitted == []
    assert session.run_id not in scheduler._execution_generation_by_run_id


def test_a_fleet_accept_after_its_streams_end_submits_nothing(
    sample_turn, monkeypatch, make_fleet_table_stream_scheduler
):
    scheduler = make_fleet_table_stream_scheduler()
    submitted: list[str] = []
    monkeypatch.setattr(
        scheduler, "_submit_accepted_player_run", lambda run: submitted.append(run.session.run_id)
    )
    services = build_ephemeral_fleet_compute_services(
        sample_turn, persistence=memory_fleet_persistence(), game_id=GAME_ID, perspective=1
    )
    scope = FleetTableStreamScope(
        game_id=GAME_ID, perspective=1, turn_number=sample_turn.settings.turn
    )
    token = scheduler.begin_scope(scope)
    registration = schedule_fleet_player_run(
        scheduler,
        turn=sample_turn,
        player_id=sample_turn.scores[0].ownerid,
        game_id=GAME_ID,
        perspective=1,
        fleet_services=services,
        persistence=services.persistence,
        query_context=query_context_for_fleet_services(services, host_turn=sample_turn),
        stream_token=token,
    )
    assert registration is not None

    scheduler.end_table_stream(scope, token)
    registration.admission_submit.accept()

    assert submitted == []


def test_a_live_runs_accept_submits_it(sample_turn, monkeypatch):
    scheduler = InferenceRowScheduler()
    submitted = _record_tier_submits(monkeypatch, scheduler)
    session, admission_submit, _token = _stream_bound_scores_run(sample_turn, scheduler)

    admission_submit.accept()

    assert submitted == [scheduler._runs[session.run_id].root_scope]


# --- T8: a detached run its ladder stamp still names --------------------------


def test_a_stamped_detached_scores_run_is_never_submitted_by_its_accept(sample_turn, monkeypatch):
    scheduler = InferenceRowScheduler()
    submitted = _record_tier_submits(monkeypatch, scheduler)
    session, admission_submit, token = _stream_bound_scores_run(sample_turn, scheduler)
    row_run = get_row_run(session.run_id)
    assert row_run is not None
    stamp_run_ladder(row_run)

    scheduler.detach_inference_stream(_scores_scope(sample_turn), stream_token=token)
    # The stamp keeps the shell for its late persist, so the run is still resolvable.
    assert get_row_run_phase(session.run_id) is RowRunPhase.DETACHED
    assert scheduler._adapter_row_run(session.run_id) is not None
    admission_submit.accept()

    assert submitted == []


# --- dispatch_admission maps each registration variant -------------------------


_UNRUN_SUBMIT = AdmissionSubmit(
    accept=lambda: None, orchestrator=ComputeOrchestrator(compute_registry={})
)


def _dispatch_registered_as(
    sample_turn, monkeypatch: pytest.MonkeyPatch, registration: TierLadderRegistration
):
    scheduler = InferenceRowScheduler(defer_orchestrator_submit=True)
    scope = _scores_scope(sample_turn)
    player_id = inference_target_player_id(sample_turn)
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
    monkeypatch.setattr(scheduler, "enqueue_tier_ladder", lambda *_args, **_kwargs: registration)
    return controller.dispatch_admission(player_id, schedule_row_admission(sample_turn, player_id))


def test_a_background_registration_dispatches_as_schedule_failed(sample_turn, monkeypatch):
    dispatch = _dispatch_registered_as(sample_turn, monkeypatch, BackgroundRegistration())

    assert dispatch.schedule_failed
    assert dispatch.scheduled is None
    assert dispatch.admission_submit is None


def test_a_submit_deferred_registration_dispatches_its_row_with_no_submit(sample_turn, monkeypatch):
    dispatch = _dispatch_registered_as(sample_turn, monkeypatch, SubmitDeferredRegistration())

    assert not dispatch.schedule_failed
    assert dispatch.scheduled is not None
    assert dispatch.admission_submit is None


def test_a_stream_bound_registration_dispatches_its_row_with_its_submit(sample_turn, monkeypatch):
    dispatch = _dispatch_registered_as(
        sample_turn, monkeypatch, StreamBoundRegistration(_UNRUN_SUBMIT)
    )

    assert not dispatch.schedule_failed
    assert dispatch.scheduled is not None
    assert dispatch.admission_submit is _UNRUN_SUBMIT
