"""DAG planning for the compute orchestrator from an export dependency walk's result."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from api.analytics.export_dependency_walk import DependencyWalkResult, ExportScopeKey
from api.analytics.export_types import ExportScope
from api.compute.registry import AnalyticComputeRegistration
from api.compute.scope import (
    ComputeScope,
    normalize_export_scope_to_compute_scope,
)
from api.exceptions import ValidationError


@dataclass(frozen=True)
class PlannedComputeNode:
    """One DAG vertex discovered by export dependency walk."""

    scope: ComputeScope
    export_scope: ExportScope
    dependency_scopes: tuple[ComputeScope, ...]


def earliest_planned_turn(planned: tuple[PlannedComputeNode, ...]) -> int | None:
    """Earliest host turn ``planned`` refreshes, or None when the plan is empty."""
    turns = [node.scope.turn for node in planned if isinstance(node.scope.turn, int)]
    if not turns:
        return None
    return min(turns)


def plan_compute_dag(
    walk: DependencyWalkResult,
    *,
    compute_registry: Mapping[str, AnalyticComputeRegistration],
) -> tuple[PlannedComputeNode, ...]:
    """Plan one compute node per scope ``walk`` queued, in the walk's order.

    A pure function of the walk: it reads no storage, so it may run under the
    orchestrator lock. A node depends on each direct dependency of its scope
    that the walk also queued; one it did not queue needs no work.
    Raises ``ValidationError`` for a partial walk, which stopped at a turn that
    is not stored.
    """
    if walk.turn_unavailable is not None:
        missing = walk.unavailable_turn
        missing_suffix = f", missing turn {missing}" if missing is not None else ""
        raise ValidationError(
            f"cannot plan compute DAG: turn unavailable ({walk.turn_unavailable}{missing_suffix})"
        )

    planned_scopes: dict[ExportScopeKey, ComputeScope] = {}
    for pending in walk.pending_ensure:
        registration = compute_registry.get(pending.analytic_id)
        if registration is None:
            raise RuntimeError(
                f"compute registry missing analytic {pending.analytic_id!r} required by DAG plan"
            )
        planned_scopes[pending.key] = normalize_export_scope_to_compute_scope(
            pending.scope,
            analytic_id=pending.analytic_id,
            scope_key_spec=registration.scope_key_spec,
        )

    return tuple(
        PlannedComputeNode(
            scope=planned_scopes[pending.key],
            export_scope=pending.scope,
            dependency_scopes=tuple(
                planned_scopes[dependency]
                for dependency in pending.dependencies
                if dependency in planned_scopes
            ),
        )
        for pending in walk.pending_ensure
    )
