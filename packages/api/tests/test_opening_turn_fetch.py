"""The best-effort opening-turn fetch a submit makes before its chain fill.

A root whose static catalog closure reads turn 1 of an accelerated game fetches
that turn when it is not stored: inline on a top-level lane item or under
``permit_opening_turn_fetch``, and otherwise as one fetch posted to the lane,
while the submit proceeds without it. The chain fixture here starts accelerated
at turn 3 with turns 3 and 4 stored, so its chain is satisfied and only the
opening fetch can reach Planets.nu (the 665502 shape: stored turns start at 3).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field, replace

import pytest
from api.analytics.export_context import TurnFetchOutcome
from api.analytics.export_turn_fill import (
    fetch_opening_turn_if_required,
    prepare_dependency_chain_turns,
)
from api.analytics.export_types import ExportScope
from api.analytics.exports.registry import merge_export_registry
from api.compute import ComputeOrchestrator, ComputeRequest, build_compute_registry
from api.compute.errors import ChainFillDeferredError
from api.compute.orchestrator_background_lane import BACKGROUND_LANE_THREAD_NAME
from api.compute.scope import compute_scope_to_export_scope
from api.models.game import TurnInfo
from api.services.opening_turn_attempts import OpeningTurnAttempts

from tests.compute_dag_test_helpers import run_after_plans
from tests.compute_orchestrator_fixtures import (
    LANE_FILL_WAIT_SECONDS,
    LossWatchingPolicy,
    inline_compute_registration,
    make_compute_scope,
    run_in_a_post_lock_drain,
)
from tests.fixtures.export_framework.chain_exports import CHAIN_EXPORT_CATALOG, CHAIN_ID
from tests.fixtures.export_framework.harness import first_player_id, make_fixture_query_context

ACCELERATED_TURNS = 3
ROOT_TURN = 4


def _turn_at(turn: TurnInfo, turn_number: int, *, accelerated_turns: int) -> TurnInfo:
    settings = replace(turn.settings, turn=turn_number, acceleratedturns=accelerated_turns)
    return replace(turn, settings=settings, game=replace(turn.game, turn=turn_number))


@dataclass
class _Shell:
    """The chain fixture at ``ROOT_TURN`` on its own orchestrator, with turn 1 not stored."""

    orchestrator: ComputeOrchestrator
    request: ComputeRequest
    turns: dict[int, TurnInfo]
    sample_turn: TurnInfo
    attempts: OpeningTurnAttempts
    accelerated_turns: int
    policy: LossWatchingPolicy
    fetches: list[tuple[int, str]] = field(default_factory=list)
    refused_outcome: TurnFetchOutcome | None = None
    """What the hook reports instead of storing the turn (None stores it)."""
    forced_roots: list[bool] = field(default_factory=list)
    """Whether each chain fill of the root was forced, one entry per plan."""

    @property
    def game_id(self) -> int:
        return self.request.scope.game_id

    @property
    def perspective(self) -> int:
        return self.request.scope.perspective

    def ensure_turn(self, turn_number: int) -> TurnFetchOutcome:
        self.fetches.append((turn_number, threading.current_thread().name))
        if self.refused_outcome is not None:
            return self.refused_outcome
        self.turns[turn_number] = _turn_at(
            self.sample_turn, turn_number, accelerated_turns=self.accelerated_turns
        )
        return TurnFetchOutcome.STORED

    def submit(self) -> None:
        self.orchestrator.submit(self.request)

    def drain_lane(self) -> None:
        assert self.orchestrator.drain_background_lane(timeout=LANE_FILL_WAIT_SECONDS)

    def is_in_flight(self) -> bool:
        """Whether a fetch is marked in flight; leaves the mark as it found it."""
        if self.attempts.begin_fetch(self.game_id, self.perspective):
            self.attempts.end_fetch(self.game_id, self.perspective)
            return False
        return True


def _build_shell(
    sample_turn,
    close_background_lane_at_teardown,
    monkeypatch,
    *,
    accelerated_turns: int = ACCELERATED_TURNS,
    requires_opening_turn: bool = True,
    has_login: bool = True,
) -> _Shell:
    turns = {
        turn_number: _turn_at(sample_turn, turn_number, accelerated_turns=accelerated_turns)
        for turn_number in (ACCELERATED_TURNS, ROOT_TURN)
    }
    registry = merge_export_registry(
        replace(CHAIN_EXPORT_CATALOG, requires_opening_turn=requires_opening_turn)
    )
    ctx = make_fixture_query_context(turns[ROOT_TURN], stored_turns=turns, registry=registry)
    scope = make_compute_scope(
        CHAIN_ID,
        ExportScope(
            game_id=ctx.game_id,
            perspective=ctx.perspective,
            turn=ROOT_TURN,
            player_id=first_player_id(sample_turn),
        ),
    )
    # Satisfied at the root, so only a stored turn 1 forces its walk.
    policy = LossWatchingPolicy(scope)
    registration = replace(inline_compute_registration(CHAIN_ID), persistence_policy=policy)
    orchestrator = close_background_lane_at_teardown(
        ComputeOrchestrator(compute_registry=build_compute_registry((registration,)))
    )
    shell = _Shell(
        orchestrator=orchestrator,
        request=ComputeRequest(ctx=ctx, scope=scope),
        turns=turns,
        sample_turn=sample_turn,
        attempts=OpeningTurnAttempts(),
        accelerated_turns=accelerated_turns,
        policy=policy,
    )
    if has_login:
        ctx.ensure_turn = shell.ensure_turn
    ctx.opening_turn_attempts = shell.attempts

    def recording_fill(*args, **kwargs):
        shell.forced_roots.append(kwargs["force_root"])
        return prepare_dependency_chain_turns(*args, **kwargs)

    monkeypatch.setattr(
        "api.compute.orchestrator_submission.prepare_dependency_chain_turns", recording_fill
    )
    return shell


@pytest.fixture
def shell(sample_turn, close_background_lane_at_teardown, monkeypatch) -> _Shell:
    return _build_shell(sample_turn, close_background_lane_at_teardown, monkeypatch)


# --- where the fetch runs ---


def test_an_on_walk_permit_fetches_inline_and_forces_the_root(shell):
    with shell.orchestrator.permit_turn_fetch(), shell.orchestrator.permit_opening_turn_fetch():
        shell.submit()

    assert shell.fetches == [(1, threading.current_thread().name)]
    assert 1 in shell.turns
    assert shell.forced_roots == [True]


def test_a_root_the_fetch_forced_stays_forced_when_its_plan_is_made_again(shell, monkeypatch):
    """The second attempt finds turn 1 stored, and the root's policy still reads satisfied."""
    run_after_plans(monkeypatch, lambda: shell.policy.lose_evidence_of(shell.request.scope))

    with shell.orchestrator.permit_turn_fetch(), shell.orchestrator.permit_opening_turn_fetch():
        shell.submit()

    assert shell.fetches == [(1, threading.current_thread().name)]
    assert shell.forced_roots == [True, True]
    assert shell.orchestrator.metrics.stale_plans == 1


