"""Per-analytic persistence hooks for the compute orchestrator."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from api.compute.scope import ComputeScope
from api.evidence_losses import EvidenceWatch

if TYPE_CHECKING:
    from api.analytics.export_context import AnalyticQueryContext


@dataclass(frozen=True)
class PersistDependencyRecovery:
    """Demote the persisting node to ``waiting_deps`` and recreate a dependency.

    Analytic ``PersistencePolicy.persist`` raises :class:`PersistDeferredError`
    carrying this when a durable write cannot complete until another scope is
    re-run. The orchestrator handles the signal generically -- no analytic ids
    or feature exceptions in the shared path. This is a real dependency wait,
    not soft ``parked`` / outcome ``park``.

    Every recovery recreates ``dependency_scope`` with a ``force_fresh`` submit
    that enters at ``step_kind`` (name the first step for a full re-run) and
    forces its root, so a dependency already satisfied on disk is re-run
    rather than registered as satisfied. ``step_kind`` must name a step of the
    dependency's compute profile, and the dependency analytic must have a
    walkable (non-empty) export catalog; otherwise the orchestrator fails the
    node with :class:`InvalidPersistDependencyRecoveryError`.
    """

    dependency_scope: ComputeScope
    step_kind: str


class InvalidPersistDependencyRecoveryError(ValueError):
    """A :class:`PersistDependencyRecovery` names a dependency the orchestrator cannot recreate.

    The dependency analytic is not registered with ``step_kind`` in its
    compute profile, or has no walkable export catalog. The orchestrator
    fails the deferring node with it, before any dependency submit.
    """

    def __init__(self, recovery: PersistDependencyRecovery) -> None:
        super().__init__(
            f"persist-deferred recovery cannot recreate {recovery.dependency_scope!r} "
            f"from step_kind {recovery.step_kind!r}"
        )
        self.recovery = recovery


class PersistDeferredError(Exception):
    """Raised from ``PersistencePolicy.persist`` when the write must wait on a dependency.

    The orchestrator demotes the node to ``waiting_deps`` (not ``failed``, not
    soft ``parked``), grafts ``recovery.dependency_scope`` onto the node's
    dependency edges when missing, and submits that scope ``force_fresh`` so
    the recreated dependency's close can wake rematerialization.
    """

    def __init__(self, message: str, *, recovery: PersistDependencyRecovery) -> None:
        super().__init__(message)
        self.recovery = recovery


class PersistencePolicy(Protocol):
    """Analytic-owned cache schema, write gates, merge, epochs, and loss of saved evidence."""

    def is_satisfied(self, ctx: AnalyticQueryContext, scope: ComputeScope) -> bool:
        """Return whether the scope already has a durable satisfied result."""
        ...

    def satisfied_result_wire(
        self,
        ctx: AnalyticQueryContext,
        scope: ComputeScope,
    ) -> object | None:
        """The durable result as a result wire, or None when there is none to give.

        Read through :func:`satisfied_wire_for` when a scope completes without
        running. Dependents and stream listeners may need a real wire (e.g.
        fleet ``persistedLedgerWire``). Return None when the analytic has no
        wire shape for a cheap complete, or the scope has no satisfied durable
        result.
        """
        ...

    def persist(
        self,
        ctx: AnalyticQueryContext,
        scope: ComputeScope,
        result_wire: object,
    ) -> Callable[[], None] | None:
        """Persist a completed result wire after orchestrator epoch checks.

        The orchestrator invokes this **outside** its lock, but **before** marking
        the node ``complete``. Callers that observe terminal node state or run
        after node-complete listeners may assume durable artifacts already exist.

        Return an optional side-effect callback (e.g. ledger-persisted notification)
        to run once the orchestrator lock is released again. When the node
        completes, it runs after the node is marked complete. It also runs when
        the node is abandoned after this write (its epoch moved or it was
        cancelled), so it must be correct for a write the node never completes
        on. It does not run when ``persist`` raises.

        May raise :class:`PersistDeferredError` when the durable write cannot
        complete until a dependency is recreated; the orchestrator demotes
        the node to ``waiting_deps`` and applies ``recovery`` generically.
        """
        ...

    def invalidation_generation(self, ctx: AnalyticQueryContext, scope: ComputeScope) -> int:
        """Return the current invalidation epoch for one compute scope."""
        ...

    def watch_evidence(self, ctx: AnalyticQueryContext, root_scope: ComputeScope) -> EvidenceWatch:
        """Watch the saved evidence this analytic supplies to a plan rooted at ``root_scope``.

        ``root_scope`` may be another analytic's: a scores root rests on fleet
        ledgers too. The watch starts now, so call this before the walk that reads
        the evidence, and never under the orchestrator lock, because choosing what
        to watch may read a stored turn. A context without this analytic's
        services gives an empty watch.
        """
        ...


def satisfied_wire_for(
    policy: PersistencePolicy,
    ctx: AnalyticQueryContext,
    scope: ComputeScope,
) -> object:
    """The result wire ``scope`` completes with when it does not run.

    The policy's wire, else ``{}``, which readers of a dependency output take as
    "read it from persistence". Never None, so every such ``complete`` node can
    feed a dependent.
    """
    wire = policy.satisfied_result_wire(ctx, scope)
    return {} if wire is None else wire


def defers_to_persistence(result_wire: object) -> bool:
    """Whether ``result_wire`` is the ``{}`` that :func:`satisfied_wire_for` gives.

    Such a node completed without running and without a policy wire, so its
    readers go to persistence for the result.
    """
    return isinstance(result_wire, dict) and not result_wire
