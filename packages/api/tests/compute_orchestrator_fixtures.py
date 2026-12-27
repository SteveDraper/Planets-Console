"""Shared fixtures for compute orchestrator tests: registrations, scopes and persistence policies.

Registrations here are minimal single-step analytics keyed by row scope
(perspective, turn, player). Pair them with the diamond export fixture
(``tests.fixtures.export_framework``) for dependency edges, and with
``tests.compute_pool_test_helpers`` to drive pool steps by hand.
:class:`ArmableRootPlanHook` lands test actions inside one later submission.
``close_background_lane_at_teardown`` closes the background lane of an
orchestrator a test builds directly, and ``hold_background_lane`` keeps a
lane busy until the test releases it or ends. ``persist_once_then_abandon``
runs one persist and then abandons its node.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

import pytest
from api.analytics.catalog import TurnAnalyticCatalogEntry
from api.analytics.export_types import ExportScope
from api.analytics.exports.empty import empty_export_catalog_for
from api.analytics.registration import TurnAnalyticRegistration
from api.compute import (
    AnalyticComputeProfile,
    ComputeHandle,
    ComputeOrchestrator,
    ComputeRequest,
    ComputeScope,
    ComputeStepSpec,
    ScopeKeySpec,
    build_compute_registry,
    normalize_export_scope_to_compute_scope,
)
from api.compute.errors import ComputeScopeAbortedError
from api.compute.root_plan import PlanAcceptance, RootPlan, open_ignored_root_plan
from api.compute.submission_open import SubmissionOpen
from api.compute.wire import BuildStepJobWireFn, RunStepFn
from api.evidence_losses import EMPTY_EVIDENCE_WATCH, EvidenceLosses, EvidenceWatch

from tests.compute_pool_test_helpers import complete_running_pool_step
from tests.fixtures.export_framework.diamond_exports import SHARED_ID
from tests.fixtures.export_framework.harness import (
    DIAMOND_FIXTURE_EXPORT_REGISTRY,
    first_player_id,
    make_fixture_query_context,
)

if TYPE_CHECKING:
    from api.analytics.export_context import AnalyticQueryContext
    from api.compute.dag import PlannedComputeNode
    from api.models.game import TurnInfo

ROW_SCOPE_KEY = ScopeKeySpec(axes=("perspective", "turn", "player_id"))

BACKGROUND_LANE_WAIT_SECONDS = 2.0
# How long a test waits for a lane item that fills a chain from a fake Planets.nu;
# longer than the 5 s lane drain and teardown defaults.
LANE_FILL_WAIT_SECONDS = 20.0


@pytest.fixture
def close_background_lane_at_teardown() -> Iterator[
    Callable[[ComputeOrchestrator], ComputeOrchestrator]
]:
    """Close the background lane of each orchestrator handed in, when the test ends.

    For an orchestrator a test builds directly whose work reaches its lane (a
    gate release with inline work, or ``run_in_background_lane``). Its backlog
    runs, later posts are refused and its thread stops, so no lane thread or
    item outlives the test. Returns the orchestrator it is given.
    """
    orchestrators: list[ComputeOrchestrator] = []

    def close_at_teardown(orchestrator: ComputeOrchestrator) -> ComputeOrchestrator:
        orchestrators.append(orchestrator)
        return orchestrator

    yield close_at_teardown
    for orchestrator in orchestrators:
        orchestrator.close_background_lane(timeout=BACKGROUND_LANE_WAIT_SECONDS)


def run_in_a_post_lock_drain(
    orchestrator: ComputeOrchestrator, callback: Callable[[], None]
) -> None:
    """Run ``callback`` as a post-lock callback of a drain on this thread, as a worker's does."""
    with orchestrator.observers.condition:
        orchestrator.observers.schedule_post_lock(callback)
    orchestrator.drain_post_lock_callbacks()


HoldBackgroundLane = Callable[[ComputeOrchestrator], threading.Event]


