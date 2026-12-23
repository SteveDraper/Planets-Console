"""Tests for fleet table stream multiplex connect admission."""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable

import pytest
from api.analytics.export_turn_fill import prepare_dependency_chain_turns
from api.analytics.fleet.chain import ensure_fleet_baseline_for_player
from api.analytics.fleet.fleet_table_player_run import (
    FleetPlayerStreamSession,
    ScheduledFleetPlayer,
)
from api.analytics.fleet.fleet_table_stream_registry import (
    controller_for_scope,
    reset_fleet_table_stream_registry_for_tests,
)
from api.analytics.fleet.fleet_table_stream_rows import (
    iter_fleet_table_stream_events,
    schedule_fleet_player_run,
)
from api.analytics.fleet.fleet_table_stream_scheduler import (
    FleetTableStreamScheduler,
    reset_fleet_table_stream_scheduler_for_tests,
)
from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope
from api.analytics.fleet.types import FleetMaterializationProvenance, PersistedFleetLedger
from api.compute.orchestrator import ComputeHandle, ComputeNodeRun, ComputeRequest
from api.compute.orchestrator_background_lane import BACKGROUND_LANE_THREAD_NAME
from api.compute.orchestrator_observers import OrchestratorObservers
from api.compute.submission_open import SubmissionOpen
from api.streaming.table_stream import drain_available_multiplex_events, stream_drain
from api.transport.fleet_table_stream import (
    fleet_complete_event,
    fleet_ledger_updated_event,
)
from api_test_support.export_chain_test_fixtures import (
    PROCESS_SCOPE_NODE_VIEWS,
    memory_fleet_persistence,
)
from api_test_support.fleet_compute_services_helpers import build_ephemeral_fleet_compute_services

from tests.fleet_table_stream_test_helpers import query_context_for_fleet_services
from tests.table_stream_test_helpers import end_stream_inline

# Handles from a stand-in orchestrator still need an observers surface to wait on.
_STAND_IN_OBSERVERS = OrchestratorObservers(threading.Condition())


class _AdmitOnlyObservers:
    def register_scope_outcome_listener(self, listener):
        return lambda: None


class _AdmitOnlyOrchestrator:
    """Orchestrator stand-in: enqueue registers sessions; submit starts no work."""

    def __init__(self) -> None:
        self.observers = _AdmitOnlyObservers()

    def submit(self, request: ComputeRequest) -> ComputeHandle:
        node = ComputeNodeRun(
            scope=request.scope, dependency_scopes=(), submission_open=SubmissionOpen()
        )
        return ComputeHandle(scope=request.scope, _node=node, _observers=_STAND_IN_OBSERVERS)

    def run_deferring_turn_fetch(
        self, attempt: Callable[[], None], *, on_deferred_failure: Callable[[Exception], None]
    ) -> None:
        attempt()


def _install_admit_only_scheduler(
    monkeypatch: pytest.MonkeyPatch, make_fleet_table_stream_scheduler
) -> FleetTableStreamScheduler:
    """Real enqueue_player_run; stub orchestrator submit so events stay test-driven."""
    from api.compute.runtime import reset_orchestrators_for_tests

    reset_orchestrators_for_tests()
    reset_fleet_table_stream_registry_for_tests()
    reset_fleet_table_stream_scheduler_for_tests()
    scheduler = make_fleet_table_stream_scheduler()
    stub = _AdmitOnlyOrchestrator()

    monkeypatch.setattr(
        "api.analytics.fleet.fleet_table_stream_scheduler.get_compute_orchestrator",
        lambda: stub,
    )
    monkeypatch.setattr(
        "api.analytics.fleet.fleet_table_stream_rows.get_fleet_table_stream_scheduler",
        lambda: scheduler,
    )
    return scheduler


