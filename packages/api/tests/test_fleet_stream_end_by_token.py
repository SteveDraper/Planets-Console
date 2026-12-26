"""A fleet stream ends by its token; the scheduler shuts down cleanly."""

from __future__ import annotations

from types import SimpleNamespace

from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.fleet.fleet_table_player_run import FleetPlayerStreamSession
from api.analytics.fleet.fleet_table_stream_scheduler import FleetTableStreamScheduler
from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope
from api.analytics.fleet.ledger_write_notice import _ledger_write_listeners
from api.compute.scope import ComputeScope
from api_test_support.export_chain_test_fixtures import (
    PROCESS_SCOPE_NODE_VIEWS,
    memory_fleet_persistence,
)
from api_test_support.fleet_compute_services_helpers import build_ephemeral_fleet_compute_services

from tests.fleet_table_stream_test_helpers import (
    fleet_orchestrator_run,
    query_context_for_fleet_services,
)
from tests.table_stream_test_helpers import connect_idle_stream, holding_off_lock_runner

GAME_ID = 628580
PERSPECTIVE = 1
TURN = 111


def _stream_scope() -> FleetTableStreamScope:
    return FleetTableStreamScope(game_id=GAME_ID, perspective=PERSPECTIVE, turn_number=TURN)


def _install_run(scheduler: FleetTableStreamScheduler, player_id: int) -> FleetPlayerStreamSession:
    turn = SimpleNamespace(settings=SimpleNamespace(turn=TURN))
    session = FleetPlayerStreamSession(
        player_id=player_id,
        turn=turn,  # type: ignore[arg-type]
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
    )
    scheduler._runs[session.run_id] = fleet_orchestrator_run(
        session,
        root_scope=ComputeScope(
            analytic_id=FLEET_ANALYTIC_ID,
            game_id=GAME_ID,
            perspective=PERSPECTIVE,
            turn=TURN - 1,
            player_id=player_id,
        ),
    )
    return session


def test_an_owner_end_cancels_every_run_and_its_accepts_submit_nothing(
    make_fleet_table_stream_scheduler, monkeypatch
) -> None:
    scheduler = make_fleet_table_stream_scheduler()
    submitted: list[str] = []
    monkeypatch.setattr(
        scheduler, "_submit_accepted_player_run", lambda run: submitted.append(run.session.run_id)
    )
    scope = _stream_scope()
    token = scheduler.begin_scope(scope)
    sessions = [_install_run(scheduler, player_id) for player_id in (3, 8)]
    accepts = [scheduler._player_accept(session.run_id) for session in sessions]

    scheduler.end_table_stream(scope, token)

    assert scheduler._runs == {}
    assert all(session.cancel_token.is_cancelled() for session in sessions)
    assert not scheduler.owns_table_stream(token)
    for accept in accepts:
        accept()
    assert submitted == []


def test_a_replaced_streams_end_leaves_the_current_streams_runs(
    make_fleet_table_stream_scheduler,
) -> None:
    scheduler = make_fleet_table_stream_scheduler()
    scope = _stream_scope()
    replaced = scheduler.begin_scope(scope)
    current = scheduler.begin_scope(scope)
    session = _install_run(scheduler, 3)

    scheduler.end_table_stream(scope, replaced)

    assert session.run_id in scheduler._runs
    assert not session.cancel_token.is_cancelled()
    assert scheduler.owns_table_stream(current)


def test_a_closed_streams_end_cancels_a_run_admitted_before_the_end_runs(
    sample_turn, make_fleet_table_stream_scheduler, monkeypatch
) -> None:
    """A reschedule between the connect ``finally`` and the runner's end is the stream's run.

    The closed stream owns its scope until its end runs, so the run is
    admitted for it, and the end cancels and drops it; its accept then submits nothing.
    """
    scheduler = make_fleet_table_stream_scheduler()
    submitted: list[str] = []
    monkeypatch.setattr(
        scheduler,
        "_submit_accepted_player_run",
        lambda run: submitted.append(run.session.run_id),
    )
    scope = _stream_scope()
    services = build_ephemeral_fleet_compute_services(
        sample_turn,
        persistence=memory_fleet_persistence(),
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )
    idle = connect_idle_stream(scheduler, scope)
    rescheduled = FleetPlayerStreamSession(
        player_id=sample_turn.scores[0].ownerid,
        turn=sample_turn,
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
    )

    with holding_off_lock_runner(scheduler):
        idle.stream.close()
        registration = scheduler.enqueue_player_run(
            rescheduled,
            fleet_services=services,
            persistence=services.persistence,
            query_context=query_context_for_fleet_services(services, host_turn=sample_turn),
            stream_token=idle.stream_token,
        )
        assert registration is not None
        assert registration.session is rescheduled

    assert rescheduled.cancel_token.is_cancelled()
    assert rescheduled.run_id not in scheduler._runs
    registration.admission_submit.accept()
    assert submitted == []
    assert not scheduler.owns_table_stream(idle.stream_token)


def test_shutdown_unregisters_the_ledger_listener_and_is_idempotent(
    make_fleet_table_stream_scheduler,
) -> None:
    scheduler = make_fleet_table_stream_scheduler()
    listeners_with_scheduler = len(_ledger_write_listeners)

    scheduler.shutdown()
    scheduler.shutdown()

    assert len(_ledger_write_listeners) == listeners_with_scheduler - 1
    assert scheduler._orchestrator_attachment.registered_orchestrator() is None
