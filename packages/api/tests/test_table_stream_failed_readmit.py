"""A failed table-stream re-admit closes its row with an error on the real controllers.

The reschedule's submit raises a ``DependencyChainFillError`` at depth 0, as a
chain fill whose turn cannot be fetched does. The row's error terminal goes onto
pending wire and its drain is closed; the run it registered is released; a
replacement that a newer attempt installed meanwhile is left untouched.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import pytest
from api.analytics.export_turn_fill import DependencyChainFillError
from api.analytics.fleet.fleet_table_stream_controller import FleetTableStreamController
from api.analytics.fleet.fleet_table_stream_registry import (
    reset_fleet_table_stream_registry_for_tests,
)
from api.analytics.fleet.fleet_table_stream_rows import SchedulePlayerAdmission
from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.military_score_inference.inference_stream_rows import (
    CachedCompleteRowAdmission,
)
from api.analytics.military_score_inference.inference_table_stream_controller import (
    InferenceTableStreamController,
)
from api.analytics.military_score_inference.inference_table_stream_registry import (
    reset_inference_table_stream_registry_for_tests,
)
from api.analytics.scores.tier_row_run_registry import get_row_run
from api.analytics.walk_row_reschedule import reschedule_walk_rows
from api.compute.orchestrator_background_lane import BACKGROUND_LANE_THREAD_NAME
from api.compute.pools import reset_compute_worker_pool_for_tests
from api.compute.runtime import get_compute_orchestrator, reset_orchestrators_for_tests
from api.services.inference_invalidation_service import InferenceInvalidationService
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.storage.memory_asset import MemoryAssetBackend
from api.streaming.table_stream import stream_drain
from api.streaming.table_stream.row_stream_resolution import RowStreamResolutionState
from api.streaming.table_stream.row_stream_resolution_registry import get_stream_resolution
from api_test_support.export_chain_test_fixtures import (
    NO_STORED_TURNS,
    PROCESS_SCOPE_NODE_VIEWS,
    SettingsOnlyTurnFacts,
)
from api_test_support.fleet_compute_services_helpers import build_ephemeral_fleet_compute_services

from tests.compute_orchestrator_fixtures import LANE_FILL_WAIT_SECONDS
from tests.fleet_table_stream_test_helpers import query_context_for_fleet_services
from tests.scores_row_lifecycle_test_helpers import (
    _patch_scores_dag_without_fleet_deps,
    attach_active_table_stream,
)
from tests.table_stream_test_helpers import end_stream_inline

pytestmark = pytest.mark.allows_contained_callback_errors

_CHAIN_FILL_ERROR = DependencyChainFillError(
    "turn 5 could not be fetched", reason="turn_fetch_failed", missing_turn=5
)


def _fail_chain_fill(monkeypatch, *, before_raise: Callable[[], None] = lambda: None) -> None:
    """Make the next orchestrator submit's chain fill raise; later submits fill nothing."""
    calls: list[None] = []

    def prepare(*_args, **_kwargs) -> None:
        if calls:
            return
        calls.append(None)
        before_raise()
        raise _CHAIN_FILL_ERROR

    monkeypatch.setattr(
        "api.compute.orchestrator_submission.prepare_dependency_chain_turns", prepare
    )


def _defer_then_fail_chain_fill(monkeypatch) -> list[str]:
    """The next submit's fill must fetch; it defers off the lane, and fails there.

    Returns the thread names the fill ran on, in order.
    """
    fill_threads: list[str] = []

    def prepare(*_args, before_fetch, **_kwargs) -> None:
        fill_threads.append(threading.current_thread().name)
        if len(fill_threads) > 2:
            return
        before_fetch()
        raise _CHAIN_FILL_ERROR

    monkeypatch.setattr(
        "api.compute.orchestrator_submission.prepare_dependency_chain_turns", prepare
    )
    return fill_threads