@pytest.fixture
def hold_background_lane(close_background_lane_at_teardown) -> Iterator[HoldBackgroundLane]:
    """Occupy an orchestrator's lane until the returned event is set; teardown sets each one.

    The hold has no timeout, so assertions made while it is held cannot race
    a self-release, and a failing test never leaves the lane blocked. Its
    teardown runs before ``close_background_lane_at_teardown`` closes lanes;
    request it after any other fixture that closes or resets the orchestrator,
    so its teardown runs before that one's.
    """
    releases: list[threading.Event] = []

    def hold(orchestrator: ComputeOrchestrator) -> threading.Event:
        release = threading.Event()
        releases.append(release)
        orchestrator.run_in_background_lane(release.wait)
        return release

    yield hold
    for release in releases:
        release.set()


class StubPersistencePolicy:
    """A persistence policy that is never satisfied, persists nothing and keeps generation 0."""

    def is_satisfied(self, _ctx, _scope) -> bool:
        return False

    def satisfied_result_wire(self, _ctx, _scope) -> None:
        return None

    def persist(self, _ctx, _scope, _result_wire) -> None:
        return None

    def invalidation_generation(self, _ctx, _scope) -> int:
        return 0

    def watch_evidence(self, _ctx, _root_scope) -> EvidenceWatch:
        return EMPTY_EVIDENCE_WATCH


class SatisfiedAtPolicy(StubPersistencePolicy):
    """A persistence policy satisfied for the scopes in ``satisfied_scopes`` only.

    ``satisfied_scopes`` is a set the test may change between submissions. A
    satisfied scope's short-circuit wire is ``satisfied_wire``.
    """

    def __init__(self, *satisfied_scopes: ComputeScope, satisfied_wire: object = None) -> None:
        self.satisfied_scopes = set(satisfied_scopes)
        self.satisfied_wire = satisfied_wire

    def is_satisfied(self, _ctx, scope) -> bool:
        return scope in self.satisfied_scopes

    def satisfied_result_wire(self, _ctx, scope) -> object:
        return self.satisfied_wire if scope in self.satisfied_scopes else None


class LossWatchingPolicy(SatisfiedAtPolicy):
    """A ``SatisfiedAtPolicy`` whose roots each rest on their own evidence.

    ``lose_evidence_of`` records a loss for one root scope, as the service that
    deleted its saved evidence would. Satisfaction does not change with it.
    """

    def __init__(self, *satisfied_scopes: ComputeScope) -> None:
        super().__init__(*satisfied_scopes)
        self._losses = EvidenceLosses()

    def watch_evidence(self, _ctx, root_scope) -> EvidenceWatch:
        return self._losses.watch(self._evidence_key(root_scope))

    def lose_evidence_of(self, scope: ComputeScope) -> None:
        self._losses.record(self._evidence_key(scope))

    @staticmethod
    def _evidence_key(scope: ComputeScope) -> tuple[int, ...]:
        return (scope.game_id, scope.perspective, scope.turn, scope.player_id)


def submit_while_dispatch_held(
    orchestrator: ComputeOrchestrator,
    ctx: AnalyticQueryContext,
    scopes: Iterable[ComputeScope],
) -> None:
    """Submit ``scopes`` while a dispatch gate holds every node, then lift the gate.

    No pass runs while the gate is up, so each submitted node is left ready
    (or waiting on its dependencies) for the next dispatch pass.
    """
    release = orchestrator.observers.register_dispatch_gate(lambda _node: False)
    for scope in scopes:
        orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope))
    release()


class RecordingPersistencePolicy:
    """A persistence policy that records persists and whose generation a test can bump.

    Calling ``bump_generation`` while a step runs makes that step epoch-stale when
    it finishes. One instance shares one generation across every scope it
    serves, so give each analytic its own instance when only one should go
    stale.
    """

    def __init__(self) -> None:
        self.generation = 0
        self.persist_calls: list[tuple[ComputeScope, object]] = []

    def is_satisfied(self, _ctx, _scope) -> bool:
        return False

    def satisfied_result_wire(self, _ctx, _scope) -> None:
        return None

    def persist(self, _ctx, scope, result_wire) -> None:
        self.persist_calls.append((scope, result_wire))

    def bump_generation(self) -> None:
        self.generation += 1

    def invalidation_generation(self, _ctx, _scope) -> int:
        return self.generation

    def watch_evidence(self, _ctx, _root_scope) -> EvidenceWatch:
        return EMPTY_EVIDENCE_WATCH


