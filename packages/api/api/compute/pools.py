"""Global compute worker pool: a worker picks a step by band order, then runs it.

A queued step carries no band. When a worker picks, each candidate ranks by
the band its orchestrator currently publishes for its scope, read without the
orchestrator lock. The band a step was picked at is fixed from then on.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Protocol

from api.compute.priority_band import PRIORITY_BAND_RANK, ComputePriorityBand
from api.compute.profile import ComputeBackend, ComputeStepSpec
from api.compute.scope import ComputeScope
from api.compute.step_execution_key import StepExecutionKey
from api.compute.wire import BuildStepJobWireFn, BuildStepJobWireKwargs, RunStepFn

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from api.compute.orchestrator import ComputeOrchestrator
    from api.compute.orchestrator_state import ComputeNodeRun, PublishedExecution

# Wider than historical 4: scores ``tier_solve`` is single-threaded CP-SAT, so
# parallelism is across per-player DAG nodes on this pool (not inside one Solve).
_DEFAULT_WORKER_COUNT = 8
_DEQUEUE_WAIT_SECONDS = 0.25


@dataclass(frozen=True, eq=False)
class PoolStepWork:
    """A pool step as dispatched: its builder inputs and the functions that use them.

    The orchestrator snapshots ``job_wire_kwargs`` under its lock at dispatch.
    A pool worker builds the job wire from that snapshot, checks again that the
    execution which dispatched the step is still running and that the
    start-or-requeue gate permits the step, and only then runs the step. The
    inline path re-checks after its own wire build the same way.

    Compared and hashed by identity: its builder inputs are a mutable mapping,
    and one dispatch's work is never equal to another's.
    """

    build_job_wire: BuildStepJobWireFn
    job_wire_kwargs: BuildStepJobWireKwargs
    run_step: RunStepFn

    def job_wire_for(self, scope: ComputeScope) -> object:
        """Build the job wire for ``scope`` from the dispatch snapshot."""
        return self.build_job_wire(scope, **self.job_wire_kwargs)


class PoolSubmitter(Protocol):
    """Callback the orchestrator uses to enqueue ready steps on a worker pool.

    Returning means the pool accepted the item; raising means it refused it
    and enqueued nothing. A submitter never raises once it has enqueued.
    """

    def __call__(
        self,
        node: ComputeNodeRun,
        step: ComputeStepSpec,
        *,
        work: PoolStepWork,
    ) -> None: ...


def configured_worker_count() -> int:
    raw = os.environ.get("COMPUTE_ORCHESTRATOR_WORKERS")
    if raw is not None:
        return max(1, int(raw))
    return _DEFAULT_WORKER_COUNT


@dataclass(frozen=True)
class PoolWorkItem:
    """One schedulable pool unit. Its band is read from its orchestrator at each pick.

    The item is bound to the execution of ``scope`` that dispatched it
    (``execution_generation``). Its orchestrator neither runs nor completes it
    for any other execution. ``backend`` is the step's declared backend;
    ``work`` says how the step runs.
    """

    orchestrator_id: int
    scope: ComputeScope
    execution_generation: int
    step_kind: str
    backend: ComputeBackend
    step_index: int
    work: PoolStepWork

    @property
    def step_key(self) -> StepExecutionKey:
        """The step execution this item runs, as diagnostics records and matches it."""
        return StepExecutionKey(
            orchestrator_id=self.orchestrator_id,
            scope=self.scope,
            execution_generation=self.execution_generation,
            step_kind=self.step_kind,
            step_index=self.step_index,
        )


@dataclass(frozen=True)
class BandedWorkItem:
    """A pool work item with the band its orchestrator published for it at one read.

    For a queued item the band is the one it would be picked at now. For a
    picked item it is the band it was picked at, which never changes after
    the pick.
    """

    item: PoolWorkItem
    priority_band: ComputePriorityBand


@dataclass
class PoolMetrics:
    """Counters for pool dequeues and step executions.

    ``thread_executions`` counts each item that passed the pick's gate, so it
    includes one dropped by the second check, after its wire build.
    """

    dequeues: int = 0
    thread_executions: int = 0


@dataclass(frozen=True)
class _QueuedItemState:
    """One queued item as a pick sees it: its band now, and whether its execution ended."""

    banded: BandedWorkItem
    has_ended: bool


@dataclass(frozen=True)
class QueuedWorkItem:
    """One queued item with whether the dequeue predicate holds it, from one locked read."""

    banded: BandedWorkItem
    is_held: bool


@dataclass(frozen=True)
class PoolWorkerHealth:
    """How a pool's worker threads are doing, from one locked read.

    ``last_dequeue_monotonic`` is a ``time.monotonic()`` reading, or None when
    no item has been dequeued.
    """

    alive_workers: int
    worker_exception_count: int
    last_dequeue_monotonic: float | None


def work_pick_key(priority_band: ComputePriorityBand, step_index: int) -> tuple[int, int]:
    """Return the pick order key: higher band first, then initial steps before continuations."""
    return (PRIORITY_BAND_RANK[priority_band], 0 if step_index == 0 else 1)


def pick_next_work_item(candidates: Iterable[BandedWorkItem]) -> BandedWorkItem | None:
    """Return the candidate a worker picks next, or None when there is none.

    Ties keep candidate order, so queue (FIFO) order round-robins continuations
    across scopes within a band.
    """
    return min(
        candidates,
        key=lambda candidate: work_pick_key(candidate.priority_band, candidate.item.step_index),
        default=None,
    )


def _begin_pool_step(orchestrator: ComputeOrchestrator, item: PoolWorkItem) -> bool:
    """Ask ``orchestrator`` whether ``item``'s execution may run its step now.

    False means the orchestrator dropped the item and recorded why.
    """
    return orchestrator.begin_pool_step(
        item.scope,
        item.execution_generation,
        step_kind=item.step_kind,
        step_index=item.step_index,
    )


class ComputeWorkerPool:
    """Process-wide worker pool: each worker picks a step by priority and runs it."""

    def __init__(
        self,
        *,
        worker_count: int | None = None,
    ) -> None:
        self._worker_count = worker_count if worker_count is not None else configured_worker_count()
        self._orchestrators: dict[int, ComputeOrchestrator] = {}
        self._next_orchestrator_id = 0
        self._work_queue: deque[PoolWorkItem] = deque()
        self._lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self._shutdown = False
        self._workers: list[threading.Thread] = []
        self._metrics = PoolMetrics()
        self._dequeue_predicate: Callable[[PoolWorkItem], bool] | None = None
        self._on_item_dequeued: Callable[[BandedWorkItem, int], None] | None = None
        self._on_item_enqueued: Callable[[BandedWorkItem, int], None] | None = None
        self._on_item_finished: Callable[[PoolWorkItem], None] | None = None
        self._worker_exception_count = 0
        self._last_dequeue_monotonic: float | None = None
        for _ in range(self._worker_count):
            thread = threading.Thread(target=self._worker_loop, daemon=True)
            thread.start()
            self._workers.append(thread)

    @property
    def metrics(self) -> PoolMetrics:
        return self._metrics

    @property
    def worker_count(self) -> int:
        return self._worker_count

    def set_dequeue_predicate(
        self,
        predicate: Callable[[PoolWorkItem], bool] | None,
    ) -> None:
        """Set a side-effect-free predicate that must return True for dequeue eligibility.

        The predicate holds live work only. An item whose execution has ended
        is picked whatever the predicate says, so the orchestrator can drop it
        (see :meth:`_pop_runnable_item_locked`).
        """
        with self._condition:
            self._dequeue_predicate = predicate

    def set_on_item_dequeued(
        self,
        callback: Callable[[BandedWorkItem, int], None] | None,
    ) -> None:
        """Set a hook invoked once under the pool lock for the item actually dequeued.

        The first argument carries the band the item was picked at. The second
        is the work-queue depth after the item was popped.
        """
        with self._condition:
            self._on_item_dequeued = callback

    def set_on_item_enqueued(
        self,
        callback: Callable[[BandedWorkItem, int], None] | None,
    ) -> None:
        """Set a hook invoked after an item is enqueued (outside the pool lock).

        The first argument carries the band published for the item at enqueue.
        The second is the work-queue depth after the append. Invoked
        outside the pool condition so the callback may take the diagnostics
        controller lock without nesting under the pool lock (workers hold pool
        then controller in predicate / on_dequeued).
        """
        with self._condition:
            self._on_item_enqueued = callback

    def set_on_item_finished(
        self,
        callback: Callable[[PoolWorkItem], None] | None,
    ) -> None:
        """Set a hook invoked after a dequeued item finishes (success, error, or abandon).

        Called outside the pool lock so the callback may take other locks (e.g.
        diagnostics controller) without nesting under the pool condition.
        """
        with self._condition:
            self._on_item_finished = callback

    def snapshot_work_queue_holds(self) -> tuple[QueuedWorkItem, ...]:
        """Return queued items in queue order, each with whether the pick would hold it now.

        One locked pass, applying the pick's own rule, so a diagnostics view of
        what freeze holds never disagrees with the queue it is shown beside.
        """
        with self._condition:
            states = [self._queued_item_state_locked(item) for item in self._work_queue]
            return tuple(
                QueuedWorkItem(banded=state.banded, is_held=self._is_held_locked(state))
                for state in states
            )

    def snapshot_work_queue(self) -> tuple[BandedWorkItem, ...]:
        """Return queued items in queue order with the band each would be picked at now."""
        with self._condition:
            return tuple(self._with_published_band_locked(item) for item in self._work_queue)

    def worker_health(self) -> PoolWorkerHealth:
        """Return the worker threads' health, read under the pool lock."""
        with self._condition:
            return PoolWorkerHealth(
                alive_workers=sum(1 for thread in self._workers if thread.is_alive()),
                worker_exception_count=self._worker_exception_count,
                last_dequeue_monotonic=self._last_dequeue_monotonic,
            )

    def wake_workers(self) -> bool:
        """Wake pool workers waiting on an empty or fully-held queue."""
        with self._condition:
            had_waiters = bool(self._work_queue)
            self._condition.notify_all()
            return had_waiters

    def enqueue_for_tests(self, item: PoolWorkItem) -> None:
        """Enqueue one work item without going through orchestrator dispatch (tests only)."""
        with self._condition:
            self._work_queue.append(item)
            self._condition.notify()

    def take_next_item_for_tests(self) -> BandedWorkItem | None:
        """Dequeue one item using live predicate / on_dequeued hooks (tests only)."""
        with self._condition:
            return self._pop_runnable_item_locked()

    def register(self, orchestrator: ComputeOrchestrator) -> int:
        """Register an orchestrator for pool completion routing; return its registration id."""
        with self._condition:
            orchestrator_id = self._next_orchestrator_id
            self._next_orchestrator_id += 1
            self._orchestrators[orchestrator_id] = orchestrator
            return orchestrator_id

    def unregister(self, orchestrator_id: int) -> None:
        """Remove an orchestrator and drop any queued work for it."""
        with self._condition:
            self._orchestrators.pop(orchestrator_id, None)
            if self._work_queue:
                self._work_queue = deque(
                    item for item in self._work_queue if item.orchestrator_id != orchestrator_id
                )

    def submitter_for(self, orchestrator_id: int) -> PoolSubmitter:
        """Return a pool submitter callback bound to one orchestrator registration."""
        return partial(self.submit, orchestrator_id)

    def submit(
        self,
        orchestrator_id: int,
        node: ComputeNodeRun,
        step: ComputeStepSpec,
        *,
        work: PoolStepWork,
    ) -> None:
        """Enqueue one ready orchestrator step for pool execution.

        Keeps the :class:`PoolSubmitter` contract: once the item is enqueued
        this returns, so an enqueue hook that raises is logged and contained.
        """
        item = PoolWorkItem(
            orchestrator_id=orchestrator_id,
            scope=node.scope,
            execution_generation=node.execution_generation,
            step_kind=step.step_kind,
            backend=step.backend,
            step_index=node.step_index,
            work=work,
        )
        with self._condition:
            self._work_queue.append(item)
            on_enqueued = self._on_item_enqueued
            enqueued = self._with_published_band_locked(item)
            queue_depth = len(self._work_queue)
            self._condition.notify()
        # Outside the pool lock: enqueue hooks take the diagnostics controller lock
        # (must not nest under the pool condition -- workers hold pool then
        # controller in predicate / on_dequeued).
        if on_enqueued is not None:
            try:
                on_enqueued(enqueued, queue_depth)
            except BaseException:
                logger.exception("Compute pool enqueue hook failed for %r", item.scope)

    def shutdown(self) -> None:
        """Stop the workers, waiting up to a second for each.

        The waits hold no lock: a step that is finishing takes the pool condition.
        """
        with self._condition:
            self._shutdown = True
            self._condition.notify_all()
        for thread in self._workers:
            thread.join(timeout=1.0)

    def _worker_loop(self) -> None:
        while True:
            try:
                picked = self._take_next_item()
            except BaseException:
                with self._condition:
                    self._worker_exception_count += 1
                logger.exception("compute pool worker failed while dequeuing; continuing")
                continue
            if picked is None:
                return
            try:
                self._execute_item(picked)
            except BaseException:
                with self._condition:
                    self._worker_exception_count += 1
                logger.exception(
                    "compute pool worker failed while executing %s %s; continuing",
                    picked.item.step_kind,
                    picked.item.scope,
                )

    def _take_next_item(self) -> BandedWorkItem | None:
        with self._condition:
            while not self._shutdown:
                picked = self._pop_runnable_item_locked()
                if picked is not None:
                    return picked
                self._condition.wait(timeout=_DEQUEUE_WAIT_SECONDS)
            return None

    def _pop_runnable_item_locked(self) -> BandedWorkItem | None:
        """Pick, pop, and record one runnable item at its currently published band.

        The dequeue predicate is evaluated for each live queued item before the
        pick; it is skipped for an ended item, and not consulted at all when an
        ended item is picked. It must be side-effect free: grant or other mutable
        gate state belongs in the ``on_item_dequeued`` hook, invoked here after the
        pop so concurrent workers cannot both claim the same grant.

        An item whose execution has ended is never held by the predicate: it is
        picked first, in queue order, and ``begin_pool_step`` drops it unrun, so
        dead work does not wait behind live work of a higher band.
        """
        on_dequeued = self._on_item_dequeued
        queued = [self._queued_item_state_locked(item) for item in self._work_queue]
        ended = next((state.banded for state in queued if state.has_ended), None)
        picked = ended or pick_next_work_item(
            state.banded for state in queued if not self._is_held_locked(state)
        )
        if picked is None:
            return None
        picked_index = next(
            index for index, queued in enumerate(self._work_queue) if queued is picked.item
        )
        del self._work_queue[picked_index]
        self._metrics.dequeues += 1
        self._last_dequeue_monotonic = time.monotonic()
        # Same critical section as pop -- grant burn must be atomic with selection.
        # Callback may take the diagnostics controller lock (pool -> controller).
        if on_dequeued is not None:
            on_dequeued(picked, len(self._work_queue))
        return picked

    def _published_execution_locked(self, item: PoolWorkItem) -> PublishedExecution | None:
        """Return what ``item``'s orchestrator publishes for its scope, or None.

        Reads the orchestrator's immutable published map and never takes the
        orchestrator lock. None when the orchestrator is gone or the scope has
        no non-terminal node.
        """
        orchestrator = self._orchestrators.get(item.orchestrator_id)
        return None if orchestrator is None else orchestrator.published_execution(item.scope)

    def _queued_item_state_locked(self, item: PoolWorkItem) -> _QueuedItemState:
        """Read ``item``'s published execution once: its band now, and whether it has ended.

        An item has ended when its execution is no longer the one published for
        its scope. That is conservative for live work: an item's generation is
        published by the pass that dispatched it, before the item is queued, and
        stays published until its node goes terminal or is replaced. An ended
        item ranks as ``background``: a newer execution's band is not its band.
        """
        published = self._published_execution_locked(item)
        if published is None or published.execution_generation != item.execution_generation:
            return _QueuedItemState(
                banded=BandedWorkItem(item=item, priority_band="background"),
                has_ended=True,
            )
        return _QueuedItemState(
            banded=BandedWorkItem(item=item, priority_band=published.band),
            has_ended=False,
        )

    def _is_held_locked(self, state: _QueuedItemState) -> bool:
        """Whether the dequeue predicate holds a queued item. It never holds an ended one."""
        predicate = self._dequeue_predicate
        if predicate is None or state.has_ended:
            return False
        return not predicate(state.banded.item)

    def _with_published_band_locked(self, item: PoolWorkItem) -> BandedWorkItem:
        """Pair ``item`` with the band it would be picked at now."""
        return self._queued_item_state_locked(item).banded

    def _lookup_orchestrator(self, orchestrator_id: int) -> ComputeOrchestrator | None:
        with self._condition:
            return self._orchestrators.get(orchestrator_id)

    def _execute_item(self, picked: BandedWorkItem) -> None:
        """Run one dequeued item, or drop it when its step may not start.

        The item's orchestrator first confirms that the execution which
        dispatched the item is still running and that the start-or-requeue
        gate permits the step (``begin_pool_step``). Otherwise the
        orchestrator records ``pool_item_dropped`` with its typed reason, and
        the step does not run. Either way the item finishes here, on the
        worker that picked it.
        """
        item = picked.item
        try:
            orchestrator = self._lookup_orchestrator(item.orchestrator_id)
            if orchestrator is None or not _begin_pool_step(orchestrator, item):
                return
            with self._condition:
                self._metrics.thread_executions += 1
            self._build_and_run_step(orchestrator, item)
        finally:
            self._notify_item_finished(item)

    def _build_and_run_step(self, orchestrator: ComputeOrchestrator, item: PoolWorkItem) -> None:
        """Build the step's wire, then run the step if it may still start, and report it.

        While the wire builds, the execution can end (an abort or a replace),
        or a settle can raise its running-step disposition so that the
        start-or-requeue gate refuses the step. ``begin_pool_step`` is asked
        again after the build, so such an item is dropped there exactly as at
        the pick, with its typed reason, and never runs. A wire build or a step
        that raises fails the step through ``complete_pool_step``.
        """
        try:
            with orchestrator.observers.running_step():
                job_wire = item.work.job_wire_for(item.scope)
        except BaseException as exc:
            self._report_item_outcome(item, error=exc)
            return
        if not _begin_pool_step(orchestrator, item):
            return
        try:
            with orchestrator.observers.running_step():
                result_wire = item.work.run_step(job_wire)
        except BaseException as exc:
            self._report_item_outcome(item, error=exc)
            return
        self._report_item_outcome(item, result_wire=result_wire)

    def _notify_item_finished(self, item: PoolWorkItem) -> None:
        with self._condition:
            on_finished = self._on_item_finished
            self._condition.notify_all()
        if on_finished is not None:
            on_finished(item)

    def _report_item_outcome(
        self,
        item: PoolWorkItem,
        *,
        result_wire: object | None = None,
        error: BaseException | None = None,
    ) -> None:
        """Hand one step's result wire, or its error, to the item's orchestrator, if registered.

        The orchestrator applies it only to the execution that dispatched the item.
        """
        orchestrator = self._lookup_orchestrator(item.orchestrator_id)
        if orchestrator is None:
            return
        orchestrator.complete_pool_step(
            item.scope,
            item.execution_generation,
            result_wire=result_wire,
            error=error,
            step_kind=item.step_kind,
            step_index=item.step_index,
        )


