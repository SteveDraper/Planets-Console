"""A force_fresh submit joins a completed root whose result its caller accepts.

``ComputeRequest.reuses_completed_result`` lets a caller that read its own
liveness before submitting keep a node that has since completed on its
behalf, rather than replace it with a fresh execution.
"""

from __future__ import annotations

from api.compute import ComputeOrchestrator, ComputeRequest, build_compute_registry

from tests.compute_orchestrator_fixtures import (
    inline_compute_registration,
    make_compute_scope,
    make_export_scope,
)
from tests.fixtures.export_framework.diamond_exports import SHARED_ID
from tests.fixtures.export_framework.harness import (
    DIAMOND_FIXTURE_EXPORT_REGISTRY,
    make_fixture_query_context,
)


def _completed_root(sample_turn):
    orchestrator = ComputeOrchestrator(
        compute_registry=build_compute_registry((inline_compute_registration(SHARED_ID),))
    )
    ctx = make_fixture_query_context(sample_turn, registry=DIAMOND_FIXTURE_EXPORT_REGISTRY)
    scope = make_compute_scope(SHARED_ID, make_export_scope(sample_turn))
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope))
    completed = orchestrator.nodes[scope]
    assert completed.state == "complete"
    return orchestrator, ctx, scope, completed


def _record_lifecycle_kinds(orchestrator: ComputeOrchestrator) -> list[str]:
    kinds: list[str] = []
    orchestrator.observers.register_lifecycle_listener(
        lambda kind, *_args, **_kwargs: kinds.append(kind)
    )
    return kinds


def test_a_force_fresh_submit_joins_a_completed_root_whose_result_it_accepts(sample_turn):
    orchestrator, ctx, scope, completed = _completed_root(sample_turn)
    lifecycle_kinds = _record_lifecycle_kinds(orchestrator)
    offered_wires: list[object | None] = []

    def accepts(result_wire: object | None) -> bool:
        offered_wires.append(result_wire)
        return True

    handle = orchestrator.submit(
        ComputeRequest(ctx=ctx, scope=scope, force_fresh=True, reuses_completed_result=accepts)
    )

    assert orchestrator.nodes[scope] is completed
    assert handle.state == "complete"
    assert offered_wires == [completed.result_wire]
    assert "force_fresh_replace" not in lifecycle_kinds
    assert "force_fresh_attach" not in lifecycle_kinds


def test_a_force_fresh_submit_replaces_a_completed_root_whose_result_it_refuses(sample_turn):
    orchestrator, ctx, scope, completed = _completed_root(sample_turn)

    orchestrator.submit(
        ComputeRequest(
            ctx=ctx,
            scope=scope,
            force_fresh=True,
            reuses_completed_result=lambda _result_wire: False,
        )
    )

    replacement = orchestrator.nodes[scope]
    assert replacement is not completed
    assert replacement.execution_generation > completed.execution_generation
