"""Fleet stream-bound enqueue: each enqueue owns one new run, and registration comes last."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from api.analytics.export_context import AnalyticQueryContext
from api.analytics.fleet.compute_services import build_ephemeral_fleet_compute_services
from api.analytics.fleet.fleet_table_player_run import (
    FleetPlayerStreamSession,
    ScheduledFleetPlayer,
)
from api.analytics.fleet.fleet_table_stream_rows import schedule_fleet_player_run
from api.analytics.fleet.fleet_table_stream_scheduler import FleetTableStreamScheduler
from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope
from api.analytics.fleet.injected_services import FleetComputeServices
from api.compute.pools import reset_compute_worker_pool_for_tests
from api.models.game import TurnInfo

from tests.export_chain_test_fixtures import memory_fleet_persistence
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

    def enqueue(self, session: FleetPlayerStreamSession) -> FleetPlayerStreamSession | None:
        return self.scheduler.enqueue_player_run(
            session,
            fleet_services=self.services,
            persistence=self.services.persistence,
            query_context=self.query_context,
            stream_token=self.stream_token,
        )

    def schedule(self) -> ScheduledFleetPlayer | None:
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
    assert stream.scheduler.row_run_for_player(stream.scope, stream.player_id) is None


def test_each_stream_bound_enqueue_registers_its_own_run(stream):
    first = stream.new_session()
    second = stream.new_session()

    assert stream.enqueue(first) is first
    assert stream.enqueue(second) is second

    assert list(stream.scheduler._runs) == [first.run_id, second.run_id]
    assert stream.scheduler.row_run_for_player(stream.scope, stream.player_id) is second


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
