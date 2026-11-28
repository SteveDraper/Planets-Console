"""Compute orchestrator DAG scheduler with singleflight and inline execution."""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from api.analytics.export_context import AnalyticQueryContext
from api.compute.errors import ComputeScopeAbortedError
from api.compute.in_flight_settle import InFlightWork, PlayerWork
from api.compute.orchestration_bundle import OrchestrationBundle
from api.compute.orchestrator_background_lane import (
    BACKGROUND_LANE_THREAD_NAME,
    OrchestratorBackgroundLaneMixin,
)
from api.compute.orchestrator_ensure import OrchestratorEnsureMixin
from api.compute.orchestrator_lifecycle import OrchestratorLifecycleMixin
from api.compute.orchestrator_observers import (
    OrchestratorObservers,
    StepItemIgnoredKind,
    StepItemIgnoredReason,
)
from api.compute.orchestrator_settle import OrchestratorSettleMixin
from api.compute.orchestrator_state import (
    TERMINAL_NODE_STATES,
    ComputeHandle,
    ComputeNodeRun,
    ComputeRequest,
    NodeExecutionBinding,
    NodeState,
    PublishedExecution,
)
from api.compute.orchestrator_step_execution import OrchestratorStepExecutionMixin
from api.compute.orchestrator_submission import OrchestratorSubmissionMixin
from api.compute.pools import ComputeWorkerPool, PoolSubmitter
from api.compute.priority_band import ComputePriorityBand
from api.compute.profile import StepSurface
from api.compute.registry import AnalyticComputeRegistration
from api.compute.running_step import StepExit
from api.compute.scope import ComputeScope
from api.compute.submission_open import SubmissionOpen
from api.compute.turn_cache import TurnInfoCache, get_process_turn_info_cache
from api.models.game import TurnInfo
from api.off_lock_runner import OffLockRunner

# Re-exports for external callers; in-package compute code imports state types
# from ``orchestrator_state`` (the owning module).
__all__ = [
    "ComputeHandle",
    "ComputeNodeRun",
    "ComputeOrchestrator",
    "ComputeRequest",
    "NodeState",
    "OpenTurnRoot",
    "OrchestratorDiagnosticsSnapshot",
    "OrchestratorMetrics",
    "OrchestratorNodeSnapshot",
    "ScopeNodeView",
]


@dataclass
class OrchestratorMetrics:
    """Test and diagnostics counters for orchestrator dispatch."""

    inline_executions: int = 0
    pool_submissions: int = 0
    epoch_discards: int = 0
    persist_calls: int = 0
    satisfaction_short_circuits: int = 0


@dataclass(frozen=True)
class OrchestratorNodeSnapshot(NodeExecutionBinding):
    """Immutable copy of one node's diagnostics-visible fields."""

    scope: ComputeScope
    state: NodeState
    profile_step_index: int
    step_index: int
    priority_band: ComputePriorityBand
    execution_generation: int


@dataclass(frozen=True)
class ScopeNodeView:
    """Lock-held adapter view of one node (state, deps, wire) without live map access."""

    state: str
    step_index: int
    dependency_scopes: frozenset[ComputeScope]
    result_wire: object | None

    @property
    def is_terminal(self) -> bool:
        """Whether this snapshot is a final outcome (``complete`` or ``failed``).

        ``parked`` is a soft pause, not terminal.
        """
        return self.state in TERMINAL_NODE_STATES


@dataclass(frozen=True)
class OpenTurnRoot:
    """One in-flight submission root returned by a node query."""

    analytic_id: str
    open_turn: int
    backfill_earlier_turns: bool
    consumed: bool


@dataclass(frozen=True)
class OrchestratorDiagnosticsSnapshot:
    """Immutable node and ready-queue view captured under the orchestrator lock."""

    nodes: tuple[OrchestratorNodeSnapshot, ...]
    ready_scopes: tuple[ComputeScope, ...]