def test_a_top_level_lane_item_fetches_inline(shell):
    shell.orchestrator.run_in_background_lane(shell.submit)
    shell.drain_lane()

    assert shell.fetches == [(1, BACKGROUND_LANE_THREAD_NAME)]
    assert shell.forced_roots == [True]


def test_a_plain_thread_posts_one_lane_fetch_and_submits_without_turn_one(
    shell, hold_background_lane
):
    release = hold_background_lane(shell.orchestrator)

    shell.submit()

    assert shell.fetches == []
    assert shell.forced_roots == [False]
    assert shell.is_in_flight()
    release.set()
    shell.drain_lane()
    assert shell.fetches == [(1, BACKGROUND_LANE_THREAD_NAME)]
    assert not shell.is_in_flight()


def test_a_blocking_ensure_posts_the_fetch_instead_of_fetching_inline(shell):
    (handle,) = shell.orchestrator.ensure_scopes((shell.request,), timeout=LANE_FILL_WAIT_SECONDS)
    shell.drain_lane()

    assert handle.error is None
    assert shell.fetches == [(1, BACKGROUND_LANE_THREAD_NAME)]


@pytest.mark.parametrize("context", ["drain", "step"])
def test_a_drain_or_a_step_never_fetches_inline_even_under_the_permit(shell, context):
    def submit_in_context() -> None:
        if context == "drain":
            run_in_a_post_lock_drain(shell.orchestrator, shell.submit)
        else:
            with shell.orchestrator.observers.running_step():
                shell.submit()

    with shell.orchestrator.permit_opening_turn_fetch():
        submit_in_context()
    shell.drain_lane()

    assert shell.fetches == [(1, BACKGROUND_LANE_THREAD_NAME)]


