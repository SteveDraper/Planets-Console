"""Regression tests: table-stream scope teardown on all connect exit paths."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from api.analytics.fleet.fleet_table_stream_rows import iter_fleet_table_stream_events
from api.analytics.fleet.fleet_table_stream_scheduler import (
    FleetTableStreamScheduler,
    reset_fleet_table_stream_scheduler_for_tests,
)
from api.analytics.military_score_inference.inference_scheduler import (
    InferenceRowScheduler,
    reset_inference_row_scheduler_for_tests,
)
from api.analytics.military_score_inference.inference_stream_rows import (
    iter_scores_table_inference_events,
)
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.military_score_inference.inference_table_stream_controller import (
    InferenceTableStreamController,
)
from api.analytics.military_score_inference.search_effort import DEFAULT_SEARCH_EFFORT_LEVEL
from api.streaming.table_stream.connect import AdmissionDispatch
from api.streaming.table_stream.scoped_connect import iter_table_stream_connect_with_scope
from api_test_support.export_chain_test_fixtures import (
    PROCESS_SCOPE_NODE_VIEWS,
    memory_fleet_persistence,
)
from api_test_support.fleet_compute_services_helpers import build_ephemeral_fleet_compute_services

from tests.fleet_table_stream_test_helpers import query_context_for_fleet_services
from tests.table_stream_test_helpers import wait_for_stream_ends

ASSETS_DIR = Path(__file__).resolve().parent.parent / "api" / "storage" / "assets"


@pytest.fixture
def persistence(memory_backend):
    from api.analytics.fleet.persistence import FleetSnapshotPersistenceService

    return FleetSnapshotPersistenceService(memory_backend)


@pytest.fixture
def memory_backend():
    from api.storage.memory_asset import MemoryAssetBackend

    backend = MemoryAssetBackend(initial={})
    with open(ASSETS_DIR / "game_info_sample.json") as handle:
        backend.put("games/628580/info", json.load(handle))
    with open(ASSETS_DIR / "turn_sample.json") as handle:
        backend.put("games/628580/1/turns/111", json.load(handle))
    return backend


def _install_scores_scheduler(
    monkeypatch: pytest.MonkeyPatch, make_inference_scheduler
) -> InferenceRowScheduler:
    reset_inference_row_scheduler_for_tests()
    scheduler = make_inference_scheduler(worker_count=0)

    def _get_scheduler() -> InferenceRowScheduler:
        return scheduler

    monkeypatch.setattr(
        "api.analytics.military_score_inference.inference_scheduler.get_inference_row_scheduler",
        _get_scheduler,
    )
    monkeypatch.setattr(
        "api.analytics.military_score_inference.inference_stream_rows.get_inference_row_scheduler",
        _get_scheduler,
    )
    return scheduler


def _install_fleet_scheduler(
    monkeypatch: pytest.MonkeyPatch, make_fleet_table_stream_scheduler
) -> FleetTableStreamScheduler:
    from api.compute.pools import reset_compute_worker_pool_for_tests
    from api.compute.runtime import reset_orchestrators_for_tests

    reset_orchestrators_for_tests()
    reset_compute_worker_pool_for_tests(worker_count=1)
    reset_fleet_table_stream_scheduler_for_tests()
    scheduler = make_fleet_table_stream_scheduler()

    def _get_scheduler() -> FleetTableStreamScheduler:
        return scheduler

    monkeypatch.setattr(
        "api.analytics.fleet.fleet_table_stream_rows.get_fleet_table_stream_scheduler",
        _get_scheduler,
    )
    return scheduler


def test_scores_empty_player_ids_releases_scope_for_reconnect(
    sample_turn, monkeypatch, make_inference_scheduler
):
    scheduler = _install_scores_scheduler(monkeypatch, make_inference_scheduler)

    first = iter_scores_table_inference_events(
        sample_turn,
        (),
        reload_host_turn=lambda: sample_turn,
        game_id=628580,
        perspective=1,
        scheduler=scheduler,
        search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
    )
    assert next(first) == {"type": "globalPause", "paused": False}
    first.close()

    wait_for_stream_ends(scheduler)
    assert not scheduler._scope_guard.has_active_table_stream

    second = iter_scores_table_inference_events(
        sample_turn,
        (),
        reload_host_turn=lambda: sample_turn,
        game_id=628580,
        perspective=1,
        scheduler=scheduler,
        search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
    )
    try:
        event = next(second)
        assert event == {"type": "globalPause", "paused": False}
    finally:
        second.close()


def test_scores_schedule_failed_releases_scope_for_reconnect(
    sample_turn, monkeypatch, make_inference_scheduler
):
    scheduler = _install_scores_scheduler(monkeypatch, make_inference_scheduler)
    player_id = sample_turn.scores[0].ownerid

    def _failing_dispatch(
        self: InferenceTableStreamController,
        player_id: int,
        admission: object,
    ) -> AdmissionDispatch:
        return AdmissionDispatch(schedule_failed=True)

    monkeypatch.setattr(
        InferenceTableStreamController,
        "dispatch_admission",
        _failing_dispatch,
    )

    stream = iter_scores_table_inference_events(
        sample_turn,
        (player_id,),
        reload_host_turn=lambda: sample_turn,
        game_id=628580,
        perspective=1,
        scheduler=scheduler,
        search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
    )
    events = list(stream)
    assert events[0] == {"type": "globalPause", "paused": False}
    wait_for_stream_ends(scheduler)
    assert not scheduler._scope_guard.has_active_table_stream

    replacement = iter_scores_table_inference_events(
        sample_turn,
        (player_id,),
        reload_host_turn=lambda: sample_turn,
        game_id=628580,
        perspective=1,
        scheduler=scheduler,
        search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
    )
    try:
        next(replacement)
    finally:
        replacement.close()


def test_scores_lost_ownership_mid_connect_releases_scope_for_reconnect(
    sample_turn, monkeypatch, make_inference_scheduler
):
    scheduler = _install_scores_scheduler(monkeypatch, make_inference_scheduler)
    player_ids = tuple(row.ownerid for row in sample_turn.scores[:3])
    admission_calls = 0
    original_resolve = InferenceTableStreamController.resolve_row_admission
    preempting_stream = None

    def _resolve_then_preempt(
        self: InferenceTableStreamController,
        player_id: int,
        *,
        force_schedule: bool = False,
    ):
        nonlocal admission_calls, preempting_stream
        admission_calls += 1
        if admission_calls == 2:
            preempting_stream = iter_scores_table_inference_events(
                sample_turn,
                (),
                reload_host_turn=lambda: sample_turn,
                game_id=628580,
                perspective=1,
                scheduler=scheduler,
                search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
            )
            next(preempting_stream)
        return original_resolve(self, player_id, force_schedule=force_schedule)

    monkeypatch.setattr(
        InferenceTableStreamController,
        "resolve_row_admission",
        _resolve_then_preempt,
    )

    stream = iter_scores_table_inference_events(
        sample_turn,
        player_ids,
        reload_host_turn=lambda: sample_turn,
        game_id=628580,
        perspective=1,
        scheduler=scheduler,
        search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
    )
    list(stream)

    assert preempting_stream is not None
    preempting_stream.close()

    wait_for_stream_ends(scheduler)
    assert not scheduler._scope_guard.has_active_table_stream

    replacement = iter_scores_table_inference_events(
        sample_turn,
        (player_ids[0],),
        reload_host_turn=lambda: sample_turn,
        game_id=628580,
        perspective=1,
        scheduler=scheduler,
        search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
    )
    try:
        next(replacement)
    finally:
        replacement.close()


def test_fleet_empty_player_ids_releases_scope_for_reconnect(
    sample_turn, monkeypatch, persistence, make_fleet_table_stream_scheduler
):
    scheduler = _install_fleet_scheduler(monkeypatch, make_fleet_table_stream_scheduler)
    services = build_ephemeral_fleet_compute_services(
        sample_turn,
        persistence=memory_fleet_persistence(),
        game_id=628580,
        perspective=1,
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )

    first = iter_fleet_table_stream_events(
        sample_turn,
        (),
        reload_host_turn=lambda: sample_turn,
        game_id=628580,
        perspective=1,
        fleet_services=services,
        persistence=persistence,
        scheduler=scheduler,
        query_context=query_context_for_fleet_services(services, host_turn=sample_turn),
    )
    first.close()

    wait_for_stream_ends(scheduler)
    assert not scheduler._scope_guard.has_active_table_stream

    second = iter_fleet_table_stream_events(
        sample_turn,
        (),
        reload_host_turn=lambda: sample_turn,
        game_id=628580,
        perspective=1,
        fleet_services=services,
        persistence=persistence,
        scheduler=scheduler,
        query_context=query_context_for_fleet_services(services, host_turn=sample_turn),
    )
    try:
        events = list(second)
        assert events == []
    finally:
        second.close()


def test_fleet_schedule_failed_releases_scope_for_reconnect(
    sample_turn, monkeypatch, persistence, make_fleet_table_stream_scheduler
):
    from api.analytics.fleet.fleet_table_stream_controller import FleetTableStreamController

    scheduler = _install_fleet_scheduler(monkeypatch, make_fleet_table_stream_scheduler)
    services = build_ephemeral_fleet_compute_services(
        sample_turn,
        persistence=memory_fleet_persistence(),
        game_id=628580,
        perspective=1,
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )
    player_id = sample_turn.scores[0].ownerid

    def _failing_dispatch(
        self: FleetTableStreamController,
        player_id: int,
        admission: object,
    ) -> AdmissionDispatch:
        return AdmissionDispatch(schedule_failed=True)

    monkeypatch.setattr(
        FleetTableStreamController,
        "dispatch_admission",
        _failing_dispatch,
    )

    stream = iter_fleet_table_stream_events(
        sample_turn,
        (player_id,),
        reload_host_turn=lambda: sample_turn,
        game_id=628580,
        perspective=1,
        fleet_services=services,
        persistence=persistence,
        scheduler=scheduler,
        query_context=query_context_for_fleet_services(services, host_turn=sample_turn),
    )
    list(stream)
    wait_for_stream_ends(scheduler)
    assert not scheduler._scope_guard.has_active_table_stream

    replacement = iter_fleet_table_stream_events(
        sample_turn,
        (),
        reload_host_turn=lambda: sample_turn,
        game_id=628580,
        perspective=1,
        fleet_services=services,
        persistence=persistence,
        scheduler=scheduler,
        query_context=query_context_for_fleet_services(services, host_turn=sample_turn),
    )
    try:
        list(replacement)
    finally:
        replacement.close()


def test_fleet_lost_ownership_mid_connect_releases_scope_for_reconnect(
    sample_turn, monkeypatch, persistence, make_fleet_table_stream_scheduler
):
    from api.analytics.fleet.chain import ensure_fleet_baseline_for_player
    from api.analytics.fleet.fleet_table_stream_rows import resolve_player_stream_admission
    from api.analytics.fleet.types import FleetMaterializationProvenance, PersistedFleetLedger
    from api.analytics.turn_roster import iter_turn_players

    scheduler = _install_fleet_scheduler(monkeypatch, make_fleet_table_stream_scheduler)
    services = build_ephemeral_fleet_compute_services(
        sample_turn,
        persistence=memory_fleet_persistence(),
        game_id=628580,
        perspective=1,
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )
    services = replace(services, persistence=persistence)
    player_ids = tuple(player.id for player in list(iter_turn_players(sample_turn))[:3])
    for player_id in player_ids:
        persistence.put_ledger(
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
    admission_calls = 0
    preempting_stream = None
    original_resolve = resolve_player_stream_admission

    def _resolve_then_preempt(*args, **kwargs):
        nonlocal admission_calls, preempting_stream
        admission_calls += 1
        if admission_calls == 2:
            preempting_stream = iter_fleet_table_stream_events(
                sample_turn,
                (),
                reload_host_turn=lambda: sample_turn,
                game_id=628580,
                perspective=1,
                fleet_services=services,
                persistence=persistence,
                scheduler=scheduler,
                query_context=query_context_for_fleet_services(services, host_turn=sample_turn),
            )
            list(preempting_stream)
        return original_resolve(*args, **kwargs)

    monkeypatch.setattr(
        "api.analytics.fleet.fleet_table_stream_controller.resolve_player_stream_admission",
        _resolve_then_preempt,
    )

    stream = iter_fleet_table_stream_events(
        sample_turn,
        player_ids,
        reload_host_turn=lambda: sample_turn,
        game_id=628580,
        perspective=1,
        fleet_services=services,
        persistence=persistence,
        scheduler=scheduler,
        query_context=query_context_for_fleet_services(services, host_turn=sample_turn),
    )
    list(stream)

    assert preempting_stream is not None
    preempting_stream.close()

    wait_for_stream_ends(scheduler)
    assert not scheduler._scope_guard.has_active_table_stream

    replacement = iter_fleet_table_stream_events(
        sample_turn,
        (),
        reload_host_turn=lambda: sample_turn,
        game_id=628580,
        perspective=1,
        fleet_services=services,
        persistence=persistence,
        scheduler=scheduler,
        query_context=query_context_for_fleet_services(services, host_turn=sample_turn),
    )
    try:
        list(replacement)
    finally:
        replacement.close()


def test_scores_policy_factory_failure_releases_scope_for_reconnect(
    sample_turn, monkeypatch, make_inference_scheduler
):
    scheduler = _install_scores_scheduler(monkeypatch, make_inference_scheduler)
    stream_scope = InferenceStreamScope(game_id=628580, perspective=1, turn_number=111)

    def _failing_policy_factory(_stream_token: str):
        raise RuntimeError("policy construction failed")

    stream = iter_table_stream_connect_with_scope(
        scheduler=scheduler,
        scope=stream_scope,
        policy_factory=_failing_policy_factory,
        player_ids=(),
    )
    with pytest.raises(RuntimeError, match="policy construction failed"):
        next(stream)

    wait_for_stream_ends(scheduler)
    assert not scheduler._scope_guard.has_active_table_stream

    replacement = iter_scores_table_inference_events(
        sample_turn,
        (),
        reload_host_turn=lambda: sample_turn,
        game_id=628580,
        perspective=1,
        scheduler=scheduler,
        search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
    )
    try:
        assert next(replacement) == {"type": "globalPause", "paused": False}
    finally:
        replacement.close()


def test_fleet_policy_factory_failure_releases_scope_for_reconnect(
    sample_turn, monkeypatch, persistence, make_fleet_table_stream_scheduler
):
    from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope

    scheduler = _install_fleet_scheduler(monkeypatch, make_fleet_table_stream_scheduler)
    services = build_ephemeral_fleet_compute_services(
        sample_turn,
        persistence=memory_fleet_persistence(),
        game_id=628580,
        perspective=1,
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )
    stream_scope = FleetTableStreamScope(game_id=628580, perspective=1, turn_number=111)

    def _failing_policy_factory(_stream_token: str):
        raise RuntimeError("policy construction failed")

    stream = iter_table_stream_connect_with_scope(
        scheduler=scheduler,
        scope=stream_scope,
        policy_factory=_failing_policy_factory,
        player_ids=(),
    )
    with pytest.raises(RuntimeError, match="policy construction failed"):
        next(stream)

    wait_for_stream_ends(scheduler)
    assert not scheduler._scope_guard.has_active_table_stream

    replacement = iter_fleet_table_stream_events(
        sample_turn,
        (),
        reload_host_turn=lambda: sample_turn,
        game_id=628580,
        perspective=1,
        fleet_services=services,
        persistence=persistence,
        scheduler=scheduler,
        query_context=query_context_for_fleet_services(services, host_turn=sample_turn),
    )
    try:
        assert list(replacement) == []
    finally:
        replacement.close()
