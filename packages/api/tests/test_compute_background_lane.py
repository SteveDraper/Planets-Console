"""The orchestrator's background lane: one serial thread for work handed off the caller's thread.

``run_in_background_lane`` queues its post behind the post-lock callbacks
already queued, runs each item contained on the lane thread, and never waits
on the lane. The lane is a no-wait context, like a drain or a step. Test
reset joins the pool's workers, then closes the lane, then drops the singleton,
and scheduler teardowns drain it before they unregister their callbacks.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import replace
from functools import partial

import pytest
from api.analytics.fleet.fleet_table_stream_scheduler import FleetTableStreamScheduler
from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
from api.compute import ComputeOrchestrator, ComputeRequest, build_compute_registry, runtime
from api.compute.errors import NestedBlockingWaitError
from api.compute.orchestrator_background_lane import (
    BACKGROUND_LANE_LABEL,
    BACKGROUND_LANE_THREAD_NAME,
)
from api.compute.pools import reset_compute_worker_pool_for_tests
from api.compute.runtime import (
    get_compute_orchestrator,
    peek_compute_orchestrator,
    shutdown_compute_orchestrator_for_tests,
)
from api.compute.wire import StepResult
from api.off_lock_runner import OffLockRunnerClosedError
from api.services.in_flight_orchestrator import in_flight_orchestrator

from tests.compute_orchestrator_fixtures import (
    BACKGROUND_LANE_WAIT_SECONDS,
    HoldBackgroundLane,
    StubPersistencePolicy,
    inline_compute_registration,
    make_compute_scope,
    make_export_scope,
    pool_step_registration,
)
from tests.contained_callback_guard import CONTAINMENT_LOGGER
from tests.fixtures.export_framework.diamond_exports import SHARED_ID
from tests.fixtures.export_framework.harness import (
    DIAMOND_FIXTURE_EXPORT_REGISTRY,
    make_fixture_query_context,
)
from tests.scores_exports_helpers import stream_scope_for_turn

WAIT_SECONDS = BACKGROUND_LANE_WAIT_SECONDS
LANE_LABEL = BACKGROUND_LANE_LABEL


class _LaneWorkFailed(RuntimeError):
    pass


def _raise_lane_failure() -> None:
    raise _LaneWorkFailed("lane work failed")


@pytest.fixture
def orchestrator(close_background_lane_at_teardown):
    return close_background_lane_at_teardown(
        ComputeOrchestrator(
            compute_registry=build_compute_registry((inline_compute_registration(SHARED_ID),))
        )
    )


def _releasing_on_entry[T](
    lane_wait: Callable[[float], T], release: threading.Event
) -> Callable[[float], T]:
    """Wrap a lane drain or close so it sets ``release`` as it starts, before it waits.

    A lane item held on ``release`` then runs only once teardown reaches that
    wait, so a teardown that unregisters or drops state first is caught.
    """

    def release_then_wait(timeout: float) -> T:
        release.set()
        return lane_wait(timeout)

    return release_then_wait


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


def test_posting_never_waits_on_a_busy_lane(orchestrator, hold_background_lane):
    release = hold_background_lane(orchestrator)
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


def test_test_reset_closes_the_lane_before_it_drops_the_singleton(
    hold_background_lane, monkeypatch
):
    installed = get_compute_orchestrator()
    release = hold_background_lane(installed)
    monkeypatch.setattr(
        installed,
        "close_background_lane",
        _releasing_on_entry(installed.close_background_lane, release),
    )
    seen_by_lane: list[tuple[bool, bool]] = []
    installed.run_in_background_lane(
        lambda: seen_by_lane.append(
            (peek_compute_orchestrator() is installed, get_compute_orchestrator() is installed)
        )
    )

    shutdown_compute_orchestrator_for_tests()

    assert seen_by_lane == [(True, True)]
    assert peek_compute_orchestrator() is None


def test_test_reset_joins_the_pool_workers_before_it_closes_the_lane(sample_turn, monkeypatch):
    """A persist's wake, posted by the worker after its node completed, still runs."""
    reset_started = threading.Event()
    ran: list[str] = []

    def post_wake_once_reset_starts() -> None:
        assert reset_started.wait(WAIT_SECONDS)
        get_compute_orchestrator().run_in_background_lane(lambda: ran.append("wake"))

    class WakingPolicy(StubPersistencePolicy):
        def persist(self, _ctx, _scope, _result_wire) -> Callable[[], None]:
            return post_wake_once_reset_starts

    registration = pool_step_registration(
        SHARED_ID,
        backend="thread",
        build_wire=lambda _scope, **_kwargs: {},
        run_step=lambda _job: StepResult(outcome="persist"),
        persistence_policy=WakingPolicy(),
    )
    monkeypatch.setattr(runtime, "COMPUTE_REGISTRY", build_compute_registry((registration,)))
    pool = reset_compute_worker_pool_for_tests(worker_count=1)
    installed = get_compute_orchestrator(worker_pool=pool)
    shutdown_pool = pool.shutdown

    def shutdown_releasing_the_wake(**kwargs: bool) -> None:
        reset_started.set()
        shutdown_pool(**kwargs)

    monkeypatch.setattr(pool, "shutdown", shutdown_releasing_the_wake)
    ctx = make_fixture_query_context(sample_turn, registry=DIAMOND_FIXTURE_EXPORT_REGISTRY)
    scope = make_compute_scope(SHARED_ID, make_export_scope(sample_turn))
    installed.submit(ComputeRequest(ctx=ctx, scope=scope)).wait(timeout=WAIT_SECONDS)

    shutdown_compute_orchestrator_for_tests()

    assert ran == ["wake"]