def _fetch_inline(shell: _Shell, lane: _RecordingLane) -> bool:
    return fetch_opening_turn_if_required(
        shell.request.ctx, CHAIN_ID, compute_scope_to_export_scope(shell.request.scope), lane
    )


def test_an_inline_fetch_in_flight_makes_a_second_thread_skip(shell):
    entered = threading.Event()
    release = threading.Event()
    real_ensure_turn = shell.ensure_turn

    def blocking_ensure_turn(turn_number: int) -> TurnFetchOutcome:
        entered.set()
        assert release.wait(timeout=LANE_FILL_WAIT_SECONDS)
        return real_ensure_turn(turn_number)

    shell.request.ctx.ensure_turn = blocking_ensure_turn
    lane = _RecordingLane()
    first_is_stored: list[bool] = []
    first = threading.Thread(target=lambda: first_is_stored.append(_fetch_inline(shell, lane)))
    first.start()
    assert entered.wait(timeout=LANE_FILL_WAIT_SECONDS)

    assert shell.is_in_flight()
    assert not _fetch_inline(shell, lane)

    release.set()
    first.join(timeout=LANE_FILL_WAIT_SECONDS)
    assert first_is_stored == [True]
    assert [turn for turn, _thread in shell.fetches] == [1]
    assert lane.posts == []
    assert not shell.is_in_flight()


def test_posts_while_one_is_in_flight_fetch_once(shell, hold_background_lane):
    release = hold_background_lane(shell.orchestrator)

    shell.submit()
    shell.orchestrator.submit(replace(shell.request, force_fresh=True))
    release.set()
    shell.drain_lane()

    assert shell.fetches == [(1, BACKGROUND_LANE_THREAD_NAME)]


# --- when it does not fire ---


def test_no_login_posts_nothing(sample_turn, close_background_lane_at_teardown, monkeypatch):
    shell = _build_shell(
        sample_turn, close_background_lane_at_teardown, monkeypatch, has_login=False
    )

    shell.submit()
    shell.drain_lane()

    assert not shell.is_in_flight()
    assert shell.forced_roots == [False]


@dataclass
class _RecordingLane:
    """An ``OpeningTurnFetchLane`` that permits inline fetches and records posts."""

    posts: list[object] = field(default_factory=list)

    def may_fetch_opening_turn(self) -> bool:
        return True

    def post_opening_turn_fetch(self, fetch, *, on_not_run) -> None:
        self.posts.append(fetch)


@pytest.mark.parametrize(
    "variant",
    [{"accelerated_turns": 0}, {"requires_opening_turn": False}],
    ids=["not_accelerated", "closure_reads_no_opening_turn"],
)
def test_it_does_not_fire_outside_its_conditions(
    sample_turn, close_background_lane_at_teardown, monkeypatch, variant
):
    shell = _build_shell(sample_turn, close_background_lane_at_teardown, monkeypatch, **variant)
    lane = _RecordingLane()

    is_stored = fetch_opening_turn_if_required(
        shell.request.ctx,
        CHAIN_ID,
        compute_scope_to_export_scope(shell.request.scope),
        lane,
    )

    assert not is_stored
    assert shell.fetches == []
    assert lane.posts == []


