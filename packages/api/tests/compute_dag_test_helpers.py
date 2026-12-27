"""Walk one export scope, and plan that walk, as a submission does.

:func:`run_after_plans` lands a change between a submission's plan and its registration.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping

from api.analytics import export_turn_fill
from api.analytics.export_context import AnalyticQueryContext
from api.analytics.export_dependency_walk import DependencyWalkResult
from api.analytics.export_types import ExportScope
from api.compute.dag import PlannedComputeNode, plan_compute_dag
from api.compute.registry import AnalyticComputeRegistration

ACTION_WAIT_SECONDS = 10.0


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


def run_on_another_thread(action: Callable[[], None]) -> None:
    """Run ``action`` to its end on its own thread, and re-raise what it raises."""
    errors: list[BaseException] = []

    def run() -> None:
        try:
            action()
        except BaseException as error:
            errors.append(error)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout=ACTION_WAIT_SECONDS)
    assert not thread.is_alive(), "the action did not end"
    if errors:
        raise errors[0]


def no_change() -> None:
    """The action after a plan that nothing changes under."""


def run_after_plans(
    monkeypatch, *actions: Callable[[], None]
) -> list[tuple[PlannedComputeNode, ...]]:
    """Run the k-th action once the k-th plan is made, before that plan is registered.

    Each action runs to its end on another thread. Later plans are left alone.
    Returns the list every plan is added to as it is made.
    """
    remaining = list(actions)
    plans: list[tuple[PlannedComputeNode, ...]] = []

    def plan_then_act(walk, *, compute_registry):
        planned = plan_compute_dag(walk, compute_registry=compute_registry)
        plans.append(planned)
        if remaining:
            run_on_another_thread(remaining.pop(0))
        return planned

    monkeypatch.setattr("api.compute.orchestrator_submission.plan_compute_dag", plan_then_act)
    return plans
