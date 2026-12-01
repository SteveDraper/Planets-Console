"""Which nodes a fresh root replaces at the scopes its plan reaches.

A planned dependency scope that already holds a terminal node, ``complete``
or ``failed``, gets a fresh node. Satisfaction is decided at dispatch: a
fresh node whose durable result holds completes from the policy's
``satisfied_result_wire`` without running, so a dependent always snapshots a
real dependency output.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.compute import ComputeOrchestrator, ComputeRequest, build_compute_registry
from api.compute.errors import ComputeScopeAbortedError

from tests.compute_orchestrator_fixtures import (
    SatisfiedAtPolicy,
    inline_compute_registration,
    make_compute_scope,
    make_export_scope,
    submit_while_dispatch_held,
)
from tests.fixtures.export_framework.diamond_exports import BRANCH_B_ID, SHARED_ID
from tests.fixtures.export_framework.harness import (
    DIAMOND_FIXTURE_EXPORT_REGISTRY,
    make_fixture_query_context,
)
from tests.fixtures.export_framework.state import FIXTURE_EXPORT_STATE

SATISFIED_WIRE = {"result": "from durable storage"}


class _SharedStepError(RuntimeError):
    pass


def _raise_shared_step(_job) -> None:
    raise _SharedStepError("shared step failed")


def _orchestrator(shared_policy: SatisfiedAtPolicy, *, does_shared_step_raise: bool = False):
    """Shared plus a dependent branch that records the dependency outputs it was built with."""
    recorded_dependency_outputs: list = []
    shared = replace(inline_compute_registration(SHARED_ID), persistence_policy=shared_policy)
    if does_shared_step_raise:
        shared = replace(shared, run_steps=(("materialize", _raise_shared_step),))

    def build_branch_job_wire(scope, **kwargs):
        recorded_dependency_outputs.append(kwargs["dependency_outputs"])
        return {"scope": scope.analytic_id}

    branch = replace(
        inline_compute_registration(BRANCH_B_ID),
        build_step_job_wires=(("materialize", build_branch_job_wire),),
    )
    orchestrator = ComputeOrchestrator(compute_registry=build_compute_registry((shared, branch)))
    return orchestrator, recorded_dependency_outputs


def _scopes(sample_turn):
    export_scope = make_export_scope(sample_turn)
    return (
        export_scope,
        make_compute_scope(SHARED_ID, export_scope),
        make_compute_scope(BRANCH_B_ID, export_scope),
    )


def _ctx(sample_turn):
    return make_fixture_query_context(sample_turn, registry=DIAMOND_FIXTURE_EXPORT_REGISTRY)


def test_a_satisfied_synthetic_complete_dependency_is_replaced_and_feeds_its_durable_wire(
    sample_turn,
):
    """A wireless synthetic root later planned as a dependency completes from disk.

    A root whose export is already ensured plans nothing and registers a
    synthetic ``complete`` node with no result wire. Once the walk finds that
    export gone, a dependent plans the scope again. The policy still reads
    satisfied (a durable write landed after the walk), so the fresh node
    short-circuits with the policy's wire instead of running.
    """
    export_scope, shared, dependent = _scopes(sample_turn)
    policy = SatisfiedAtPolicy(shared, satisfied_wire=SATISFIED_WIRE)
    orchestrator, recorded_dependency_outputs = _orchestrator(policy)
    ctx = _ctx(sample_turn)
    FIXTURE_EXPORT_STATE.mark_persisted(SHARED_ID, export_scope)
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=shared))
    synthetic = orchestrator.nodes[shared]
    assert synthetic.state == "complete"
    assert synthetic.result_wire is None
    short_circuits_before = orchestrator.metrics.satisfaction_short_circuits
    FIXTURE_EXPORT_STATE.persisted.discard((SHARED_ID, export_scope))

    orchestrator.submit(ComputeRequest(ctx=ctx, scope=dependent))

    rebuilt = orchestrator.nodes[shared]
    assert rebuilt.execution_generation != synthetic.execution_generation
    assert rebuilt.state == "complete"
    assert rebuilt.result_wire == SATISFIED_WIRE
    assert orchestrator.metrics.satisfaction_short_circuits == short_circuits_before + 1
    assert orchestrator.nodes[dependent].state == "complete"
    assert [outputs.get(shared) for outputs in recorded_dependency_outputs] == [SATISFIED_WIRE]


def _fail_shared_by_its_step(orchestrator, ctx, shared) -> None:
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=shared))
    assert isinstance(orchestrator.nodes[shared].error, _SharedStepError)


def _abort_shared(orchestrator, ctx, shared) -> None:
    submit_while_dispatch_held(orchestrator, ctx, (shared,))
    assert orchestrator.abort_scope(shared, ComputeScopeAbortedError("cancelled"))


@pytest.mark.parametrize(
    "fail_shared",
    [_fail_shared_by_its_step, _abort_shared],
    ids=["step-failure", "abort"],
)
def test_a_satisfied_failed_dependency_is_replaced_and_its_dependent_completes(
    sample_turn, fail_shared
):
    """A failed terminal at a planned dependency scope is rebuilt, not reused.

    A failed node never feeds a dependent: a step failure cascades to it and
    an abort leaves it waiting. The fresh node completes from durable storage
    at dispatch, so the dependent runs on the satisfied wire.
    """
    _export_scope, shared, dependent = _scopes(sample_turn)
    policy = SatisfiedAtPolicy(satisfied_wire=SATISFIED_WIRE)
    orchestrator, recorded_dependency_outputs = _orchestrator(policy, does_shared_step_raise=True)
    ctx = _ctx(sample_turn)
    fail_shared(orchestrator, ctx, shared)
    failed = orchestrator.nodes[shared]
    assert failed.state == "failed"
    policy.satisfied_scopes.add(shared)

    orchestrator.submit(ComputeRequest(ctx=ctx, scope=dependent))

    rebuilt = orchestrator.nodes[shared]
    assert rebuilt.execution_generation != failed.execution_generation
    assert rebuilt.state == "complete"
    assert orchestrator.nodes[dependent].state == "complete"
    assert [outputs.get(shared) for outputs in recorded_dependency_outputs] == [SATISFIED_WIRE]