def _drain_lane() -> None:
    assert get_compute_orchestrator().drain_background_lane(timeout=LANE_FILL_WAIT_SECONDS)


def _reschedule_on_another_thread(controller, player_id: int) -> None:
    """Reschedule as a concurrent wake would, off the thread whose root plan is open."""
    outcome: list[bool] = []
    thread = threading.Thread(
        target=lambda: outcome.append(controller.reschedule_player(player_id))
    )
    thread.start()
    thread.join(timeout=10.0)
    assert outcome == [True]


def _errors(controller) -> list[dict[str, object]]:
    return [event for event in controller.pending_wire_events if event["type"] == "error"]


@pytest.fixture
def scores_controller(
    sample_turn, monkeypatch, make_inference_scheduler
) -> Iterator[InferenceTableStreamController]:
    """A scores stream with two rows admitted and running on a workerless orchestrator."""
    reset_inference_table_stream_registry_for_tests()
    reset_orchestrators_for_tests()
    reset_compute_worker_pool_for_tests(worker_count=0)
    scheduler = make_inference_scheduler()
    _patch_scores_dag_without_fleet_deps(monkeypatch)
    player_ids = tuple(row.ownerid for row in sample_turn.scores[:2])
    controller, _rows, _wake = attach_active_table_stream(sample_turn, scheduler, player_ids)
    controller.pending_wire_events.clear()
    yield controller
    end_stream_inline(scheduler, controller.scope, controller.stream_token)
    reset_inference_table_stream_registry_for_tests()
    reset_orchestrators_for_tests()
    reset_compute_worker_pool_for_tests(worker_count=1)


def _assert_scores_row_closed_with_the_error(
    controller: InferenceTableStreamController, player_id: int
) -> None:
    failed_run_id = controller.scheduled_rows[player_id].session.run_id
    assert _errors(controller) == [
        {
            "type": "error",
            "detail": str(_CHAIN_FILL_ERROR),
            "playerId": player_id,
            "runId": failed_run_id,
        }
    ]
    assert stream_drain.is_closed(failed_run_id)
    assert failed_run_id not in controller.scheduler._runs
    assert get_row_run(failed_run_id) is None
    resolution = get_stream_resolution(failed_run_id)
    assert resolution is not None
    assert resolution.state is RowStreamResolutionState.SOFT_PROVISIONAL


def test_scores_failed_readmit_closes_the_row_and_releases_its_run(scores_controller, monkeypatch):
    controller = scores_controller
    failing_player, other_player = controller.player_ids
    other_run_id = controller.scheduled_rows[other_player].session.run_id
    _fail_chain_fill(monkeypatch)

    assert controller.reschedule_player(failing_player) is True

    _assert_scores_row_closed_with_the_error(controller, failing_player)
    assert controller.scheduled_rows[other_player].session.run_id == other_run_id
    assert not stream_drain.is_closed(other_run_id)


def test_scores_readmit_whose_fill_fails_on_the_lane_closes_the_row(
    scores_controller, monkeypatch, hold_background_lane
):
    controller = scores_controller
    failing_player, other_player = controller.player_ids
    other_run_id = controller.scheduled_rows[other_player].session.run_id
    fill_threads = _defer_then_fail_chain_fill(monkeypatch)
    release = hold_background_lane(get_compute_orchestrator())

    assert controller.reschedule_player(failing_player) is True
    assert _errors(controller) == []
    release.set()
    _drain_lane()

    assert fill_threads == [threading.current_thread().name, BACKGROUND_LANE_THREAD_NAME]
    _assert_scores_row_closed_with_the_error(controller, failing_player)
    assert controller.scheduled_rows[other_player].session.run_id == other_run_id


