"""The fleet scope-outcome listener against stream state dropped on another thread."""

from __future__ import annotations

import threading
from dataclasses import replace

from api.analytics.fleet.fleet_table_stream_rows import schedule_fleet_player_run
from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope
from api.compute.orchestrator_observers import ScopeLifecycleSnapshot
from api_test_support.export_chain_test_fixtures import (
    PROCESS_SCOPE_NODE_VIEWS,
    memory_fleet_persistence,
)
from api_test_support.fleet_compute_services_helpers import build_ephemeral_fleet_compute_services

from tests.fleet_table_stream_test_helpers import query_context_for_fleet_services

SCOPE_CHANGE_JOIN_SECONDS = 5.0


def test_an_empty_complete_reloads_while_a_scope_change_drops_the_stream_state(
    sample_turn, make_fleet_table_stream_scheduler, monkeypatch
) -> None:
    """The reload reads the run's binding, so a concurrent scope change cannot break it.

    The scope change runs inside the storage reload and must finish while the
    listener waits on it, so the listener holds no scheduler lock there. The
    run gets no error event, because an empty result defers to persistence.
    """
    scheduler = make_fleet_table_stream_scheduler()
    services = build_ephemeral_fleet_compute_services(
        sample_turn,
        persistence=memory_fleet_persistence(),
        game_id=628580,
        perspective=1,
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )
    stream_scope = FleetTableStreamScope(
        game_id=628580, perspective=1, turn_number=sample_turn.settings.turn
    )
    scheduled = schedule_fleet_player_run(
        scheduler,
        turn=sample_turn,
        player_id=sample_turn.scores[0].ownerid,
        game_id=628580,
        perspective=1,
        fleet_services=services,
        persistence=services.persistence,
        query_context=query_context_for_fleet_services(services, host_turn=sample_turn),
        stream_token=scheduler.begin_scope(stream_scope),
    )
    assert scheduled is not None
    session = scheduled.session
    root_scope = scheduler._runs[session.run_id].root_scope
    reloaded: list[tuple[int, int, int, int]] = []

    def get_ledger_during_a_scope_change(game_id, perspective, turn, player_id):
        reloaded.append((game_id, perspective, turn, player_id))
        other_scope = replace(stream_scope, turn_number=stream_scope.turn_number + 1)
        scope_change = threading.Thread(target=scheduler.begin_scope, args=(other_scope,))
        scope_change.start()
        scope_change.join(timeout=SCOPE_CHANGE_JOIN_SECONDS)
        assert not scope_change.is_alive()
        return None

    monkeypatch.setattr(services.persistence, "get_ledger", get_ledger_during_a_scope_change)

    scheduler._on_orchestrator_scope_outcome(
        ScopeLifecycleSnapshot(
            scope=root_scope,
            state="complete",
            execution_generation=0,
            result_wire={},
            error=None,
        ),
    )

    assert reloaded == [
        (root_scope.game_id, root_scope.perspective, root_scope.turn, root_scope.player_id)
    ]
    assert session.cancel_token.is_cancelled()
    events = []
    while not session.event_queue.empty():
        events.append(session.event_queue.get_nowait())
    assert not any(event.get("type") == "error" for event in events), events


def test_an_empty_complete_with_no_final_stored_ledger_paints_nothing(
    sample_turn, make_fleet_table_stream_scheduler, monkeypatch
) -> None:
    """A satisfied root whose ledger stopped being final leaves the row to its wake."""
    scheduler = make_fleet_table_stream_scheduler()
    services = build_ephemeral_fleet_compute_services(
        sample_turn,
        persistence=memory_fleet_persistence(),
        game_id=628580,
        perspective=1,
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )
    stream_scope = FleetTableStreamScope(
        game_id=628580, perspective=1, turn_number=sample_turn.settings.turn
    )
    scheduled = schedule_fleet_player_run(
        scheduler,
        turn=sample_turn,
        player_id=sample_turn.scores[0].ownerid,
        game_id=628580,
        perspective=1,
        fleet_services=services,
        persistence=services.persistence,
        query_context=query_context_for_fleet_services(services, host_turn=sample_turn),
        stream_token=scheduler.begin_scope(stream_scope),
    )
    assert scheduled is not None
    session = scheduled.session
    root_scope = scheduler._runs[session.run_id].root_scope
    monkeypatch.setattr(services.persistence, "get_ledger", lambda *_scope: None)

    scheduler._on_orchestrator_scope_outcome(
        ScopeLifecycleSnapshot(
            scope=root_scope,
            state="complete",
            execution_generation=0,
            result_wire={},
            error=None,
        ),
    )

    assert not session.cancel_token.is_cancelled()
    events = []
    while not session.event_queue.empty():
        events.append(session.event_queue.get_nowait())
    assert not any(event.get("type") == "error" for event in events), events
