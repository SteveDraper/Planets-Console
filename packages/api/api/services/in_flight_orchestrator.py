"""The orchestrator surface services use for in-flight work, after-root-plans and lane work.

Services read, settle and drain in-flight work through it, query one scope's
node view, hand it work that must wait until no root plan is open on their
thread, hand it work that must run on the orchestrator's background lane, and
submit a scope no row shows.

``ComputeOrchestrator`` satisfies :class:`InFlightOrchestrator` structurally.
When this process has not created an orchestrator, :func:`in_flight_orchestrator`
returns a stand-in that has no in-flight work and no nodes, so a caller never
starts the worker pool just to find nothing there.

:class:`ResolvingScopeNodeViews` gives analytic services, which can be built
before the orchestrator exists and outlive that moment on a node's bundle,
node views that resolve the orchestrator on every query.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol, TypeAlias

from api.callback_containment import run_contained
from api.compute.in_flight_settle import InFlightSettlePolicy, InFlightWork
from api.compute.orchestrator import ComputeOrchestrator, OpenTurnRoot
from api.compute.orchestrator_background_lane import BACKGROUND_LANE_LABEL
from api.compute.orchestrator_state import ComputeRequest
from api.compute.runtime import peek_compute_orchestrator
from api.compute.scope import ComputeScope
from api.compute.scope_node_view import ScopeNodeView, ScopeNodeViews


class InFlightOrchestrator(ScopeNodeViews, Protocol):
    """The orchestrator queries, settle, drain, submit and deferred runs that services use.

    The absent-process stand-in subclasses it, so its signatures are checked
    against this one.
    """

    def claim_open_turn_roots(
        self,
        *,
        game_id: int,
        perspective: int,
        player_id: int,
        open_turn: int,
        analytic_ids: frozenset[str],
    ) -> tuple[OpenTurnRoot, ...]: ...

    def settle_in_flight_work(
        self,
        work: InFlightWork,
        policy: InFlightSettlePolicy,
        *,
        then: Callable[[], None] | None = None,
    ) -> frozenset[ComputeScope]: ...

    def drain_post_lock_callbacks(self) -> None: ...

    def run_after_root_plans(self, callback: Callable[[], None]) -> None: ...

    def run_in_background_lane(self, work: Callable[[], None]) -> None: ...

    def submit_deferring_turn_fetch(self, request: ComputeRequest) -> None: ...


class _AbsentProcessOrchestrator(InFlightOrchestrator):
    """Stand-in when this process has not created an orchestrator.

    There is then no in-flight work. Creating the real orchestrator would
    start a worker pool, so root queries are empty, no scope has a node view,
    a settle stops nothing
    but still runs its ``then``, and a drain does nothing. No root plan can
    be open without an orchestrator, so after-root-plans work runs at once,
    contained. Lane work runs at once too, contained: with no orchestrator
    no stream bound one, so there is no live row whose re-admission a
    request thread must not run. A submit does nothing: with no orchestrator
    nothing runs compute, and the scope is planned when something opens it.
    """

    def claim_open_turn_roots(
        self,
        *,
        game_id: int,
        perspective: int,
        player_id: int,
        open_turn: int,
        analytic_ids: frozenset[str],
    ) -> tuple[OpenTurnRoot, ...]:
        return ()

    def peek_scope_view(self, scope: ComputeScope) -> ScopeNodeView | None:
        return None

    def settle_in_flight_work(
        self,
        work: InFlightWork,
        policy: InFlightSettlePolicy,
        *,
        then: Callable[[], None] | None = None,
    ) -> frozenset[ComputeScope]:
        if then is not None:
            then()
        return frozenset()

    def drain_post_lock_callbacks(self) -> None:
        return

    def run_after_root_plans(self, callback: Callable[[], None]) -> None:
        run_contained(callback, "After-root-plans callback")

    def run_in_background_lane(self, work: Callable[[], None]) -> None:
        run_contained(work, BACKGROUND_LANE_LABEL)

    def submit_deferring_turn_fetch(self, request: ComputeRequest) -> None:
        return


_ABSENT_PROCESS_ORCHESTRATOR = _AbsentProcessOrchestrator()

OrchestratorResolver: TypeAlias = Callable[[], ComputeOrchestrator | None]


def in_flight_orchestrator(
    orchestrator: ComputeOrchestrator | None,
) -> InFlightOrchestrator:
    """Process orchestrator, or a stand-in when none exists yet."""
    if orchestrator is None:
        return _ABSENT_PROCESS_ORCHESTRATOR
    return orchestrator


class ResolvingScopeNodeViews(ScopeNodeViews):
    """Node views from whatever orchestrator ``resolve`` returns at query time.

    Resolving on every query, not once, lets a holder built before this
    process creates its orchestrator see that orchestrator's nodes later.
    With no orchestrator, every scope has no node view.
    """

    def __init__(self, resolve: OrchestratorResolver) -> None:
        self._resolve = resolve

    def peek_scope_view(self, scope: ComputeScope) -> ScopeNodeView | None:
        return in_flight_orchestrator(self._resolve()).peek_scope_view(scope)


def process_in_flight_orchestrator() -> InFlightOrchestrator:
    """This process's orchestrator if it has created one, else the stand-in."""
    return in_flight_orchestrator(peek_compute_orchestrator())
