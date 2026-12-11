"""Fleet stream-bound enqueue: each enqueue owns one new run, registration comes last, and a
lost scope schedules nothing."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace

import pytest
from api.analytics.export_context import AnalyticQueryContext
from api.analytics.fleet import fleet_table_stream_rows
from api.analytics.fleet.fleet_table_player_run import (
    FleetPlayerStreamSession,
)
from api.analytics.fleet.fleet_table_stream_controller import FleetTableStreamController
from api.analytics.fleet.fleet_table_stream_registry import (
    reschedule_fleet_table_player,
    reset_fleet_table_stream_registry_for_tests,
)
from api.analytics.fleet.fleet_table_stream_rows import (
    PlayerStreamAdmission,
    RosterThenScheduleAdmission,
    SchedulePlayerAdmission,
    iter_fleet_table_stream_events,
    schedule_fleet_player_run,
    tag_fleet_table_stream_event,
)
from api.analytics.fleet.fleet_table_stream_scheduler import (
    FleetPlayerRegistration,
    FleetTableStreamScheduler,
)
from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope
from api.analytics.fleet.injected_services import FleetComputeServices
from api.compute.pools import reset_compute_worker_pool_for_tests
from api.models.game import TurnInfo
from api.transport.fleet_table_stream import fleet_table_stream_error_detail
from api_test_support.export_chain_test_fixtures import (
    PROCESS_SCOPE_NODE_VIEWS,
    memory_fleet_persistence,
)
from api_test_support.fleet_compute_services_helpers import build_ephemeral_fleet_compute_services

from tests.fleet_table_stream_test_helpers import query_context_for_fleet_services

GAME_ID = 628580
PERSPECTIVE = 1


class _InjectedFailure(RuntimeError):
    pass


@dataclass
class _OpenFleetStream:
    """One fleet table stream that owns its scope, and the player its tests enqueue."""

    scheduler: FleetTableStreamScheduler
    services: FleetComputeServices
    turn: TurnInfo
    scope: FleetTableStreamScope
    stream_token: str
    query_context: AnalyticQueryContext
    player_id: int

    def new_session(self) -> FleetPlayerStreamSession:
        return FleetPlayerStreamSession(
            player_id=self.player_id,
            turn=self.turn,
            game_id=GAME_ID,
            perspective=PERSPECTIVE,
        )

    def enqueue(self, session: FleetPlayerStreamSession) -> FleetPlayerRegistration | None:
        return self.scheduler.enqueue_player_run(
            session,
            fleet_services=self.services,
            persistence=self.services.persistence,
            query_context=self.query_context,
            stream_token=self.stream_token,
        )

    def schedule(self) -> FleetPlayerRegistration | None:
        return schedule_fleet_player_run(
            self.scheduler,
            turn=self.turn,
            player_id=self.player_id,
            game_id=GAME_ID,
            perspective=PERSPECTIVE,
            fleet_services=self.services,
            persistence=self.services.persistence,
            query_context=self.query_context,
            stream_token=self.stream_token,
        )


@pytest.fixture
def stream(sample_turn, make_fleet_table_stream_scheduler) -> Iterator[_OpenFleetStream]:
    reset_compute_worker_pool_for_tests(worker_count=0)
    scheduler = make_fleet_table_stream_scheduler()
    services = build_ephemeral_fleet_compute_services(
        sample_turn,
        persistence=memory_fleet_persistence(),
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )
    scope = FleetTableStreamScope(
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        turn_number=sample_turn.settings.turn,
    )
    stream_token = scheduler.begin_scope(scope)
    yield _OpenFleetStream(
        scheduler=scheduler,
        services=services,
        turn=sample_turn,
        scope=scope,
        stream_token=stream_token,
        query_context=query_context_for_fleet_services(services, host_turn=sample_turn),
        player_id=sample_turn.scores[0].ownerid,
    )
    scheduler.end_table_stream(scope, stream_token)


def _fail_at_ensure_registered(
    monkeypatch: pytest.MonkeyPatch,
    stream: _OpenFleetStream,
) -> None:
    def fail() -> None:
        raise _InjectedFailure("ensure_registered")

    monkeypatch.setattr(stream.scheduler._orchestrator_attachment, "ensure_registered", fail)


def _fail_at_ledger_read(monkeypatch: pytest.MonkeyPatch, stream: _OpenFleetStream) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise _InjectedFailure("get_ledger")

    monkeypatch.setattr(stream.services.persistence, "get_ledger", fail)


@pytest.mark.parametrize(
    "inject_failure",
    [_fail_at_ensure_registered, _fail_at_ledger_read],
    ids=["ensure-registered", "ledger-read"],
)
def test_a_failure_before_registration_leaves_no_run(stream, monkeypatch, inject_failure):
    inject_failure(monkeypatch, stream)
    session = stream.new_session()

    with pytest.raises(_InjectedFailure):
        stream.enqueue(session)

    assert stream.scheduler._runs == {}


def test_each_stream_bound_enqueue_registers_its_own_run(stream):
    first = stream.new_session()
    second = stream.new_session()

    assert stream.enqueue(first).session is first
    assert stream.enqueue(second).session is second

    assert list(stream.scheduler._runs) == [first.run_id, second.run_id]


def test_schedule_returns_its_own_run_when_a_reschedule_lands_before_it_returns(
    stream, monkeypatch
):
    enqueue = stream.scheduler.enqueue_player_run
    own_sessions: list[FleetPlayerStreamSession] = []

    def enqueue_then_reschedule(session, **kwargs):
        admitted = enqueue(session, **kwargs)
        own_sessions.append(session)
        stream.scheduler.cancel_player_run(session.run_id)
        enqueue(stream.new_session(), **kwargs)
        return admitted

    monkeypatch.setattr(stream.scheduler, "enqueue_player_run", enqueue_then_reschedule)

    scheduled = stream.schedule()

    assert scheduled is not None
    assert scheduled.session is own_sessions[0]


def _lose_scope(stream: _OpenFleetStream) -> None:
    """Preempt the stream's scope with another stream, as a newer connect does."""
    stream.scheduler.begin_scope(stream.scope)


