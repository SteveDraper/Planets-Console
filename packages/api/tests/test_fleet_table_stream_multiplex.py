"""Tests for fleet table stream multiplex connect admission."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

import pytest
from api.analytics.fleet.fleet_table_player_run import FleetPlayerStreamSession
from api.analytics.fleet.fleet_table_stream_registry import (
    controller_for_scope,
    reset_fleet_table_stream_registry_for_tests,
)
from api.analytics.fleet.fleet_table_stream_rows import iter_fleet_table_stream_events
from api.analytics.fleet.fleet_table_stream_scheduler import (
    FleetTableStreamScheduler,
    reset_fleet_table_stream_scheduler_for_tests,
)
from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope
from api.compute.orchestrator import ComputeHandle, ComputeNodeRun, ComputeRequest
from api.compute.orchestrator_observers import OrchestratorObservers
from api.compute.submission_open import SubmissionOpen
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