class ComputeOrchestrator(
    OrchestratorEnsureMixin,
    OrchestratorStepExecutionMixin,
    OrchestratorLifecycleMixin,
    OrchestratorSubmissionMixin,
    OrchestratorSettleMixin,
    OrchestratorBackgroundLaneMixin,
):
    """Process-wide DAG scheduler with singleflight per normalized compute scope.

    One instance schedules every analytic's compute work. Concurrent
    submissions for the same scope singleflight onto one ``ComputeNodeRun``:
    the first submission plans and registers the node (becoming its leader),
    later callers attach as waiters and resume from that node's terminal
    result. Each node retains the ``OrchestrationBundle`` (query context,
    export services) of whichever submission first registered it, for the
    life of the node -- later attaches with a different bundle do not change
    what wire build, persist, and satisfaction checks see.

    Bands are derived, not stored. A request raises the standing band of its
    own scope only. Every dispatch pass starts by deriving each non-terminal
    node's band: the highest standing band over the node and its non-terminal
    transitive dependents, or ``stream_attached`` when a live shell stream
    watches any of them (``priority_band.derive_priority_bands``). The pass
    picks ready nodes by that band, FIFO within a band, and publishes the
    derivation as an immutable ``{scope: PublishedExecution}`` map: each
    non-terminal node's band and execution generation. The worker pool reads
    that map through :meth:`published_execution`, without the orchestrator
    lock, each time it picks queued work. A step keeps the band it was picked
    at. An item whose execution is not published has ended, so the pool picks
    it whatever its dequeue predicate says, and :meth:`begin_pool_step` drops it.

    There is no process-wide scope lease: singleflight here plus durable
    satisfaction short-circuit (``PersistencePolicy.is_satisfied``) is enough
    to avoid duplicate work for one orchestrator instance, and only one
    instance exists per process.

    Designated in-process ensure callers use :meth:`ensure_scope` (submit +
    :meth:`ComputeHandle.wait`) or :meth:`ensure_scopes` for batch table/map
    fan-out; pool workers and leaf ``run_step`` never wait.

    Observer registration (dispatch gates, lifecycle listeners, etc.) lives on
    :attr:`observers` -- call ``orchestrator.observers.register_*`` directly.
    """

    def __init__(
        self,
        *,
        compute_registry: Mapping[str, AnalyticComputeRegistration],
        pool_submitter: PoolSubmitter | None = None,
        worker_pool: ComputeWorkerPool | None = None,
    ) -> None:
        self._compute_registry = compute_registry
        self._pool_registration_id: int | None = None
        if worker_pool is not None:
            self._pool_registration_id = worker_pool.register(self)
            pool_submitter = worker_pool.submitter_for(self._pool_registration_id)
        self._pool_submitter = pool_submitter
        self._worker_pool = worker_pool
        self._nodes: dict[ComputeScope, ComputeNodeRun] = {}
        self._published_executions: Mapping[ComputeScope, PublishedExecution] = MappingProxyType({})
        self._ready_queue: deque[ComputeScope] = deque()
        self._metrics = OrchestratorMetrics()
        self._next_execution_generation = 1
        self._lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self._observers = OrchestratorObservers(self._condition)
        # Its thread starts with the first post (``run_in_background_lane``).
        self._background_lane = OffLockRunner(
            thread_name=BACKGROUND_LANE_THREAD_NAME, label="Background lane work"
        )

    def dispatch_ready_work(self) -> None:
        """Dispatch every ready node the current gates allow, in one pass.

        Called inside a drain on the same thread, it returns before the
        post-lock callbacks its pass queued have run; the active drain runs them.

        Inline execution runs only after the orchestrator lock is released, and
        pool job wires are built on the pool worker that picks each step.
        Holding that lock across ``pool.submit`` deadlocks with pool workers
        (pool lock then diagnostics controller lock). Holding it across
        scores/fleet job-wire builders deadlocks with the inference scheduler
        (scheduler lock then orchestrator lock).

        A gate release calls :meth:`release_ready_work` instead, so the inline
        steps it lets through run on the background lane.
        """
        self._run_dispatch_pass(self._hand_off)

    def release_ready_work(self) -> None:
        """Dispatch what a gate release lets through, running its inline steps on the lane.

        The gate-release form of the background-lane rule
        (:meth:`run_in_background_lane`). The pass commits on this thread, as
        :meth:`dispatch_ready_work`'s does, so gates, commit hooks (a
        single-step slot) and the node states a caller reads right after
        are settled when this returns. Pool records are submitted here too.
        The committed inline records go to the lane as one item, posted after
        the commit's post-lock callbacks have run; there they run in commit
        order and then drain. So an inline step, and any Planets.nu fetch it
        makes, never runs on the releasing thread, and this can return with
        that step still ``running``.
        """
        self._run_dispatch_pass(self._hand_off_inline_to_background_lane)

    @property
    def worker_pool(self) -> ComputeWorkerPool | None:
        return self._worker_pool

    @property
    def pool_registration_id(self) -> int | None:
        return self._pool_registration_id

    @property
    def metrics(self) -> OrchestratorMetrics:
        return self._metrics

    @property
    def turn_cache(self) -> TurnInfoCache:
        """Live process TurnInfo LRU used by parent splice and prefetch."""
        return get_process_turn_info_cache()

    @property
    def observers(self) -> OrchestratorObservers:
        """Listener registration, notify fan-out, and post-lock callback drain."""
        return self._observers

    @property
    def nodes(self) -> Mapping[ComputeScope, ComputeNodeRun]:
        """Live node map for tests and diagnostics. Adapters must use peek APIs."""
        return self._nodes

    def published_execution(self, scope: ComputeScope) -> PublishedExecution | None:
        """Return the band and execution the last dispatch pass published for ``scope``.

        Takes no lock: the map is immutable and replaced whole, so the worker
        pool reads it while holding only its own lock. None when ``scope`` had
        no non-terminal node at that pass. A pass always follows a terminal
        transition, so an ended execution leaves the map promptly.
        """
        return self._published_executions.get(scope)

    def peek_node_state(self, scope: ComputeScope) -> str | None:
        """Return ``node.state`` under the orchestrator lock, or None if absent."""
        with self._condition:
            node = self._nodes.get(scope)
            return None if node is None else node.state

    def has_nonterminal_scope_work(self, scope: ComputeScope) -> bool:
        """True when a node exists and is not ``complete`` / ``failed``."""
        with self._condition:
            node = self._nodes.get(scope)
            return node is not None and node.state not in {"complete", "failed"}

    def peek_scope_view(self, scope: ComputeScope) -> ScopeNodeView | None:
        """Immutable lock-held snapshot of one node's adapter-visible fields."""
        with self._condition:
            node = self._nodes.get(scope)
            if node is None:
                return None
            return ScopeNodeView(
                state=node.state,
                step_index=node.step_index,
                dependency_scopes=frozenset(node.dependency_scopes),
                result_wire=node.result_wire,
            )

    def peek_ready_step_indexes(
        self,
        scopes: tuple[ComputeScope, ...],
    ) -> dict[ComputeScope, int]:
        """Map scopes currently ``ready`` to ``step_index`` (lock-held)."""
        with self._condition:
            out: dict[ComputeScope, int] = {}
            for scope in scopes:
                node = self._nodes.get(scope)
                if node is not None and node.state == "ready":
                    out[scope] = node.step_index
            return out

    def ready_scopes(self) -> tuple[ComputeScope, ...]:
        """Return scopes currently in the ready queue."""
        with self._condition:
            return self._ready_scopes_snapshot()

    def diagnostics_snapshot(self) -> OrchestratorDiagnosticsSnapshot:
        """Return immutable node and ready-queue data in one critical section.

        Each node's band is the last dispatch pass's derivation. The snapshot
        writes no node state.
        """
        with self._condition:
            nodes = tuple(
                OrchestratorNodeSnapshot(
                    scope=node.scope,
                    state=node.state,
                    profile_step_index=node.profile_step_index,
                    step_index=node.step_index,
                    priority_band=node.priority_band,
                    execution_generation=node.execution_generation,
                )
                for node in self._nodes.values()
            )
            return OrchestratorDiagnosticsSnapshot(
                nodes=nodes,
                ready_scopes=self._ready_scopes_snapshot(),
            )

    def begin_pool_step(
        self,
        scope: ComputeScope,
        execution_generation: int,
        *,
        step_kind: str,
        step_index: int,
    ) -> bool:
        """Return whether a picked pool item may run its step.

        A worker asks at the pick and again after building the wire, whatever
        the step's backend, since the execution can end during the build. The
        decision is :meth:`_begin_step`'s; a dropped item's callbacks are
        drained here. :meth:`complete_pool_step` checks the binding once
        more, since the execution can end while the step runs.
        """
        if self._begin_step(
            "pool", scope, execution_generation, step_kind=step_kind, step_index=step_index
        ):
            return True
        self._observers.drain_post_lock_callbacks()
        return False

    def _begin_step(
        self,
        surface: StepSurface,
        scope: ComputeScope,
        execution_generation: int,
        *,
        step_kind: str,
        step_index: int,
    ) -> bool:
        """Return whether a committed step may start now: the one start decision.

        Takes the orchestrator lock. A step is bound to the execution that
        dispatched it. When that execution of ``scope`` is no longer running
        (aborted, or replaced by a newer execution), or the start-or-requeue
        gate ends it here, the step is dropped: this records
        ``pool_item_dropped`` or ``inline_item_dropped`` for ``surface``, with a
        reason that tells the two apart, and returns False. A pool item asks at
        its pick and after its wire build (:meth:`begin_pool_step`); an inline
        record asks before and after its wire build, so a record that waited
        on the background lane while its execution ended never builds.
        """
        with self._condition:
            running = self._running_execution(scope, execution_generation)
            if running is None:
                node = self._nodes.get(scope)
                reason = _unbound_step_item_reason(node, execution_generation)
            elif self._refuse_step_exit(running, StepExit.START):
                node = running
                reason = StepItemIgnoredReason.START_REFUSED
            else:
                return True
            self._notify_step_item_ignored(
                _STEP_ITEM_DROPPED_KIND[surface],
                scope,
                node,
                execution_generation,
                reason,
                step_kind=step_kind,
                step_index=step_index,
                had_error=False,
            )
        return False

    def run_until_idle(self) -> None:
        """Drain ready inline work until no ready or running nodes remain.

        Raises :class:`NestedBlockingWaitError` when called inside a drain or a
        step of this orchestrator.
        """
        self._observers.reject_blocking_wait("run_until_idle")
        while True:
            with self._condition:
                if not self._has_pending_work():
                    break
            if self._run_dispatch_pass(self._hand_off, refresh_all=True):
                break
        self._observers.drain_post_lock_callbacks()

    def complete_pool_step(
        self,
        scope: ComputeScope,
        execution_generation: int,
        *,
        result_wire: object | None = None,
        error: BaseException | None = None,
        step_kind: str | None = None,
        step_index: int | None = None,
    ) -> None:
        """Apply a finished pool step to the execution that dispatched it.

        When execution ``execution_generation`` of ``scope`` is no longer
        running, the finish is ignored and recorded as ``pool_finish_ignored``.
        Optional ``step_kind`` / ``step_index`` come from the pool work item and
        name it in that record.
        """
        with self._condition:
            node = self._running_execution_or_record_ignored(
                "pool_finish_ignored",
                scope,
                execution_generation,
                step_kind=step_kind,
                step_index=step_index,
                had_error=error is not None,
            )
            if node is not None:
                self._finish_step(
                    node,
                    self._current_step_spec(
                        node,
                        self._compute_registry[node.scope.analytic_id],
                    ).step_kind,
                    step_index=node.step_index,
                    surface="pool",
                    result_wire=result_wire,
                    failure=error,
                )
        self._observers.drain_post_lock_callbacks()

    def _running_execution(
        self,
        scope: ComputeScope,
        execution_generation: int,
    ) -> ComputeNodeRun | None:
        """The node running execution ``execution_generation`` of ``scope``, or None.

        Caller holds the orchestrator lock. This is the one execution-binding
        check: pool picks, pool and inline finishes, and failed hand-offs all
        bind to their execution here. Execution generations are unique per
        orchestrator, so a match is the dispatching node itself.
        """
        node = self._nodes.get(scope)
        if node is not None and node.is_running_execution(execution_generation):
            return node
        return None

    def _running_execution_or_record_ignored(
        self,
        kind: StepItemIgnoredKind,
        scope: ComputeScope,
        execution_generation: int,
        *,
        step_kind: str | None,
        step_index: int | None,
        had_error: bool,
    ) -> ComputeNodeRun | None:
        """The node running execution ``execution_generation`` of ``scope``, if it still is.

        Otherwise the finished step is left unapplied: this records ``kind``
        with the reason and returns None. Caller holds the orchestrator lock.
        A pool finish and an inline finish both bind to their execution here.
        """
        running = self._running_execution(scope, execution_generation)
        if running is not None:
            return running
        node = self._nodes.get(scope)
        self._notify_step_item_ignored(
            kind,
            scope,
            node,
            execution_generation,
            _unbound_step_item_reason(node, execution_generation),
            step_kind=step_kind,
            step_index=step_index,
            had_error=had_error,
        )
        return None

    def _notify_step_item_ignored(
        self,
        kind: StepItemIgnoredKind,
        scope: ComputeScope,
        node: ComputeNodeRun | None,
        execution_generation: int,
        reason: StepItemIgnoredReason,
        *,
        step_kind: str | None,
        step_index: int | None,
        had_error: bool,
    ) -> None:
        """Record a step item left unapplied, for ``reason``.

        Caller holds the orchestrator lock. ``execution_generation`` /
        ``step_kind`` / ``step_index`` name the item, which may differ from
        the node's current execution and step. ``runningStep`` is the node's
        running-step disposition, which names what a settle asked of a
        ``START_REFUSED`` execution.
        """
        detail: dict[str, object] = {"reason": reason}
        if node is not None:
            detail |= {
                "priorState": node.state,
                "priorStepIndex": node.step_index,
                "priorProfileStepIndex": node.profile_step_index,
                "runningStep": node.running_step.name.lower(),
            }
        self._observers.notify_lifecycle(
            kind,
            scope,
            execution_generation=execution_generation,
            node=node,
            step_kind=step_kind,
            step_index=step_index,
            detail={**detail, "hadError": had_error},
        )

    def _nodes_in(
        self,
        work: InFlightWork,
        *,
        turn: int | None = None,
    ) -> Iterator[tuple[ComputeScope, ComputeNodeRun]]:
        """Yield the nodes ``work`` selects. Caller holds the orchestrator lock.

        ``turn`` restricts the scan to that scope turn. When ``turn`` is
        omitted, scopes whose turn is not an int are skipped. Do not add or
        remove nodes while iterating.
        """
        for scope, node in self._nodes.items():
            if not work.selects(scope):
                continue
            if turn is None:
                if not isinstance(scope.turn, int):
                    continue
            elif scope.turn != turn:
                continue
            yield scope, node

    def non_terminal_submission_opens_for_player(
        self,
        *,
        game_id: int,
        perspective: int,
        player_id: int,
        analytic_ids: frozenset[str],
    ) -> tuple[SubmissionOpen, ...]:
        """Submission opens of one player's in-memory nodes that have not reached a final state."""
        with self._condition:
            return tuple(
                node.submission_open
                for _, node in self._nodes_in(
                    PlayerWork(
                        game_id=game_id,
                        perspective=perspective,
                        player_id=player_id,
                        analytic_ids=analytic_ids,
                    )
                )
                if not node.is_terminal
            )

    def open_turn_roots(
        self,
        *,
        game_id: int,
        perspective: int,
        player_id: int,
        analytic_ids: frozenset[str],
        turn: int | None = None,
    ) -> tuple[OpenTurnRoot, ...]:
        """In-flight submission roots for one player.

        A root is a non-terminal node whose scope turn equals its ``open_turn``.
        That turn is copied on at plan time. A later submission that roots at
        an in-flight hop adopts the node, so the hop becomes a root. Other hops
        keep the open they were planned with and are not roots. ``consumed``
        records whether the one-shot for that root has already been applied.
        Callers decide which analytic's root wins when several match.
        """
        player_work = PlayerWork(
            game_id=game_id,
            perspective=perspective,
            player_id=player_id,
            analytic_ids=analytic_ids,
        )
        with self._condition:
            return self._collect_open_turn_roots(player_work, turn=turn)

    def claim_open_turn_roots(
        self,
        *,
        game_id: int,
        perspective: int,
        player_id: int,
        open_turn: int,
        analytic_ids: frozenset[str],
    ) -> tuple[OpenTurnRoot, ...]:
        """Read this player's in-flight roots and consume one open when it is live.

        The snapshot is every in-flight root for the player, including roots
        that are already consumed. It is the state from before this claim
        consumes. When an unconsumed root exists at ``open_turn``, that
        one-shot is applied before the lock is released. The caller can still
        count a shell it is about to close. A later claim sees ``consumed``
        on that root.
        """
        player_work = PlayerWork(
            game_id=game_id,
            perspective=perspective,
            player_id=player_id,
            analytic_ids=analytic_ids,
        )
        with self._condition:
            roots = self._collect_open_turn_roots(player_work)
            has_unconsumed_root = any(
                not root.consumed and root.open_turn == open_turn for root in roots
            )
            if has_unconsumed_root:
                self._mark_open_turn_consumed(player_work, open_turn=open_turn)
            return roots

    def _collect_open_turn_roots(
        self,
        player_work: PlayerWork,
        *,
        turn: int | None = None,
    ) -> tuple[OpenTurnRoot, ...]:
        """In-flight roots. Caller holds the orchestrator lock."""
        roots: list[OpenTurnRoot] = []
        for scope, node in self._nodes_in(player_work, turn=turn):
            open_turn = node.submission_open.open_turn
            if node.is_terminal or open_turn is None:
                continue
            if scope.turn != open_turn:
                continue
            roots.append(
                OpenTurnRoot(
                    analytic_id=scope.analytic_id,
                    open_turn=open_turn,
                    backfill_earlier_turns=node.submission_open.backfill_earlier_turns,
                    consumed=node.open_turn_consumed,
                )
            )
        return tuple(roots)

    def _mark_open_turn_consumed(self, player_work: PlayerWork, *, open_turn: int) -> None:
        """Mark the one-shot at ``open_turn``. Caller holds the orchestrator lock."""
        for _scope, node in self._nodes_in(player_work, turn=open_turn):
            if node.submission_open.open_turn == open_turn:
                node.open_turn_consumed = True

    def _ctx_for_bundle(self, bundle: OrchestrationBundle) -> AnalyticQueryContext:
        """Return a ctx view of ``bundle`` with the process-wide turn cache spliced in."""
        game_id = bundle.game_id
        perspective = bundle.perspective
        underlying = bundle.query_context.load_turn

        def cached_load(turn_number: int) -> TurnInfo | None:
            return self.turn_cache.get(
                game_id,
                perspective,
                turn_number,
                load_turn=underlying,
            )

        return bundle.query_context_with_load_turn(cached_load)

    def _ctx_for_node(self, node: ComputeNodeRun) -> AnalyticQueryContext:
        if node.bundle is None:
            raise RuntimeError(f"compute node {node.scope!r} has no orchestration bundle")
        return self._ctx_for_bundle(node.bundle)

    def execution_generation_for_scope(self, scope: ComputeScope) -> int | None:
        """Return the current execution identity for ``scope``."""
        with self._condition:
            node = self._nodes.get(scope)
            return None if node is None else node.execution_generation

    def _refresh_all_readiness(self) -> None:
        for node in self._nodes.values():
            self._refresh_node_readiness(node)

    def _refresh_node_readiness(self, node: ComputeNodeRun) -> None:
        """Re-check a waiting or ready node's dependencies; skip every other node.

        Dependency sweeps use this. A running or parked node is skipped, so a
        dependency that fails meanwhile is seen when the node re-enters
        dispatch through :meth:`_resolve_readiness`.
        """
        if node.blocks_readiness_refresh:
            return
        self._resolve_readiness(node)

    def _resolve_readiness(self, node: ComputeNodeRun) -> None:
        """Settle non-terminal ``node`` from its dependencies. Caller holds the lock.

        A dependency failure that cascades fails the node. Otherwise the node
        is ``ready`` and queued when every dependency is complete, else
        ``waiting_deps``. Every path that returns a node to dispatch calls
        this, including from ``running`` or ``parked``, so a dependency that
        failed while the node took no refresh is not missed.
        """
        if node.is_terminal:
            raise RuntimeError(f"cannot resolve readiness of terminal node {node.scope!r}")
        if self._fail_on_failed_dependency(node):
            return
        if self._deps_complete(node):
            if node.state != "ready":
                node.state = "ready"
                self._enqueue_ready(node.scope)
                self._observers.notify_ready(node)
        else:
            node.state = "waiting_deps"
            self._dequeue_ready(node.scope)

    def _fail_on_failed_dependency(self, node: ComputeNodeRun) -> bool:
        """Fail ``node`` with a dependency's error when that failure cascades.

        Returns whether the node was failed. Caller holds the lock.
        """
        failed_dependency_error = self._failed_dependency_error(node)
        if failed_dependency_error is None:
            return False
        self._fail_node(node, failed_dependency_error)
        return True

    def _failed_dependency_error(self, node: ComputeNodeRun) -> BaseException | None:
        """The error of a failed dependency of ``node`` that cascades to it, if any.

        Dependencies are read through :meth:`_readiness_dependency`, so a
        dependency execution ``node`` superseded does not cascade. An
        abort-failed dependency (``ComputeScopeAbortedError``) does not either.
        """
        for dependency_scope in node.dependency_scopes:
            dependency = self._readiness_dependency(node, dependency_scope)
            if dependency is None or dependency.state != "failed":
                continue
            # Intentional cancel aborts must not poison dependents on the singleton DAG
            # (fleet waiting on scores). Treat as incomplete until force_fresh recreates.
            if isinstance(dependency.error, ComputeScopeAbortedError):
                continue
            return dependency.error
        return None

    def _deps_complete(self, node: ComputeNodeRun) -> bool:
        """Whether each dependency ``_readiness_dependency`` reads for ``node`` is complete."""
        for dependency_scope in node.dependency_scopes:
            dependency = self._readiness_dependency(node, dependency_scope)
            if dependency is None or dependency.state != "complete":
                return False
        return True

    def _readiness_dependency(
        self,
        node: ComputeNodeRun,
        dependency_scope: ComputeScope,
    ) -> ComputeNodeRun | None:
        """The node at ``dependency_scope`` that ``node``'s readiness counts, if any.

        None when the scope has no node, or when its node is the ``superseded``
        execution of ``node.last_persist_deferral``: a terminal dependency execution
        the node's persist-deferred recovery asked to be recreated counts as
        not there, so it neither cascades its failure nor completes the node.

        The marker goes inert once the recreation registers: execution
        generations are unique, so a replaced execution matches no later
        node. Nothing clears it on success or on requeue; a later
        persist-deferred overwrites it.
        """
        dependency = self._nodes.get(dependency_scope)
        deferral = node.last_persist_deferral
        if dependency is None or (
            deferral is not None and dependency.execution_ref == deferral.superseded
        ):
            return None
        return dependency

    def _enqueue_ready(self, scope: ComputeScope) -> None:
        if scope not in self._ready_queue:
            self._ready_queue.append(scope)
            self._notify_ready_queue_changed()

    def _dequeue_ready(self, scope: ComputeScope) -> None:
        try:
            self._ready_queue.remove(scope)
        except ValueError:
            return
        self._notify_ready_queue_changed()

    def _current_invalidation_generation(self, node: ComputeNodeRun) -> int:
        registration = self._compute_registry[node.scope.analytic_id]
        ctx = self._ctx_for_node(node)
        return registration.persistence_policy.invalidation_generation(ctx, node.scope)

    def _is_epoch_stale(self, node: ComputeNodeRun) -> bool:
        if node.generation_at_submit is None:
            return False
        return self._current_invalidation_generation(node) != node.generation_at_submit

    def _ready_depth(self) -> int:
        return sum(1 for scope in self._ready_queue if self._nodes[scope].state == "ready")

    def _ready_scopes_snapshot(self) -> tuple[ComputeScope, ...]:
        """Return ready-queue scopes still in ``ready`` state (caller holds lock)."""
        return tuple(scope for scope in self._ready_queue if self._nodes[scope].state == "ready")

    def _notify_ready_queue_changed(self) -> None:
        """Push the current ready-scopes snapshot to depth listeners (caller holds lock)."""
        self._observers.notify_ready_queue_changed(self._ready_scopes_snapshot())

    def _handle_dependency_terminal(self, completed_scope: ComputeScope) -> None:
        with self._condition:
            self._on_dependency_terminal(completed_scope)

    def _on_dependency_terminal(self, completed_scope: ComputeScope) -> None:
        for node in self._nodes.values():
            if completed_scope not in node.dependency_scopes:
                continue
            self._refresh_node_readiness(node)
        # Defer dispatch: this runs under the orchestrator lock via
        # ``_handle_dependency_terminal``, and pool submit must not nest here.
        self._observers.schedule_post_lock(self.dispatch_ready_work)

    def _has_pending_work(self) -> bool:
        # ``parked`` is idle until an explicit ``force_fresh`` wake -- not dispatchable.
        return any(
            node.state in {"waiting_deps", "ready", "running"} for node in self._nodes.values()
        )


# What a dropped step records, by the surface it would have run on.
_STEP_ITEM_DROPPED_KIND: Mapping[StepSurface, StepItemIgnoredKind] = MappingProxyType(
    {"pool": "pool_item_dropped", "inline": "inline_item_dropped"}
)


def _unbound_step_item_reason(
    node: ComputeNodeRun | None, execution_generation: int
) -> StepItemIgnoredReason:
    """Why a step item's execution ``execution_generation`` is no longer running on ``node``.

    The caller has found that it is not running.
    """
    if node is None:
        return StepItemIgnoredReason.MISSING_NODE
    if node.execution_generation == execution_generation:
        return StepItemIgnoredReason.NODE_NOT_RUNNING
    return StepItemIgnoredReason.STALE_EXECUTION