def catalog_entry(analytic_id: str) -> TurnAnalyticCatalogEntry:
    return TurnAnalyticCatalogEntry(
        id=analytic_id,
        name=analytic_id,
        supports_table=True,
        supports_map=False,
        type="selectable",
    )


def inline_compute_registration(
    analytic_id: str,
    *,
    step_kind: str = "materialize",
) -> TurnAnalyticRegistration:
    """A single inline step that returns ``{"result": <analytic id>}``."""
    return TurnAnalyticRegistration(
        catalog_entry=catalog_entry(analytic_id),
        compute=lambda _ctx: {"analyticId": analytic_id},
        export_catalog=empty_export_catalog_for(analytic_id),
        scope_key_spec=ROW_SCOPE_KEY,
        compute_profile=AnalyticComputeProfile(
            steps=(ComputeStepSpec(step_kind=step_kind, backend="inline"),),
        ),
        persistence_policy=StubPersistencePolicy(),
        build_step_job_wires=(
            (
                step_kind,
                lambda scope, **_kwargs: {"scope": scope.analytic_id},
            ),
        ),
        run_steps=(
            (
                step_kind,
                lambda job: {"result": job["scope"]},
            ),
        ),
    )


def pool_step_registration(
    analytic_id: str,
    *,
    build_wire: BuildStepJobWireFn,
    run_step: RunStepFn,
    persistence_policy: object | None = None,
) -> TurnAnalyticRegistration:
    """A single ``materialize`` pool step built by ``build_wire`` and run by ``run_step``."""
    return TurnAnalyticRegistration(
        catalog_entry=catalog_entry(analytic_id),
        compute=lambda _ctx: {"analyticId": analytic_id},
        export_catalog=empty_export_catalog_for(analytic_id),
        scope_key_spec=ROW_SCOPE_KEY,
        compute_profile=AnalyticComputeProfile(
            steps=(ComputeStepSpec(step_kind="materialize", backend="thread"),),
        ),
        persistence_policy=persistence_policy or StubPersistencePolicy(),
        build_step_job_wires=(("materialize", build_wire),),
        run_steps=(("materialize", run_step),),
    )


def pool_compute_registration(
    analytic_id: str,
    *,
    persistence_policy: object | None = None,
) -> TurnAnalyticRegistration:
    """A single pool ``materialize`` step that returns ``{"result": <analytic id>}``."""
    return pool_step_registration(
        analytic_id,
        build_wire=lambda scope, **_kwargs: {"scope": scope.analytic_id},
        run_step=lambda job: {"result": job["scope"]},
        persistence_policy=persistence_policy,
    )


def make_export_scope(sample_turn) -> ExportScope:
    """The export scope of ``sample_turn`` for perspective 1 and its first player."""
    return ExportScope(
        game_id=sample_turn.game.id,
        perspective=1,
        turn=sample_turn.settings.turn,
        player_id=first_player_id(sample_turn),
    )


def make_compute_scope(analytic_id: str, export_scope: ExportScope) -> ComputeScope:
    """``export_scope`` normalized to ``analytic_id``'s row compute scope."""
    return normalize_export_scope_to_compute_scope(
        export_scope,
        analytic_id=analytic_id,
        scope_key_spec=ROW_SCOPE_KEY,
    )


class RecordingPoolSubmitter:
    """A ``pool_submitter`` that records each submission and runs nothing.

    With ``raise_on_submit`` set, every submission raises that error instead
    of being recorded, as a pool that refuses an item would.
    """

    def __init__(self, *, raise_on_submit: BaseException | None = None) -> None:
        self.raise_on_submit = raise_on_submit
        self.submissions: list[tuple[ComputeScope, str]] = []

    def __call__(self, node, step, **_kwargs) -> None:
        if self.raise_on_submit is not None:
            raise self.raise_on_submit
        self.submissions.append((node.scope, step.step_kind))


PersistAbandon = Literal["stale_epoch", "cancel"] | None