def test_scores_failed_readmit_leaves_a_newer_run_untouched(scores_controller, monkeypatch):
    controller = scores_controller
    player_id = controller.player_ids[0]
    _fail_chain_fill(
        monkeypatch, before_raise=lambda: _reschedule_on_another_thread(controller, player_id)
    )

    assert controller.reschedule_player(player_id) is True

    replacement_run_id = controller.scheduled_rows[player_id].session.run_id
    assert _errors(controller) == []
    assert replacement_run_id in controller.scheduler._runs
    assert not stream_drain.is_closed(replacement_run_id)
    assert get_stream_resolution(replacement_run_id) is None
    assert len(controller.scheduler._runs) == len(controller.player_ids)


def test_scores_failed_readmit_leaves_a_cached_complete_replacement_untouched(
    scores_controller, monkeypatch
):
    controller = scores_controller
    player_id = controller.player_ids[0]
    cached_complete = {"type": "complete", "summary": "cached"}

    def replace_with_cached_complete() -> None:
        monkeypatch.setattr(
            controller,
            "resolve_row_admission",
            lambda _player_id, **_kwargs: CachedCompleteRowAdmission(event=cached_complete),
        )
        _reschedule_on_another_thread(controller, player_id)

    _fail_chain_fill(monkeypatch, before_raise=replace_with_cached_complete)

    assert controller.reschedule_player(player_id) is True

    assert _errors(controller) == []
    assert player_id not in controller.scheduled_rows
    # The failed attempt's prelude was pushed at its install, before its submit raised.
    assert [event["type"] for event in controller.pending_wire_events] == [
        "no_stored_row",
        "complete",
    ]
    assert controller.pending_wire_events[-1]["playerId"] == player_id


def test_scores_reschedule_all_closes_only_the_failed_row(scores_controller, monkeypatch):
    controller = scores_controller
    failing_player, other_player = controller.player_ids
    _fail_chain_fill(monkeypatch)

    assert controller.reschedule_all_rows(force_schedule=True) is True

    _assert_scores_row_closed_with_the_error(controller, failing_player)
    other_run_id = controller.scheduled_rows[other_player].session.run_id
    assert other_run_id in controller.scheduler._runs
    assert not stream_drain.is_closed(other_run_id)


@dataclass(frozen=True)
class _WalkKey:
    player_id: int


@dataclass(frozen=True)
class _LiveStream:
    controller: InferenceTableStreamController

    def is_live(self) -> bool:
        return True


@dataclass(frozen=True)
class _WalkRow:
    key: _WalkKey
    stream: _LiveStream


def test_reschedule_walk_rows_continues_past_a_failing_row(scores_controller, monkeypatch):
    controller = scores_controller
    failing_player, other_player = controller.player_ids
    other_run_id = controller.scheduled_rows[other_player].session.run_id
    _fail_chain_fill(monkeypatch)

    reschedule_walk_rows(
        _WalkRow(key=_WalkKey(player_id), stream=_LiveStream(controller))
        for player_id in (failing_player, other_player)
    )

    _assert_scores_row_closed_with_the_error(controller, failing_player)
    assert controller.scheduled_rows[other_player].session.run_id != other_run_id


def test_recompute_host_turn_succeeds_when_a_row_readmit_fails(scores_controller, monkeypatch):
    controller = scores_controller
    failing_player = controller.player_ids[0]
    scheduler = controller.scheduler
    scheduler.pause_globally(controller.scope)
    invalidation = InferenceInvalidationService(
        InferenceRowPersistenceService(MemoryAssetBackend(initial={})),
        scheduler=scheduler,
        stored_turn_facts=SettingsOnlyTurnFacts(NO_STORED_TURNS),
    )
    _fail_chain_fill(monkeypatch)

    invalidation.recompute_host_turn(
        controller.game_id, controller.perspective, controller.scope.turn_number
    )

    _assert_scores_row_closed_with_the_error(controller, failing_player)
    assert scheduler.global_pause_status(controller.scope)["paused"] is False