def test_a_stored_turn_one_is_not_fetched(shell):
    shell.ensure_turn(1)
    shell.fetches.clear()

    with shell.orchestrator.permit_turn_fetch(), shell.orchestrator.permit_opening_turn_fetch():
        shell.submit()

    assert shell.fetches == []
    assert shell.forced_roots == [False]


# --- what is remembered ---


@pytest.mark.parametrize(
    "refused_outcome",
    [TurnFetchOutcome.FAILED, TurnFetchOutcome.STORED],
    ids=["failed", "stored_but_unreadable"],
)
def test_a_failed_fetch_is_remembered_until_the_game_info_is_written(shell, refused_outcome):
    """A fetch that fails, or stores a turn 1 the read-back cannot see, is a remembered failure."""
    shell.refused_outcome = refused_outcome
    with shell.orchestrator.permit_opening_turn_fetch():
        shell.submit()
        shell.orchestrator.submit(replace(shell.request, force_fresh=True))

    assert shell.fetches == [(1, threading.current_thread().name)]
    assert shell.attempts.opening_turn_failed(shell.game_id, shell.perspective)

    shell.attempts.drop_game(shell.game_id)
    with shell.orchestrator.permit_opening_turn_fetch():
        shell.orchestrator.submit(replace(shell.request, force_fresh=True))

    assert len(shell.fetches) == 2


def test_a_failed_lane_fetch_is_remembered_and_clears_its_mark(shell):
    shell.refused_outcome = TurnFetchOutcome.FAILED

    shell.submit()
    shell.drain_lane()

    assert shell.attempts.opening_turn_failed(shell.game_id, shell.perspective)
    assert not shell.is_in_flight()


def test_a_login_that_cannot_fetch_defers_and_the_next_submit_fetches(shell):
    shell.refused_outcome = TurnFetchOutcome.MISSING_LOGIN
    with shell.orchestrator.permit_opening_turn_fetch():
        shell.submit()

    assert shell.fetches == [(1, threading.current_thread().name)]
    assert not shell.attempts.opening_turn_failed(shell.game_id, shell.perspective)
    assert not shell.is_in_flight()

    shell.refused_outcome = None
    with shell.orchestrator.permit_opening_turn_fetch():
        shell.orchestrator.submit(replace(shell.request, force_fresh=True))

    assert len(shell.fetches) == 2
    assert 1 in shell.turns


def test_a_lane_fetch_whose_login_cannot_fetch_is_not_remembered(shell):
    shell.refused_outcome = TurnFetchOutcome.MISSING_LOGIN

    shell.submit()
    shell.drain_lane()

    assert shell.fetches == [(1, BACKGROUND_LANE_THREAD_NAME)]
    assert not shell.attempts.opening_turn_failed(shell.game_id, shell.perspective)
    assert not shell.is_in_flight()


def test_a_deferred_chain_fill_is_not_remembered_as_a_failed_fetch(
    sample_turn, close_background_lane_at_teardown, monkeypatch, hold_background_lane
):
    shell = _build_shell(sample_turn, close_background_lane_at_teardown, monkeypatch)
    shell.turns.pop(ACCELERATED_TURNS)
    release = hold_background_lane(shell.orchestrator)

    with pytest.raises(ChainFillDeferredError):
        shell.submit()

    assert not shell.attempts.opening_turn_failed(shell.game_id, shell.perspective)
    assert shell.is_in_flight()
    release.set()
    shell.drain_lane()
    assert (1, BACKGROUND_LANE_THREAD_NAME) in shell.fetches


@pytest.mark.allows_contained_callback_errors
def test_a_refused_post_clears_its_mark(shell):
    shell.orchestrator.close_background_lane(timeout=LANE_FILL_WAIT_SECONDS)

    shell.submit()

    assert shell.fetches == []
    assert not shell.is_in_flight()
    assert not shell.attempts.opening_turn_failed(shell.game_id, shell.perspective)