_global_worker_pool: ComputeWorkerPool | None = None
_global_worker_pool_lock = threading.Lock()


def get_compute_worker_pool() -> ComputeWorkerPool:
    global _global_worker_pool
    with _global_worker_pool_lock:
        if _global_worker_pool is None:
            _global_worker_pool = ComputeWorkerPool()
        return _global_worker_pool


def retire_compute_worker_pool_for_tests(pool: ComputeWorkerPool) -> None:
    """Stop ``pool`` and join its workers, dropping it if it is the singleton (tests only)."""
    global _global_worker_pool
    with _global_worker_pool_lock:
        if _global_worker_pool is pool:
            _global_worker_pool = None
    # Shut down outside the singleton lock: a step that is finishing may call
    # ``get_compute_worker_pool`` while its worker is joined.
    pool.shutdown()
    if still_running := pool.worker_health().alive_workers:
        logger.warning("%d compute pool workers outlived their join", still_running)


def shutdown_compute_worker_pool_for_tests() -> None:
    """Tear down the process-wide pool singleton (tests only)."""
    with _global_worker_pool_lock:
        pool = _global_worker_pool
    if pool is not None:
        retire_compute_worker_pool_for_tests(pool)


def reset_compute_worker_pool_for_tests(*, worker_count: int = 0) -> ComputeWorkerPool:
    global _global_worker_pool
    shutdown_compute_worker_pool_for_tests()
    with _global_worker_pool_lock:
        _global_worker_pool = ComputeWorkerPool(worker_count=worker_count)
        return _global_worker_pool