def test_fleet_connect_multiplexes_progress_across_players_before_complete(
    sample_turn,
    monkeypatch,
    make_fleet_table_stream_scheduler,
):
    """Admit all players, then interleave progress: B emits before either complete.

    With sequential connect, player B would not even be scheduled until A's
    host-turn complete drained. Multiplex connect admits both first.
    """
    scheduler = _install_admit_only_scheduler(
        monkeypatch, make_fleet_table_stream_scheduler=make_fleet_table_stream_scheduler
    )

    player_a, player_b = (row.ownerid for row in sample_turn.scores[:2])
    player_ids = (player_a, player_b)
    services = build_ephemeral_fleet_compute_services(
        sample_turn,
        persistence=memory_fleet_persistence(),
        game_id=628580,
        perspective=1,
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )
    scope = FleetTableStreamScope(
        game_id=628580,
        perspective=1,
        turn_number=sample_turn.settings.turn,
    )

    events: list[dict[str, object]] = []
    stream_closed = threading.Event()

    def _collect() -> None:
        stream = iter_fleet_table_stream_events(
            sample_turn,
            player_ids,
            reload_host_turn=lambda: sample_turn,
            game_id=628580,
            perspective=1,
            fleet_services=services,
            persistence=services.persistence,
            scheduler=scheduler,
            query_context=query_context_for_fleet_services(services, host_turn=sample_turn),
        )
        try:
            for event in stream:
                events.append(event)
        finally:
            stream_closed.set()

    thread = threading.Thread(target=_collect, daemon=True)
    thread.start()

    def _scheduled_sessions_by_player() -> dict[int, FleetPlayerStreamSession]:
        controller = controller_for_scope(scope)
        if controller is None:
            return {}
        return {row.player_id: row.session for row in controller.current_scheduled_rows()}

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        sessions = _scheduled_sessions_by_player()
        if set(sessions) == set(player_ids):
            break
        time.sleep(0.01)
    else:
        raise AssertionError("both players were not admitted before timeout")

    session_a = sessions[player_a]
    session_b = sessions[player_b]

    empty_ledger: dict[str, object] = {"ships": []}
    session_b.event_queue.put(
        fleet_ledger_updated_event(
            ledger={**empty_ledger, "playerId": player_b}, host_turn_evidence_gaps=frozenset()
        )
    )
    session_a.event_queue.put(
        fleet_ledger_updated_event(
            ledger={**empty_ledger, "playerId": player_a}, host_turn_evidence_gaps=frozenset()
        )
    )
    session_b.event_queue.put(fleet_complete_event(is_final=True, summary="player B done"))
    session_a.event_queue.put(fleet_complete_event(is_final=True, summary="player A done"))
    controller = controller_for_scope(scope)
    assert controller is not None
    controller.wake_multiplex.set()

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        completes = {event.get("playerId") for event in events if event.get("type") == "complete"}
        if completes == set(player_ids):
            break
        time.sleep(0.01)
    else:
        raise AssertionError("both completes not observed before timeout")

    progress_player_ids = {
        event.get("playerId") for event in events if event.get("type") == "ledger_updated"
    }
    assert progress_player_ids == set(player_ids)

    first_complete_index = next(
        index for index, event in enumerate(events) if event.get("type") == "complete"
    )
    progress_before_first_complete = {
        event.get("playerId")
        for event in events[:first_complete_index]
        if event.get("type") == "ledger_updated"
    }
    assert progress_before_first_complete == set(player_ids)

    end_stream_inline(scheduler, controller.scope, controller.stream_token)
    thread.join(timeout=2.0)
    assert stream_closed.is_set()


def test_a_preempted_streams_queued_events_are_not_delivered(
    sample_turn,
    monkeypatch,
    make_fleet_table_stream_scheduler,
):
    """A same-scope preempt cancels the old stream's runs while their events are queued."""
    scheduler = _install_admit_only_scheduler(monkeypatch, make_fleet_table_stream_scheduler)
    services = build_ephemeral_fleet_compute_services(
        sample_turn,
        persistence=memory_fleet_persistence(),
        game_id=628580,
        perspective=1,
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )
    scope = FleetTableStreamScope(
        game_id=628580, perspective=1, turn_number=sample_turn.settings.turn
    )
    stream_token = scheduler.begin_scope(scope)
    query_context = query_context_for_fleet_services(services, host_turn=sample_turn)
    rows: list[ScheduledFleetPlayer] = []
    for score in sample_turn.scores[:2]:
        registration = schedule_fleet_player_run(
            scheduler,
            turn=sample_turn,
            player_id=score.ownerid,
            game_id=628580,
            perspective=1,
            fleet_services=services,
            persistence=services.persistence,
            query_context=query_context,
            stream_token=stream_token,
        )
        assert registration is not None
        session = registration.session
        session.event_queue.put(
            fleet_ledger_updated_event(ledger={"ships": []}, host_turn_evidence_gaps=frozenset())
        )
        session.event_queue.put(fleet_complete_event(is_final=True, summary="done"))
        rows.append(ScheduledFleetPlayer(player_id=score.ownerid, session=session))

    scheduler.begin_scope(scope)
    delivered = list(
        drain_available_multiplex_events(
            tuple(rows),
            tag_player_id=False,
            event_to_wire_events=lambda row, event: iter((event,)),
        )
    )

    assert delivered == []
    assert all(stream_drain.is_closed(row.session.run_id) for row in rows)


def _unread_event_types(session: FleetPlayerStreamSession) -> list[object]:
    """The types of the events left on a run's queue, which no stream read."""
    unread: list[object] = []
    while True:
        try:
            unread.append(session.event_queue.get_nowait().get("type"))
        except queue.Empty:
            return unread