def _always_schedule(
    monkeypatch: pytest.MonkeyPatch,
    *,
    admission_at: Callable[[TurnInfo], PlayerStreamAdmission] = SchedulePlayerAdmission,
    before: Callable[[], None] = lambda: None,
) -> None:
    def resolve(*_args: object, turn: TurnInfo, **_kwargs: object) -> PlayerStreamAdmission:
        before()
        return admission_at(turn)

    monkeypatch.setattr(
        "api.analytics.fleet.fleet_table_stream_controller.resolve_player_stream_admission",
        resolve,
    )
    monkeypatch.setattr(fleet_table_stream_rows, "resolve_player_stream_admission", resolve)


@pytest.fixture
def controller(stream) -> Iterator[FleetTableStreamController]:
    reset_fleet_table_stream_registry_for_tests()
    controller = FleetTableStreamController(
        scope=stream.scope,
        stream_token=stream.stream_token,
        turn=stream.turn,
        reload_host_turn=lambda: stream.turn,
        player_ids=(stream.player_id,),
        scheduler=stream.scheduler,
        fleet_services=stream.services,
        persistence=stream.services.persistence,
        query_context=stream.query_context,
    )
    controller.attach()
    yield controller
    reset_fleet_table_stream_registry_for_tests()


def test_a_lost_scope_dispatch_is_schedule_failed_with_no_wire(stream, controller):
    _lose_scope(stream)

    dispatch = controller.dispatch_admission(
        stream.player_id, SchedulePlayerAdmission(turn=stream.turn)
    )

    assert dispatch.schedule_failed
    assert dispatch.wire_events == ()
    assert dispatch.scheduled is None
    assert stream.scheduler._runs == {}


@pytest.mark.parametrize("force_schedule", [False, True], ids=["painted", "forced"])
def test_a_run_keeps_its_admissions_turn_when_the_host_turn_reloads_before_dispatch(
    stream, controller, force_schedule
):
    admission = controller.resolve_player_admission(stream.player_id, force_schedule=force_schedule)
    controller.turn = replace(stream.turn, ships=[])

    dispatch = controller.dispatch_admission(stream.player_id, admission)

    assert dispatch.scheduled is not None
    assert dispatch.scheduled.session.turn is stream.turn


def _record_submits(monkeypatch: pytest.MonkeyPatch, stream: _OpenFleetStream) -> list[str]:
    """Record the run id of each accepted run instead of submitting it."""
    submitted: list[str] = []

    def record(run) -> None:
        submitted.append(run.session.run_id)

    monkeypatch.setattr(stream.scheduler, "_submit_accepted_player_run", record)
    return submitted


def _scheduled_session(controller: FleetTableStreamController) -> FleetPlayerStreamSession:
    [row] = controller.current_scheduled_rows()
    return row.session


