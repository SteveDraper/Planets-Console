"""Walk one export scope, and plan that walk, as a submission does."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from api.analytics import export_turn_fill
from api.analytics.export_context import AnalyticQueryContext
from api.analytics.export_dependency_walk import DependencyWalkResult
from api.analytics.export_types import ExportScope
from api.compute.dag import PlannedComputeNode, plan_compute_dag
from api.compute.registry import AnalyticComputeRegistration


def walk_without_fill(
    ctx: AnalyticQueryContext,
    analytic_id: str,
    scope: ExportScope,
    *,
    force_root: bool = False,
    backfill_earlier_turns: bool,
    before_fetch: Callable[[], None] | None = None,
) -> DependencyWalkResult:
    """A ``prepare_dependency_chain_turns`` stand-in: the same walk, with no turn fetched.

    It walks through the fill's own ``walk_dependency_tree``, so a test that
    patches that walk changes this one too. The walk it returns may be partial.
    """
    del before_fetch
    return export_turn_fill.walk_dependency_tree(
        ctx,
        analytic_id,
        scope,
        visiting=set(),
        force_root=force_root,
        backfill_earlier_turns=backfill_earlier_turns,
    )


def walk_and_plan(
    ctx: AnalyticQueryContext,
    analytic_id: str,
    export_scope: ExportScope,
    *,
    compute_registry: Mapping[str, AnalyticComputeRegistration],
    force_root: bool = False,
) -> tuple[PlannedComputeNode, ...]:
    """The nodes a submission of ``export_scope`` plans, read with ``ctx``'s backfill choice."""
    walk = walk_without_fill(
        ctx,
        analytic_id,
        export_scope,
        force_root=force_root,
        backfill_earlier_turns=ctx.backfill_earlier_turns_enabled(),
    )
    return plan_compute_dag(walk, compute_registry=compute_registry)
