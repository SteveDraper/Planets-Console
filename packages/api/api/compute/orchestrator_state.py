"""Compute request, mutable node state, and caller-visible handles."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import KW_ONLY, dataclass, field
from typing import TYPE_CHECKING, Literal, get_args

from api.analytics.export_context import AnalyticQueryContext
from api.compute.constants import ENSURE_WAIT_TIMEOUT_SEC
from api.compute.errors import ComputeWaitTimeoutError
from api.compute.orchestration_bundle import OrchestrationBundle
from api.compute.priority_band import ComputePriorityBand, ComputeRequestBand, highest_band
from api.compute.running_step import RunningStepDisposition
from api.compute.scope import ComputeScope, format_compute_scope_key
from api.compute.step_execution_key import ExecutionRef
from api.compute.submission_open import SubmissionOpen

if TYPE_CHECKING:
    from api.compute.orchestrator_observers import OrchestratorObservers

NodeState = Literal[
    "waiting_deps",
    "parked",
    "ready",
    "running",
    "attach_inflight",
    "complete",
    "failed",
]

TERMINAL_NODE_STATES: frozenset[NodeState] = frozenset({"complete", "failed"})

_REQUEST_BANDS: tuple[ComputeRequestBand, ...] = get_args(ComputeRequestBand)


@dataclass(frozen=True)
class ComputeRequest:
    """One orchestrator submission for a compute scope.

    ``priority_band`` is the standing band the request raises on its own
    scope. ``stream_attached`` is never requested: a node derives it from a
    live shell stream watching it or a dependent.
    """

    scope: ComputeScope
    step_kind: str | None = None
    priority_band: ComputeRequestBand = "background"
    force_fresh: bool = False
    bundle: OrchestrationBundle | None = None
    ctx: AnalyticQueryContext | None = None
    # Root turn and backfill choice. None until submission entry resolves it.
    # A resubmitted hop passes the pair it was planned under. An explicit open
    # turn on that pair wins over the scope turn.
    submission_open: SubmissionOpen | None = None
    # The node execution whose post-lock dependency submit this is. Set only by
    # the orchestrator's own dependency submits; the submit is refused unless
    # that execution is still live when the plan would be registered.
    requester: ExecutionRef | None = None
    # A submission that would replace a completed node at its scope joins it
    # instead when this accepts the node's result wire, as a cache hit, even
    # when force_fresh. Called under the orchestrator lock, so it must only
    # read the wire and take no lock.
    reuses_completed_result: Callable[[object | None], bool] | None = None
    # Run the root's steps even when its scope already has a saved result.
    # Dependencies do not inherit it. It does not replace a finished node
    # (``force_fresh`` does) or force the root's walk: name an entry step, so
    # that the dependencies of a satisfied scope are planned.
    runs_when_satisfied: bool = False

    def __post_init__(self) -> None:
        if self.priority_band not in _REQUEST_BANDS:
            raise ValueError(
                f"ComputeRequest priority_band must be one of {_REQUEST_BANDS}, "
                f"got {self.priority_band!r}"
            )

    def resolved_bundle(self) -> OrchestrationBundle | None:
        """Return the caller-supplied bundle, or build one from ``ctx`` for convenience."""
        if self.bundle is not None:
            return self.bundle
        if self.ctx is not None:
            return OrchestrationBundle.from_context(self.ctx)
        return None


@dataclass(frozen=True)
class ResolvedComputeRequest(ComputeRequest):
    """ComputeRequest whose submission open is already resolved.

    Orchestrator methods that run under the lock take this type.
    ``submission_open`` has no default, so an unresolved request cannot
    cross that boundary.
    """

    _: KW_ONLY
    # ``field()`` keeps this required; the base class default is None.
    submission_open: SubmissionOpen = field()


@dataclass
class ComputeHandle:
    """Caller-visible orchestrator handle for one submission."""

    scope: ComputeScope
    _node: ComputeNodeRun
    _observers: OrchestratorObservers = field(compare=False, repr=False)
    is_waiter: bool = False
    _waiter_error: BaseException | None = field(default=None, compare=False)

    @property
    def error(self) -> BaseException | None:
        if self.is_waiter:
            return self._waiter_error
        if self._node.state == "failed":
            return self._node.error
        return None

    @property
    def state(self) -> NodeState:
        if self.is_waiter and not self._node.is_terminal:
            return "attach_inflight"
        return self._node.state

    @property
    def result_wire(self) -> object | None:
        return self._node.result_wire

    def wait(self, timeout: float | None = ENSURE_WAIT_TIMEOUT_SEC) -> ComputeHandle:
        """Block until this scope is terminal on the orchestration plane.

        Default timeout is :data:`ENSURE_WAIT_TIMEOUT_SEC` (300s). Pass ``None`` to
        wait without a deadline. On timeout raises :class:`ComputeWaitTimeoutError`
        for this waiter only -- in-flight DAG work is not cancelled (T1 / #204).

        Soft ``parked`` is not terminal; waiters keep blocking until ``complete`` /
        ``failed`` or timeout.

        Raises :class:`NestedBlockingWaitError` when called inside a drain or a
        step of the orchestrator, even for a handle that is already terminal.
        """
        self._observers.reject_blocking_wait("ComputeHandle.wait")
        condition = self._observers.condition

        with condition:
            if not self._node.is_terminal:
                if timeout is None:
                    while not self._node.is_terminal:
                        condition.wait()
                else:
                    deadline = time.monotonic() + timeout
                    while not self._node.is_terminal:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise ComputeWaitTimeoutError(
                                "compute wait for "
                                f"{format_compute_scope_key(self.scope)} "
                                f"did not complete within {timeout}s",
                                scope=self.scope,
                                timeout_sec=timeout,
                            )
                        condition.wait(timeout=remaining)

            error = self.error
            if error is not None:
                raise error
            return self


@dataclass(frozen=True)
class PublishedExecution:
    """What a dispatch pass publishes for one non-terminal node, for lock-free readers.

    ``band`` is the node's derived priority band. ``execution_generation`` is
    the execution the node was at that pass. An item whose generation differs,
    or whose scope has no entry, belongs to an execution that has ended: that
    is a sufficient condition of staleness, not the definition, which stays
    :meth:`NodeExecutionBinding.is_running_execution`.
    """

    band: ComputePriorityBand
    execution_generation: int


@dataclass(frozen=True, slots=True)
class PersistDeferral:
    """One persist-deferred recovery of a node execution.

    ``superseded`` is the terminal execution of ``dependency_scope`` the
    recovery asked to be recreated (None when the scope had no node or its
    node was still live). ``invalidation_generation`` is the deferring node's
    own generation when it deferred: a later deferral onto the same scope at
    the same generation means the recovery changed nothing.
    """

    dependency_scope: ComputeScope
    superseded: ExecutionRef | None
    invalidation_generation: int


class NodeExecutionBinding:
    """The rule binding a pool item to the execution of its scope that dispatched it.

    Shared by the live node and its diagnostics snapshot, so the worker that
    drops a stale item and the single-step preview that skips it apply one
    definition of stale.
    """

    state: NodeState
    execution_generation: int

    def is_running_execution(self, execution_generation: int) -> bool:
        """Whether this node is ``running`` as the execution ``execution_generation``.

        A pool item is bound to the execution that dispatched it. Abort and a
        ``force_fresh`` replace give the scope a node of a newer generation, so
        the older item no longer matches it.
        """
        return self.state == "running" and self.execution_generation == execution_generation

    def is_live_execution(self, execution_generation: int) -> bool:
        """Whether this node is the execution ``execution_generation`` and not yet terminal.

        Unlike :meth:`is_running_execution`, any non-terminal state counts: a
        node demoted to ``waiting_deps`` while it waits on a dependency it
        asked for is still the same live execution.
        """
        return (
            self.state not in TERMINAL_NODE_STATES
            and self.execution_generation == execution_generation
        )


@dataclass
class ComputeNodeRun(NodeExecutionBinding):
    """Mutable orchestrator state for one compute scope."""

    scope: ComputeScope
    dependency_scopes: tuple[ComputeScope, ...]
    state: NodeState = "waiting_deps"
    profile_step_index: int = 0
    step_index: int = 0
    # The highest band a request for this scope asked for. Dependencies keep
    # the default and take their band from their dependents.
    standing_band: ComputeRequestBand = "background"
    # The band this node would be picked at now. It starts as the standing
    # band and is then written only by each dispatch pass's derivation. A step
    # a worker already picked keeps its picked band on its execution records.
    priority_band: ComputePriorityBand = field(init=False)
    execution_generation: int = 0
    generation_at_submit: int | None = None
    result_wire: object | None = None
    error: BaseException | None = None
    # Analytic park site reason from the step's ``park`` outcome; set while ``parked``.
    park_reason: str | None = None
    waiters: list[ComputeHandle] = field(default_factory=list)
    # Leader-retained query context / export services.
    bundle: OrchestrationBundle | None = None
    # How far this execution may go past the step a worker picked
    # (``RunningStepDisposition.permits``). Written under the orchestrator
    # lock; a settle only raises it.
    running_step: RunningStepDisposition = RunningStepDisposition.CONTINUE
    # This execution's last persist-deferred recovery. Readiness reads its
    # ``superseded`` execution as not there, and the recovery bound compares a
    # new deferral against it.
    last_persist_deferral: PersistDeferral | None = None
    # Dispatch runs every step of this node without asking whether its scope
    # already has a saved result. Read and written under the orchestrator lock.
    runs_when_satisfied: bool = False
    _: KW_ONLY
    # Root turn and backfill choice of the submission that planned this node.
    # A later submission that roots at this scope replaces the open turn and
    # keeps this backfill choice.
    submission_open: SubmissionOpen
    # The one-shot for this root has already been applied. Hops leave this false.
    open_turn_consumed: bool = False

    def __post_init__(self) -> None:
        self.priority_band = self.standing_band

    def raise_standing_band(self, band: ComputeRequestBand) -> None:
        """Keep the higher of the current standing band and ``band``."""
        self.standing_band = highest_band(self.standing_band, band)

    def raise_runs_when_satisfied(self, is_requested: bool) -> None:
        """Set ``runs_when_satisfied`` when ``is_requested``; never clear it."""
        self.runs_when_satisfied = self.runs_when_satisfied or is_requested

    @property
    def execution_ref(self) -> ExecutionRef:
        """This node's execution, as a dependency submit it queues names its requester."""
        return ExecutionRef(scope=self.scope, execution_generation=self.execution_generation)

    @property
    def is_terminal(self) -> bool:
        """Whether this node has reached a final outcome.

        ``parked`` is a soft pause, not terminal -- dependents stay blocked
        until an explicit ``force_fresh`` wake.
        """
        return self.state in TERMINAL_NODE_STATES

    @property
    def blocks_readiness_refresh(self) -> bool:
        """Whether readiness refresh should skip this node.

        True once the node is terminal, already running, or parked -- only
        ``waiting_deps`` and ``ready`` nodes need their dependencies re-checked.
        """
        return self.state in {"complete", "failed", "running", "parked"}