def test_an_attempt_that_registers_after_a_newer_attempt_installs_is_released(
    stream, controller, monkeypatch
):
    _always_schedule(monkeypatch)
    submitted = _record_submits(monkeypatch, stream)
    enqueue = stream.scheduler.enqueue_player_run
    sessions: list[FleetPlayerStreamSession] = []

    def record_enqueue(session, **kwargs):
        sessions.append(session)
        return enqueue(session, **kwargs)

    monkeypatch.setattr(stream.scheduler, "enqueue_player_run", record_enqueue)
    get_ledger = stream.services.persistence.get_ledger
    is_newer_attempt_done = False

    def reschedule_in_the_unlocked_gap(*args, **kwargs):
        nonlocal is_newer_attempt_done
        if not is_newer_attempt_done:
            is_newer_attempt_done = True
            assert controller.reschedule_player(stream.player_id)
        return get_ledger(*args, **kwargs)

    monkeypatch.setattr(stream.services.persistence, "get_ledger", reschedule_in_the_unlocked_gap)

    assert controller.reschedule_player(stream.player_id)

    overtaken, newer = sessions
    assert _scheduled_session(controller) is newer
    assert list(stream.scheduler._runs) == [newer.run_id]
    assert overtaken.cancel_token.is_cancelled()
    assert submitted == [newer.run_id]


def test_a_reschedule_during_an_attempt_in_flight_leaves_its_run_to_its_install(
    stream, controller, monkeypatch
):
    _always_schedule(monkeypatch)
    submitted = _record_submits(monkeypatch, stream)
    lifecycle: list[tuple[str, str]] = []
    enqueue = stream.scheduler.enqueue_player_run
    cancel = stream.scheduler.cancel_player_run

    def enqueue_then_reschedule_once(session, **kwargs):
        registration = enqueue(session, **kwargs)
        lifecycle.append(("registered", session.run_id))
        if len(lifecycle) == 1:
            assert controller.reschedule_player(stream.player_id)
        return registration

    def record_cancel(run_id: str) -> None:
        lifecycle.append(("cancelled", run_id))
        cancel(run_id)

    monkeypatch.setattr(stream.scheduler, "enqueue_player_run", enqueue_then_reschedule_once)
    monkeypatch.setattr(stream.scheduler, "cancel_player_run", record_cancel)

    assert controller.reschedule_player(stream.player_id)

    in_flight_run_id = lifecycle[0][1]
    newer = _scheduled_session(controller)
    assert lifecycle == [
        ("registered", in_flight_run_id),
        ("registered", newer.run_id),
        ("cancelled", in_flight_run_id),
    ]
    assert list(stream.scheduler._runs) == [newer.run_id]
    assert submitted == [newer.run_id]


def test_reschedules_return_false_and_show_nothing_when_the_scope_is_lost(
    stream, controller, monkeypatch
):
    _always_schedule(monkeypatch)
    _lose_scope(stream)

    assert reschedule_fleet_table_player(stream.scope, stream.player_id) is False
    assert controller.reschedule_all_players() is False

    assert controller.scheduled_rows == {}
    assert controller.pending_wire_events == []
    assert stream.scheduler._runs == {}


def test_connect_yields_nothing_for_a_player_whose_schedule_lost_the_scope(stream, monkeypatch):
    _always_schedule(monkeypatch, before=lambda: _lose_scope(stream))

    events = list(
        iter_fleet_table_stream_events(
            stream.turn,
            (stream.player_id,),
            reload_host_turn=lambda: stream.turn,
            game_id=GAME_ID,
            perspective=PERSPECTIVE,
            fleet_services=stream.services,
            persistence=stream.services.persistence,
            query_context=stream.query_context,
            scheduler=stream.scheduler,
        )
    )

    assert events == []
    assert stream.scheduler._runs == {}


@pytest.mark.allows_contained_callback_errors
def test_a_readmit_whose_prelude_fails_leaves_no_run_and_closes_the_row(
    stream, controller, monkeypatch
):
    roster_event: dict[str, object] = {"type": "roster"}
    _always_schedule(
        monkeypatch,
        admission_at=lambda turn: RosterThenScheduleAdmission(turn=turn, events=(roster_event,)),
    )

    def fail_on_the_prelude(event: dict[str, object], *, player_id: int) -> dict[str, object]:
        if event is roster_event:
            raise _InjectedFailure("prelude")
        return tag_fleet_table_stream_event(event, player_id=player_id)

    monkeypatch.setattr(
        "api.analytics.fleet.fleet_table_stream_controller.tag_fleet_table_stream_event",
        fail_on_the_prelude,
    )

    assert controller.reschedule_player(stream.player_id) is True

    assert stream.scheduler._runs == {}
    assert controller.scheduled_rows == {}
    assert controller.pending_wire_events == [
        {
            "type": "error",
            "detail": fleet_table_stream_error_detail(_InjectedFailure("prelude")),
            "playerId": stream.player_id,
        }
    ]