@pytest.fixture
def fleet_controller(
    sample_turn, monkeypatch, request, make_fleet_table_stream_scheduler
) -> FleetTableStreamController:
    """A fleet stream whose rows are always scheduled, on a workerless orchestrator."""
    reset_fleet_table_stream_registry_for_tests()
    reset_orchestrators_for_tests()
    reset_compute_worker_pool_for_tests(worker_count=0)
    scheduler = make_fleet_table_stream_scheduler()
    persistence = FleetSnapshotPersistenceService(MemoryAssetBackend(initial={}))
    fleet_services = build_ephemeral_fleet_compute_services(
        sample_turn,
        persistence=persistence,
        game_id=628580,
        perspective=1,
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )
    scope = FleetTableStreamScope(
        game_id=628580, perspective=1, turn_number=sample_turn.settings.turn
    )
    controller = FleetTableStreamController(
        scope=scope,
        stream_token=scheduler.begin_scope(scope),
        turn=sample_turn,
        player_ids=tuple(row.ownerid for row in sample_turn.scores[:2]),
        scheduler=scheduler,
        fleet_services=fleet_services,
        persistence=persistence,
        query_context=query_context_for_fleet_services(fleet_services, host_turn=sample_turn),
    )
    controller.attach()
    monkeypatch.setattr(
        "api.analytics.fleet.fleet_table_stream_controller.resolve_player_stream_admission",
        lambda *_args, **_kwargs: SchedulePlayerAdmission(),
    )

    def cleanup() -> None:
        end_stream_inline(scheduler, controller.scope, controller.stream_token)
        reset_fleet_table_stream_registry_for_tests()
        reset_orchestrators_for_tests()
        reset_compute_worker_pool_for_tests(worker_count=1)

    request.addfinalizer(cleanup)
    return controller


def test_fleet_failed_readmit_closes_the_row_and_releases_its_run(fleet_controller, monkeypatch):
    controller = fleet_controller
    player_id = controller.player_ids[0]
    _fail_chain_fill(monkeypatch)

    assert controller.reschedule_player(player_id) is True

    failed_session = controller.scheduled_rows[player_id].session
    assert _errors(controller) == [
        {"type": "error", "detail": str(_CHAIN_FILL_ERROR), "playerId": player_id}
    ]
    assert stream_drain.is_closed(failed_session.run_id)
    assert failed_session.run_id not in controller.scheduler._runs
    assert failed_session.cancel_token.is_cancelled()


def test_fleet_readmit_whose_fill_fails_on_the_lane_closes_the_row(
    fleet_controller, monkeypatch, hold_background_lane
):
    controller = fleet_controller
    player_id = controller.player_ids[0]
    fill_threads = _defer_then_fail_chain_fill(monkeypatch)
    release = hold_background_lane(get_compute_orchestrator())

    assert controller.reschedule_player(player_id) is True
    assert _errors(controller) == []
    release.set()
    _drain_lane()

    failed_session = controller.scheduled_rows[player_id].session
    assert fill_threads == [threading.current_thread().name, BACKGROUND_LANE_THREAD_NAME]
    assert _errors(controller) == [
        {"type": "error", "detail": str(_CHAIN_FILL_ERROR), "playerId": player_id}
    ]
    assert stream_drain.is_closed(failed_session.run_id)
    assert failed_session.run_id not in controller.scheduler._runs


def test_fleet_failed_readmit_leaves_a_newer_run_untouched(fleet_controller, monkeypatch):
    controller = fleet_controller
    player_id = controller.player_ids[0]
    _fail_chain_fill(
        monkeypatch, before_raise=lambda: _reschedule_on_another_thread(controller, player_id)
    )

    assert controller.reschedule_player(player_id) is True

    replacement = controller.scheduled_rows[player_id].session
    assert _errors(controller) == []
    assert replacement.run_id in controller.scheduler._runs
    assert not replacement.cancel_token.is_cancelled()
    assert not stream_drain.is_closed(replacement.run_id)
