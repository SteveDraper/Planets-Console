"""The orchestrator's background lane: one serial thread for work handed off the caller's thread.

``run_in_background_lane`` queues its post behind the post-lock callbacks
already queued, runs each item contained on the lane thread, and never waits
on the lane. The lane is a no-wait context, like a drain or a step. Test
reset closes the lane before it drops the singleton, and scheduler teardowns
drain it before they unregister their callbacks.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

import pytest
from api.analytics.fleet.fleet_table_stream_scheduler import FleetTableStreamScheduler
from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
from api.compute import ComputeOrchestrator, ComputeRequest, build_compute_registry
from api.compute.errors import NestedBlockingWaitError
from api.compute.orchestrator_background_lane import BACKGROUND_LANE_THREAD_NAME
from api.compute.runtime import (
    get_compute_orchestrator,
    peek_compute_orchestrator,
    shutdown_compute_orchestrator_for_tests,
)
from api.off_lock_runner import OffLockRunnerClosedError
from api.services.in_flight_orchestrator import in_flight_orchestrator

from tests.compute_orchestrator_fixtures import (
    inline_compute_registration,
    make_compute_scope,
    make_export_scope,
)
from tests.contained_callback_guard import CONTAINMENT_LOGGER
from tests.fixtures.export_framework.diamond_exports import SHARED_ID
from tests.fixtures.export_framework.harness import (
    DIAMOND_FIXTURE_EXPORT_REGISTRY,
    make_fixture_query_context,
)

WAIT_SECONDS = 2.0
LANE_LABEL = "Background lane work"


class _LaneWorkFailed(RuntimeError):
    pass


def _raise_lane_failure() -> None:
    raise _LaneWorkFailed("lane work failed")


@pytest.fixture
def orchestrator():
    orchestrator = ComputeOrchestrator(
        compute_registry=build_compute_registry((inline_compute_registration(SHARED_ID),))
    )
    yield orchestrator
    orchestrator.close_background_lane(timeout=WAIT_SECONDS)


def _held_lane(orchestrator: ComputeOrchestrator) -> threading.Event:
    """Occupy the lane until the returned event is set (or the wait times out)."""
    release = threading.Event()
    orchestrator.run_in_background_lane(lambda: release.wait(WAIT_SECONDS))
    return release


def _release_after(release: threading.Event, seconds: float) -> threading.Timer:
    timer = threading.Timer(seconds, release.set)
    timer.start()
    return timer


def test_lane_work_runs_on_the_lane_thread_after_earlier_post_lock_callbacks(orchestrator):
    ran: list[tuple[str, str]] = []

    def record(label: str) -> Callable[[], None]:
        return lambda: ran.append((label, threading.current_thread().name))

    with orchestrator.observers.condition:
        orchestrator.observers.schedule_post_lock(record("earlier callback"))

    orchestrator.run_in_background_lane(record("lane work"))

    assert orchestrator.drain_background_lane(timeout=WAIT_SECONDS) is True
    caller = threading.current_thread().name
    assert ran == [("earlier callback", caller), ("lane work", BACKGROUND_LANE_THREAD_NAME)]


def test_inside_a_drain_the_post_waits_for_callbacks_queued_before_it(orchestrator):
    seen_by_earlier: list[tuple[bool, list[str]]] = []
    ran: list[str] = []

    def earlier() -> None:
        # Nothing has been posted to the lane yet: it is idle with no item pending.
        seen_by_earlier.append((orchestrator.drain_background_lane(timeout=0.0), list(ran)))

    def callback() -> None:
        with orchestrator.observers.condition:
            orchestrator.observers.schedule_post_lock(earlier)
        orchestrator.run_in_background_lane(lambda: ran.append("lane work"))
        assert ran == []

    with orchestrator.observers.condition:
        orchestrator.observers.schedule_post_lock(callback)
    orchestrator.drain_post_lock_callbacks()

    assert orchestrator.drain_background_lane(timeout=WAIT_SECONDS) is True
    assert seen_by_earlier == [(True, [])]
    assert ran == ["lane work"]


def test_posting_never_waits_on_a_busy_lane(orchestrator):
    release = _held_lane(orchestrator)
    ran: list[str] = []

    orchestrator.run_in_background_lane(lambda: ran.append("queued"))

    assert ran == []
    assert orchestrator.drain_background_lane(timeout=0.05) is False
    release.set()
    assert orchestrator.drain_background_lane(timeout=WAIT_SECONDS) is True
    assert ran == ["queued"]


@pytest.mark.allows_contained_callback_errors
def test_a_failing_lane_item_is_contained_under_its_label_and_the_next_one_runs(
    orchestrator, caplog
):
    ran: list[str] = []

    with caplog.at_level(logging.ERROR, logger=CONTAINMENT_LOGGER):
        orchestrator.run_in_background_lane(_raise_lane_failure)
        orchestrator.run_in_background_lane(lambda: ran.append("next"))
        assert orchestrator.drain_background_lane(timeout=WAIT_SECONDS) is True

    assert ran == ["next"]
    [record] = [record for record in caplog.records if record.name == CONTAINMENT_LOGGER]
    assert LANE_LABEL in record.getMessage()
    assert record.exc_info is not None
    assert record.exc_info[0] is _LaneWorkFailed


def test_a_blocking_wait_on_the_lane_raises(orchestrator, sample_turn):
    ctx = make_fixture_query_context(sample_turn, registry=DIAMOND_FIXTURE_EXPORT_REGISTRY)
    scope = make_compute_scope(SHARED_ID, make_export_scope(sample_turn))
    handle = orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope))
    assert handle.state == "complete"
    raised: list[type] = []

    def blocking_waits() -> None:
        for wait in (handle.wait, orchestrator.run_until_idle):
            try:
                wait()
            except NestedBlockingWaitError as error:
                raised.append(type(error))

    orchestrator.run_in_background_lane(blocking_waits)

    assert orchestrator.drain_background_lane(timeout=WAIT_SECONDS) is True
    assert raised == [NestedBlockingWaitError, NestedBlockingWaitError]
    assert handle.wait() is handle


def test_drain_background_lane_on_the_lane_returns_false(orchestrator):
    outcomes: list[bool] = []

    orchestrator.run_in_background_lane(
        lambda: outcomes.append(orchestrator.drain_background_lane(timeout=WAIT_SECONDS))
    )

    assert orchestrator.drain_background_lane(timeout=WAIT_SECONDS) is True
    assert outcomes == [False]


@pytest.mark.allows_contained_callback_errors
def test_a_post_after_close_is_refused_under_the_lane_label(orchestrator, caplog):
    ran: list[str] = []
    orchestrator.run_in_background_lane(lambda: ran.append("before close"))
    orchestrator.close_background_lane(timeout=WAIT_SECONDS)

    with caplog.at_level(logging.ERROR, logger=CONTAINMENT_LOGGER):
        orchestrator.run_in_background_lane(lambda: ran.append("after close"))

    assert ran == ["before close"]
    [record] = [record for record in caplog.records if record.name == CONTAINMENT_LOGGER]
    assert LANE_LABEL in record.getMessage()
    assert record.exc_info is not None
    assert record.exc_info[0] is OffLockRunnerClosedError


def test_test_reset_closes_the_lane_before_it_drops_the_singleton():
    installed = get_compute_orchestrator()
    release = _held_lane(installed)
    seen_by_lane: list[tuple[bool, bool]] = []
    installed.run_in_background_lane(
        lambda: seen_by_lane.append(
            (peek_compute_orchestrator() is installed, get_compute_orchestrator() is installed)
        )
    )
    timer = _release_after(release, 0.1)

    shutdown_compute_orchestrator_for_tests()
    timer.join()

    assert seen_by_lane == [(True, True)]
    assert peek_compute_orchestrator() is None


def _drains_lane_before_unregistering(scheduler: InferenceRowScheduler | FleetTableStreamScheduler):
    attachment = scheduler._orchestrator_attachment
    bound = attachment.ensure_registered()
    release = _held_lane(bound)
    still_registered: list[bool] = []
    bound.run_in_background_lane(
        lambda: still_registered.append(attachment.registered_orchestrator() is bound)
    )
    timer = _release_after(release, 0.1)

    scheduler.shutdown()
    timer.join()

    assert still_registered == [True]
    assert attachment.registered_orchestrator() is None


def test_scores_scheduler_shutdown_drains_the_lane_before_unregistering(make_inference_scheduler):
    _drains_lane_before_unregistering(make_inference_scheduler(defer_orchestrator_submit=True))


def test_fleet_scheduler_shutdown_drains_the_lane_before_unregistering(
    make_fleet_table_stream_scheduler,
):
    _drains_lane_before_unregistering(make_fleet_table_stream_scheduler())


@pytest.mark.allows_contained_callback_errors
def test_the_absent_orchestrator_stand_in_runs_lane_work_at_once_and_contains(caplog):
    stand_in = in_flight_orchestrator(None)
    ran: list[str] = []

    with caplog.at_level(logging.ERROR, logger=CONTAINMENT_LOGGER):
        stand_in.run_in_background_lane(lambda: ran.append(threading.current_thread().name))
        stand_in.run_in_background_lane(_raise_lane_failure)

    assert ran == [threading.current_thread().name]
    [record] = [record for record in caplog.records if record.name == CONTAINMENT_LOGGER]
    assert LANE_LABEL in record.getMessage()
    assert record.exc_info is not None
    assert record.exc_info[0] is _LaneWorkFailed