def _drains_lane_before_unregistering(
    scheduler: InferenceRowScheduler | FleetTableStreamScheduler,
    hold_background_lane: HoldBackgroundLane,
    monkeypatch: pytest.MonkeyPatch,
):
    """Lane work already posted at shutdown runs while the scheduler's callbacks are registered."""
    attachment = scheduler._orchestrator_attachment
    bound = attachment.ensure_registered()
    release = hold_background_lane(bound)
    monkeypatch.setattr(
        bound, "drain_background_lane", _releasing_on_entry(bound.drain_background_lane, release)
    )
    still_registered: list[bool] = []
    bound.run_in_background_lane(
        lambda: still_registered.append(attachment.registered_orchestrator() is bound)
    )

    scheduler.shutdown()

    assert still_registered == [True]
    assert attachment.registered_orchestrator() is None


def test_scores_scheduler_shutdown_drains_the_lane_before_unregistering(
    make_inference_scheduler, hold_background_lane, monkeypatch
):
    _drains_lane_before_unregistering(
        make_inference_scheduler(defer_orchestrator_submit=True), hold_background_lane, monkeypatch
    )


def test_fleet_scheduler_shutdown_drains_the_lane_before_unregistering(
    make_fleet_table_stream_scheduler, hold_background_lane, monkeypatch
):
    _drains_lane_before_unregistering(
        make_fleet_table_stream_scheduler(), hold_background_lane, monkeypatch
    )


def test_a_stream_end_pending_at_scores_shutdown_runs_its_released_inline_step_while_registered(
    make_inference_scheduler, hold_background_lane, sample_turn, monkeypatch
):
    """The runner closes first, so the end's pause release reaches the lane before the drain."""
    registered_when_run: list[bool] = []
    scheduler = make_inference_scheduler()
    attachment = scheduler._orchestrator_attachment

    def run_step(job: dict[str, str]) -> dict[str, str]:
        registered_when_run.append(attachment.registered_orchestrator() is not None)
        return {"result": job["scope"]}

    registration = replace(
        inline_compute_registration(SHARED_ID), run_steps=(("materialize", run_step),)
    )
    monkeypatch.setattr(runtime, "COMPUTE_REGISTRY", build_compute_registry((registration,)))
    stream_scope = stream_scope_for_turn(sample_turn)
    stream_token = scheduler.begin_scope(stream_scope)
    scheduler.pause_globally(stream_scope)
    bound = attachment.registered_orchestrator()
    assert bound is not None
    lane_release = hold_background_lane(bound)
    monkeypatch.setattr(
        bound,
        "drain_background_lane",
        _releasing_on_entry(bound.drain_background_lane, lane_release),
    )
    ctx = make_fixture_query_context(sample_turn, registry=DIAMOND_FIXTURE_EXPORT_REGISTRY)
    scope = make_compute_scope(SHARED_ID, make_export_scope(sample_turn))
    hold = bound.observers.register_dispatch_gate(lambda _node: False)
    bound.submit(ComputeRequest(ctx=ctx, scope=scope))
    hold()
    # Posted, not run: the runner thread starts only when shutdown closes it.
    scheduler.off_lock_runner.post(partial(scheduler.end_table_stream, stream_scope, stream_token))

    scheduler.shutdown()

    assert registered_when_run == [True]
    assert bound.nodes[scope].state == "complete"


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
