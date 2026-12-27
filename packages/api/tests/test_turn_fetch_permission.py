"""Where a chain fill may fetch Planets.nu turns, and the lane retry of a submit that may not.

A fill that finds holes asks the orchestrator for permission before its first
fetch. A top-level background lane item and a ``permit_turn_fetch`` block may
fetch; a plain thread, a post-lock drain and a step may not, even under an outer
permit, and the submit raises ``ChainFillDeferredError`` having registered
nothing. ``run_deferring_turn_fetch`` runs such a submit again as a lane item.
Each fake ``ensure_turn`` records the thread that fetched.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field

import pytest
from api.analytics.export_context import TurnFetchOutcome
from api.analytics.export_turn_fill import DependencyChainFillError
from api.analytics.export_types import ExportScope
from api.compute import ComputeOrchestrator, ComputeRequest, build_compute_registry
from api.compute.errors import ChainFillDeferredError
from api.compute.orchestrator_background_lane import BACKGROUND_LANE_THREAD_NAME
from api.models.game import TurnInfo

from tests.compute_orchestrator_fixtures import (
    LANE_FILL_WAIT_SECONDS,
    inline_compute_registration,
    make_compute_scope,
    run_in_a_post_lock_drain,
)
from tests.fixtures.export_framework.chain_exports import CHAIN_ID
from tests.fixtures.export_framework.harness import (
    CHAIN_FIXTURE_EXPORT_REGISTRY,
    clone_turn_at,
    first_player_id,
    make_fixture_query_context,
)

ROOT_TURN = 4
HOLES = [2, 3]


@dataclass
class _Chain:
    """The chain fixture at ``ROOT_TURN`` on its own orchestrator, with holes to fetch."""

    orchestrator: ComputeOrchestrator
    request: ComputeRequest
    turns: dict[int, TurnInfo]
    sample_turn: TurnInfo
    fetch_threads: list[str] = field(default_factory=list)
    failing_turns: set[int] = field(default_factory=set)
    root_registrations: list[object] = field(default_factory=list)

    def ensure_turn(self, turn_number: int) -> TurnFetchOutcome:
        self.fetch_threads.append(threading.current_thread().name)
        if turn_number in self.failing_turns:
            return TurnFetchOutcome.FAILED
        self.turns[turn_number] = clone_turn_at(self.sample_turn, turn_number)
        return TurnFetchOutcome.STORED

    def store_every_turn(self) -> None:
        for turn_number in HOLES:
            self.turns[turn_number] = clone_turn_at(self.sample_turn, turn_number)

    def submit(self) -> None:
        self.orchestrator.submit(self.request)

    def is_registered(self) -> bool:
        return self.request.scope in self.orchestrator.nodes

    def drain_lane(self) -> None:
        assert self.orchestrator.drain_background_lane(timeout=LANE_FILL_WAIT_SECONDS)


@pytest.fixture
def chain(sample_turn, close_background_lane_at_teardown, monkeypatch) -> _Chain:
    turns = {1: clone_turn_at(sample_turn, 1), ROOT_TURN: clone_turn_at(sample_turn, ROOT_TURN)}
    ctx = make_fixture_query_context(
        turns[ROOT_TURN], stored_turns=turns, registry=CHAIN_FIXTURE_EXPORT_REGISTRY
    )
    orchestrator = close_background_lane_at_teardown(
        ComputeOrchestrator(
            compute_registry=build_compute_registry((inline_compute_registration(CHAIN_ID),))
        )
    )
    scope = make_compute_scope(
        CHAIN_ID,
        ExportScope(
            game_id=ctx.game_id,
            perspective=ctx.perspective,
            turn=ROOT_TURN,
            player_id=first_player_id(sample_turn),
        ),
    )
    built = _Chain(
        orchestrator=orchestrator,
        request=ComputeRequest(ctx=ctx, scope=scope),
        turns=turns,
        sample_turn=sample_turn,
    )
    ctx.ensure_turn = built.ensure_turn
    real_apply = orchestrator._apply_root_registration

    def counting_apply(request, bundle, registration):
        if request.scope == scope:
            built.root_registrations.append(registration)
        return real_apply(request, bundle, registration)

    monkeypatch.setattr(orchestrator, "_apply_root_registration", counting_apply)
    return built


def _outcome_of(action: Callable[[], None]) -> type[BaseException] | None:
    try:
        action()
    except Exception as error:
        return type(error)
    return None


def _in_a_drain(orchestrator: ComputeOrchestrator, action: Callable[[], None]) -> list[object]:
    """Run ``action`` as a post-lock callback of a drain on this thread; return its outcome."""
    outcomes: list[object] = []
    run_in_a_post_lock_drain(orchestrator, lambda: outcomes.append(_outcome_of(action)))
    return outcomes


def _in_a_step(orchestrator: ComputeOrchestrator, action: Callable[[], None]) -> list[object]:
    with orchestrator.observers.running_step():
        return [_outcome_of(action)]


def _on_the_lane(orchestrator: ComputeOrchestrator, action: Callable[[], None]) -> list[object]:
    outcomes: list[object] = []
    orchestrator.run_in_background_lane(lambda: outcomes.append(_outcome_of(action)))
    assert orchestrator.drain_background_lane(timeout=LANE_FILL_WAIT_SECONDS)
    return outcomes


# --- T10: the permission matrix ---


def test_a_fetching_submit_on_a_plain_thread_defers_and_registers_nothing(chain):
    with pytest.raises(ChainFillDeferredError):
        chain.submit()

    assert chain.fetch_threads == []
    assert not chain.is_registered()
    assert chain.root_registrations == []


@pytest.mark.parametrize("context", [_in_a_drain, _in_a_step], ids=["drain", "step"])
@pytest.mark.parametrize("is_permitted", [False, True], ids=["unpermitted", "under_a_permit"])
def test_a_fetching_submit_in_a_drain_or_a_step_defers(chain, context, is_permitted):
    if is_permitted:
        with chain.orchestrator.permit_turn_fetch():
            outcomes = context(chain.orchestrator, chain.submit)
    else:
        outcomes = context(chain.orchestrator, chain.submit)

    assert outcomes == [ChainFillDeferredError]
    assert chain.fetch_threads == []
    assert not chain.is_registered()


def test_a_fetching_submit_inside_a_drain_on_a_lane_item_defers(chain):
    outcomes = _on_the_lane(
        chain.orchestrator, lambda: _in_a_drain(chain.orchestrator, chain.submit).pop()
    )

    assert outcomes == [None]
    assert chain.fetch_threads == []
    assert not chain.is_registered()


def test_a_fetching_submit_fetches_on_a_top_level_lane_item(chain):
    outcomes = _on_the_lane(chain.orchestrator, chain.submit)

    assert outcomes == [None]
    assert chain.fetch_threads == [BACKGROUND_LANE_THREAD_NAME] * len(HOLES)
    assert chain.is_registered()


def test_a_fetching_submit_fetches_under_a_permit(chain):
    with chain.orchestrator.permit_turn_fetch():
        chain.submit()

    assert chain.fetch_threads == [threading.current_thread().name] * len(HOLES)
    assert chain.is_registered()


def test_the_permit_ends_with_its_block(chain):
    with chain.orchestrator.permit_turn_fetch(), chain.orchestrator.permit_turn_fetch():
        pass

    with pytest.raises(ChainFillDeferredError):
        chain.submit()


@pytest.mark.parametrize(
    "context",
    [
        lambda orchestrator, action: [_outcome_of(action)],
        _in_a_drain,
        _in_a_step,
    ],
    ids=["plain_thread", "drain", "step"],
)
def test_a_submit_that_needs_no_fetch_never_defers(chain, context):
    chain.store_every_turn()

    assert context(chain.orchestrator, chain.submit) == [None]
    assert chain.fetch_threads == []
    assert chain.is_registered()


# --- The lane retry ---


def _fail_on_purpose(error: Exception) -> None:
    raise AssertionError(f"no deferred failure expected, got {error!r}")


def test_a_deferred_submit_returns_without_fetching_and_registers_once_on_the_lane(
    chain, hold_background_lane
):
    release = hold_background_lane(chain.orchestrator)

    chain.orchestrator.run_deferring_turn_fetch(chain.submit, on_deferred_failure=_fail_on_purpose)

    assert chain.fetch_threads == []
    assert not chain.is_registered()
    release.set()
    chain.drain_lane()
    assert chain.fetch_threads == [BACKGROUND_LANE_THREAD_NAME] * len(HOLES)
    assert len(chain.root_registrations) == 1


def test_a_submit_that_needs_no_fetch_runs_on_the_caller(chain):
    chain.store_every_turn()

    chain.orchestrator.run_deferring_turn_fetch(chain.submit, on_deferred_failure=_fail_on_purpose)

    assert chain.is_registered()


def test_a_failure_on_the_lane_goes_to_the_failure_route(chain):
    chain.failing_turns = {HOLES[-1]}
    failures: list[Exception] = []

    chain.orchestrator.run_deferring_turn_fetch(chain.submit, on_deferred_failure=failures.append)
    chain.drain_lane()

    assert [type(failure) for failure in failures] == [DependencyChainFillError]
    assert failures[0].missing_turn == HOLES[-1]
    assert not chain.is_registered()


class _AttemptFailed(RuntimeError):
    pass


def test_an_error_other_than_a_deferral_reaches_the_caller(chain):
    def attempt() -> None:
        raise _AttemptFailed("not a deferral")

    with pytest.raises(_AttemptFailed):
        chain.orchestrator.run_deferring_turn_fetch(attempt, on_deferred_failure=_fail_on_purpose)


@pytest.mark.allows_contained_callback_errors
def test_a_failing_failure_route_is_contained_on_the_lane(chain, caplog):
    chain.failing_turns = {HOLES[0]}
    ran_after: list[str] = []

    def failing_route(error: Exception) -> None:
        raise _AttemptFailed("route failed") from error

    with caplog.at_level(logging.ERROR):
        chain.orchestrator.run_deferring_turn_fetch(chain.submit, on_deferred_failure=failing_route)
        chain.orchestrator.run_in_background_lane(lambda: ran_after.append("next"))
        chain.drain_lane()

    assert ran_after == ["next"]
    assert any(
        record.exc_info is not None and record.exc_info[0] is _AttemptFailed
        for record in caplog.records
    )


# --- T12: accepts already on the lane run in place, in post order ---


def test_lane_items_run_their_fetching_attempts_in_place_in_post_order(chain):
    order: list[str] = []

    def first() -> None:
        chain.orchestrator.run_deferring_turn_fetch(
            lambda: (chain.submit(), order.append("first submitted")),
            on_deferred_failure=_fail_on_purpose,
        )

    chain.orchestrator.run_in_background_lane(first)
    chain.orchestrator.run_in_background_lane(lambda: order.append("second"))
    chain.drain_lane()

    assert order == ["first submitted", "second"]
    assert chain.fetch_threads == [BACKGROUND_LANE_THREAD_NAME] * len(HOLES)


# --- T5: a deferral from inside a lane drain runs in a later lane item ---


def test_a_deferral_inside_a_lane_drain_fetches_in_a_later_top_level_lane_item(chain):
    order: list[str] = []

    def lane_item_with_a_drain() -> None:
        _in_a_drain(
            chain.orchestrator,
            lambda: chain.orchestrator.run_deferring_turn_fetch(
                lambda: (chain.submit(), order.append("retried submit")),
                on_deferred_failure=_fail_on_purpose,
            ),
        )
        order.append("first lane item ends")

    chain.orchestrator.run_in_background_lane(lane_item_with_a_drain)
    chain.drain_lane()

    assert order == ["first lane item ends", "retried submit"]
    assert chain.fetch_threads == [BACKGROUND_LANE_THREAD_NAME] * len(HOLES)
    assert len(chain.root_registrations) == 1


# --- T16: a blocking ensure fetches on its own thread ---


def test_a_blocking_ensure_fetches_on_the_caller(chain):
    (handle,) = chain.orchestrator.ensure_scopes((chain.request,), timeout=LANE_FILL_WAIT_SECONDS)

    assert handle.error is None
    assert chain.fetch_threads == [threading.current_thread().name] * len(HOLES)