def persist_once_then_abandon(
    turn: TurnInfo,
    write: Callable[[], Callable[[], None] | None],
    abandon: PersistAbandon,
) -> ComputeHandle:
    """Run one pool step whose persist calls ``write`` and then abandons the node.

    ``write`` stands in for the analytic write and returns its post-lock
    callback. After it, ``stale_epoch`` moves the scope's invalidation
    generation and ``cancel`` aborts the scope; with None the node completes.
    Returns the handle of the finished step's node.
    """
    ctx = make_fixture_query_context(turn, registry=DIAMOND_FIXTURE_EXPORT_REGISTRY)
    scope = make_compute_scope(SHARED_ID, make_export_scope(turn))

    class WriteThenAbandonPolicy(RecordingPersistencePolicy):
        def persist(self, persist_ctx, persist_scope, result_wire):
            super().persist(persist_ctx, persist_scope, result_wire)
            callback = write()
            if abandon == "stale_epoch":
                self.bump_generation()
            elif abandon == "cancel":
                orchestrator.abort_scope(
                    persist_scope, ComputeScopeAbortedError("cancelled after the write")
                )
            return callback

    orchestrator = ComputeOrchestrator(
        compute_registry=build_compute_registry(
            (pool_compute_registration(SHARED_ID, persistence_policy=WriteThenAbandonPolicy()),)
        ),
        pool_submitter=RecordingPoolSubmitter(),
    )
    handle = orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope))
    complete_running_pool_step(orchestrator, scope, result_wire={"result": SHARED_ID})
    return handle


RootPlanAction = Callable[[], None]


def _no_root_plan_action() -> None:
    return None


@dataclass(frozen=True)
class _ArmedRootPlanActions:
    for_scope: ComputeScope | None
    on_enter: RootPlanAction
    on_accept_plan: RootPlanAction
    on_exit: RootPlanAction


@dataclass(frozen=True)
class _ActingRootPlan:
    """The ignored root plan, running ``on_accept_plan`` when it is offered the plan."""

    inner: RootPlan
    on_accept_plan: RootPlanAction

    @property
    def submission_open(self) -> SubmissionOpen:
        return self.inner.submission_open

    def accept_plan(self, planned: tuple[PlannedComputeNode, ...]) -> PlanAcceptance:
        acceptance = self.inner.accept_plan(planned)
        self.on_accept_plan()
        return acceptance


class ArmableRootPlanHook:
    """An ``open_root_plan`` hook that runs armed actions around the next root plan it opens.

    Install it as a registration's ``open_root_plan``. Unarmed, it behaves as
    :func:`open_ignored_root_plan`. :meth:`arm` sets actions for the next
    submission rooted at that analytic, or with ``for_scope`` at that one
    scope; the hook disarms as it opens that plan, so a submission an action
    makes opens an unarmed plan.

    ``on_enter`` runs as the plan opens, outside the orchestrator lock and
    before the dependency chain is prepared, so it may submit or abort.
    ``on_accept_plan`` runs under the lock when the plan is offered, before
    anything is registered, so it must not call back into the orchestrator;
    raising there refuses the submission. ``on_exit`` runs as
    the plan closes after a clean submission. Any of them may raise.
    """

    def __init__(self) -> None:
        self._armed: _ArmedRootPlanActions | None = None

    def arm(
        self,
        *,
        for_scope: ComputeScope | None = None,
        on_enter: RootPlanAction = _no_root_plan_action,
        on_accept_plan: RootPlanAction = _no_root_plan_action,
        on_exit: RootPlanAction = _no_root_plan_action,
    ) -> None:
        self._armed = _ArmedRootPlanActions(for_scope, on_enter, on_accept_plan, on_exit)

    def __call__(
        self,
        scope: ComputeScope,
        submission_open: SubmissionOpen,
        ctx: AnalyticQueryContext,
    ) -> AbstractContextManager[RootPlan]:
        ignored = open_ignored_root_plan(scope, submission_open, ctx)
        actions = self._armed
        if actions is None or actions.for_scope not in (None, scope):
            return ignored
        self._armed = None
        return _acting_root_plan(ignored, actions)


@contextmanager
def _acting_root_plan(
    ignored: AbstractContextManager[RootPlan],
    actions: _ArmedRootPlanActions,
) -> Iterator[RootPlan]:
    with ignored as inner:
        actions.on_enter()
        yield _ActingRootPlan(inner, actions.on_accept_plan)
        actions.on_exit()
