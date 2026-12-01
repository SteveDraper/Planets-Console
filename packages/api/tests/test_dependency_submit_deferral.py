"""Dependency submits queued post-lock defer their chain fills to the lane from a cursor.

``_submit_dependencies`` submits one execution's requests in order through
``run_deferring_turn_fetch``. A request whose fill may not fetch in the drain
that runs it defers, and the lane resumes at that request: none before it is
submitted again, a refusal there stops the rest, and a recovery submit that
fails there settles its node. The orchestrator's ``submit`` is scripted here:
a request that needs a fetch asks for the real turn-fetch permission.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

import pytest
from api.compute import ComputeOrchestrator, ComputeRequest, build_compute_registry
from api.compute.errors import ComputeRequesterEndedError
from api.compute.orchestrator_background_lane import BACKGROUND_LANE_THREAD_NAME
from api.compute.scope import ComputeScope
from api.compute.step_execution_key import ExecutionRef

from tests.compute_orchestrator_fixtures import (
    LANE_FILL_WAIT_SECONDS,
    inline_compute_registration,
)
from tests.fixtures.export_framework.diamond_exports import SHARED_ID

REQUESTER = ExecutionRef(
    scope=ComputeScope(analytic_id=SHARED_ID, game_id=1, perspective=1, turn=9, player_id=1),
    execution_generation=7,
)
LANE = BACKGROUND_LANE_THREAD_NAME
DEFERRED_SUBMIT_LOGGER = "api.compute.orchestrator_background_lane"


def _request(turn: int) -> ComputeRequest:
    return ComputeRequest(
        scope=ComputeScope(analytic_id=SHARED_ID, game_id=1, perspective=1, turn=turn, player_id=1),
        requester=REQUESTER,
    )


REQUESTS = tuple(_request(turn) for turn in (1, 2, 3))


class _SubmitFailed(RuntimeError):
    pass


@dataclass
class _ScriptedSubmits:
    """Records each submit that got past its fill as (turn, thread name)."""

    orchestrator: ComputeOrchestrator
    needs_fetch: set[int] = field(default_factory=set)
    refused: set[int] = field(default_factory=set)
    failing: set[int] = field(default_factory=set)
    submitted: list[tuple[int, str]] = field(default_factory=list)

    def submit(self, request: ComputeRequest) -> None:
        turn = request.scope.turn
        if turn in self.needs_fetch:
            self.orchestrator.observers.require_turn_fetch_permit()
        if turn in self.refused:
            raise ComputeRequesterEndedError(REQUESTER)
        if turn in self.failing:
            raise _SubmitFailed(f"submit at {turn} failed")
        self.submitted.append((turn, threading.current_thread().name))


@pytest.fixture
def orchestrator(close_background_lane_at_teardown) -> ComputeOrchestrator:
    return close_background_lane_at_teardown(
        ComputeOrchestrator(
            compute_registry=build_compute_registry((inline_compute_registration(SHARED_ID),))
        )
    )


@pytest.fixture
def submits(orchestrator, monkeypatch) -> _ScriptedSubmits:
    scripted = _ScriptedSubmits(orchestrator)
    monkeypatch.setattr(orchestrator, "submit", scripted.submit)
    return scripted


def _drain_on_this_thread(orchestrator: ComputeOrchestrator, callback: Callable[[], None]) -> None:
    """Run ``callback`` as a post-lock callback, as a pool worker's drain does."""
    with orchestrator.observers.condition:
        orchestrator.observers.schedule_post_lock(callback)
    orchestrator.drain_post_lock_callbacks()


def _drain_on_a_lane_item(orchestrator: ComputeOrchestrator, callback: Callable[[], None]) -> None:
    orchestrator.run_in_background_lane(lambda: _drain_on_this_thread(orchestrator, callback))


def _drain_lane(orchestrator: ComputeOrchestrator) -> None:
    assert orchestrator.drain_background_lane(timeout=LANE_FILL_WAIT_SECONDS)


def _no_deferred_failure(error: Exception) -> None:
    raise AssertionError(f"no deferred failure expected, got {error!r}")


@pytest.mark.parametrize(
    ("drain", "first_thread"),
    [(_drain_on_this_thread, None), (_drain_on_a_lane_item, LANE)],
    ids=["pool_worker_drain", "lane_drain"],
)
def test_the_lane_resumes_at_the_deferred_request(orchestrator, submits, drain, first_thread):
    submits.needs_fetch = {2}

    drain(
        orchestrator,
        lambda: orchestrator._submit_dependencies(
            REQUESTS, on_deferred_failure=_no_deferred_failure
        ),
    )
    _drain_lane(orchestrator)

    caller = first_thread or threading.current_thread().name
    assert submits.submitted == [(1, caller), (2, LANE), (3, LANE)]


def test_a_refusal_on_the_lane_stops_the_rest_and_is_not_a_failure(orchestrator, submits):
    submits.needs_fetch = {2}
    submits.refused = {2}

    _drain_on_this_thread(
        orchestrator,
        lambda: orchestrator._submit_dependencies(
            REQUESTS, on_deferred_failure=_no_deferred_failure
        ),
    )
    _drain_lane(orchestrator)

    assert submits.submitted == [(1, threading.current_thread().name)]


@pytest.mark.parametrize("drain", [_drain_on_this_thread, _drain_on_a_lane_item])
def test_a_recovery_submit_that_fails_on_the_lane_settles_its_node_then_logs(
    orchestrator, submits, monkeypatch, caplog, drain
):
    request = REQUESTS[0]
    submits.needs_fetch = {request.scope.turn}
    submits.failing = {request.scope.turn}
    node, generation, deferral = object(), 3, object()
    settled: list[tuple[object, int, object, type[BaseException], str]] = []
    monkeypatch.setattr(
        orchestrator,
        "_settle_failed_recovery_submit",
        lambda *args: settled.append((*args[:3], type(args[3]), threading.current_thread().name)),
    )

    with caplog.at_level(logging.ERROR, logger=DEFERRED_SUBMIT_LOGGER):
        drain(
            orchestrator,
            lambda: orchestrator._submit_recovery_dependency(node, generation, deferral, request),
        )
        _drain_lane(orchestrator)

    assert settled == [(node, generation, deferral, _SubmitFailed, LANE)]
    [record] = [record for record in caplog.records if record.name == DEFERRED_SUBMIT_LOGGER]
    assert record.exc_info is not None
    assert record.exc_info[0] is _SubmitFailed


def test_a_recovery_submit_deferred_to_the_lane_is_not_settled_on_the_caller(
    orchestrator, submits, monkeypatch
):
    request = REQUESTS[0]
    submits.needs_fetch = {request.scope.turn}
    settled: list[object] = []
    monkeypatch.setattr(
        orchestrator, "_settle_failed_recovery_submit", lambda *args: settled.append(args)
    )

    _drain_on_this_thread(
        orchestrator,
        lambda: orchestrator._submit_recovery_dependency(object(), 3, object(), request),
    )
    _drain_lane(orchestrator)

    assert settled == []
    assert submits.submitted == [(request.scope.turn, LANE)]