def _write_final_ledger(services, sample_turn, player_id: int) -> None:
    services.persistence.put_ledger(
        628580,
        1,
        sample_turn.settings.turn,
        player_id,
        PersistedFleetLedger(
            ledger=ensure_fleet_baseline_for_player(628580, 1, sample_turn, player_id),
            provenance=FleetMaterializationProvenance(
                turn_evidence_at_n=True,
                prior_ledger_at_n_minus_1=True,
            ),
        ),
    )


@pytest.mark.parametrize("is_first_submit_deferred", [False, True], ids=["inline", "lane-retry"])
def test_a_row_whose_ledger_becomes_final_before_its_accept_gets_one_terminal(
    sample_turn,
    monkeypatch,
    make_fleet_table_stream_scheduler,
    is_first_submit_deferred,
):
    """The ledger is written final between the row's admission and its accept.

    The accept's submit finds the root satisfied and plans nothing for it, so
    the root is registered as an ordinary node and completes at dispatch,
    publishing its outcome. The row paints one terminal, and the
    ``work_accepted`` queued after it is never delivered: the terminal closed
    the run's drain, and the event is still on the run's queue once the
    stream has ended. When the first submit defers its chain fill, the lane
    run completes the row the same way.
    """
    from api.analytics.fleet import fleet_table_stream_scheduler as scheduler_module
    from api.compute.runtime import reset_orchestrators_for_tests

    reset_orchestrators_for_tests()
    reset_fleet_table_stream_registry_for_tests()
    reset_fleet_table_stream_scheduler_for_tests()
    scheduler = make_fleet_table_stream_scheduler()
    services = build_ephemeral_fleet_compute_services(
        sample_turn,
        persistence=memory_fleet_persistence(),
        game_id=628580,
        perspective=1,
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )
    player_id = sample_turn.scores[0].ownerid
    submit_accepted_player_run = FleetTableStreamScheduler._submit_accepted_player_run
    accepted_sessions: list[FleetPlayerStreamSession] = []
    is_accepted = threading.Event()

    def write_final_then_submit(self, run) -> None:
        _write_final_ledger(services, sample_turn, player_id)
        submit_accepted_player_run(self, run)
        accepted_sessions.append(run.session)
        is_accepted.set()

    monkeypatch.setattr(
        scheduler_module.FleetTableStreamScheduler,
        "_submit_accepted_player_run",
        write_final_then_submit,
    )
    fill_threads: list[str] = []

    def fill_that_must_fetch_first(*args, **kwargs) -> None:
        """A chain fill that needs a fetch: it defers off the lane, and runs on it."""
        kwargs["before_fetch"]()
        fill_threads.append(threading.current_thread().name)
        prepare_dependency_chain_turns(*args, **kwargs)

    if is_first_submit_deferred:
        monkeypatch.setattr(
            "api.compute.orchestrator_submission.prepare_dependency_chain_turns",
            fill_that_must_fetch_first,
        )

    events: list[dict[str, object]] = []
    first_terminal = threading.Event()
    stream_closed = threading.Event()
    stream = iter_fleet_table_stream_events(
        sample_turn,
        (player_id,),
        reload_host_turn=lambda: sample_turn,
        game_id=628580,
        perspective=1,
        fleet_services=services,
        persistence=services.persistence,
        scheduler=scheduler,
        query_context=query_context_for_fleet_services(services, host_turn=sample_turn),
    )

    def _collect() -> None:
        try:
            for event in stream:
                events.append(event)
                if event.get("type") in ("complete", "error"):
                    first_terminal.set()
        finally:
            stream_closed.set()

    thread = threading.Thread(target=_collect, daemon=True)
    thread.start()
    try:
        assert first_terminal.wait(timeout=5.0), events
        # The accept has queued its work_accepted behind the terminal and woken the stream.
        assert is_accepted.wait(timeout=5.0), events
        (session,) = accepted_sessions
        assert stream_drain.is_closed(session.run_id)
    finally:
        controller = controller_for_scope(
            FleetTableStreamScope(
                game_id=628580, perspective=1, turn_number=sample_turn.settings.turn
            )
        )
        if controller is not None:
            end_stream_inline(scheduler, controller.scope, controller.stream_token)
        thread.join(timeout=2.0)
    assert stream_closed.is_set()

    row_events = [event for event in events if event.get("playerId") == player_id]
    terminals = [event for event in row_events if event.get("type") in ("complete", "error")]
    assert [terminal["type"] for terminal in terminals] == ["complete"], row_events
    assert row_events[-1] is terminals[0], row_events
    assert _unread_event_types(session) == ["work_accepted"]
    if is_first_submit_deferred:
        assert fill_threads == [BACKGROUND_LANE_THREAD_NAME]
