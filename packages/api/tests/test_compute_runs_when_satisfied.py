"""A node whose request is ``runs_when_satisfied`` runs past its scope's saved result.

The flag belongs to the requested scope alone: dependencies do not inherit
it, a joining request can raise it, and nothing clears it. An ensure of a
scope with a saved result does not wait for such a node.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.compute import (
    AnalyticComputeProfile,
    ComputeOrchestrator,
    ComputeRequest,
    ComputeStepSpec,
    ComputeWaitTimeoutError,
    build_compute_registry,
)
from api.compute.wire import StepResult

from tests.compute_orchestrator_fixtures import (
    RecordingPoolSubmitter,
    SatisfiedAtPolicy,
    inline_compute_registration,
    make_compute_scope,
    make_export_scope,
    pool_compute_registration,
)
from tests.compute_pool_test_helpers import complete_running_pool_step
from tests.fixtures.export_framework.diamond_exports import BRANCH_B_ID, SHARED_ID
from tests.fixtures.export_framework.harness import (
    DIAMOND_FIXTURE_EXPORT_REGISTRY,
    make_fixture_query_context,
)

SAVED_WIRE = {"result": "saved"}
SOLVED_WIRE = {"result": "solved"}


def _ctx(sample_turn):
    return make_fixture_query_context(sample_turn, registry=DIAMOND_FIXTURE_EXPORT_REGISTRY)


def _shared_scope(sample_turn):
    return make_compute_scope(SHARED_ID, make_export_scope(sample_turn))


@pytest.mark.parametrize(
    ("runs_when_satisfied", "expected_steps", "expected_wire", "expected_short_circuits"),
    [
        (True, ["materialize", "solve", "solve"], SOLVED_WIRE, 0),
        (False, [], SAVED_WIRE, 1),
    ],
    ids=["flagged", "unflagged"],
)
def test_only_a_flagged_node_runs_every_step_on_a_satisfied_scope(
    sample_turn, runs_when_satisfied, expected_steps, expected_wire, expected_short_circuits
):
    """The steps cover each way back to dispatch: the next profile step, and a requeued one."""
    scope = _shared_scope(sample_turn)
    steps_run: list[str] = []
    solve_results = [
        StepResult(outcome="continue"),
        StepResult(outcome="persist", payload=SOLVED_WIRE),
    ]

    def materialize(_job) -> StepResult:
        steps_run.append("materialize")
        return StepResult(outcome="persist", persist_then_continue=True)

    def solve(_job) -> StepResult:
        steps_run.append("solve")
        return solve_results.pop(0)

    registration = replace(
        inline_compute_registration(SHARED_ID),
        compute_profile=AnalyticComputeProfile(
            steps=(
                ComputeStepSpec(step_kind="materialize", backend="inline"),
                ComputeStepSpec(step_kind="solve", backend="inline"),
            ),
        ),
        persistence_policy=SatisfiedAtPolicy(scope, satisfied_wire=SAVED_WIRE),
        build_step_job_wires=(
            ("materialize", lambda _scope, **_kwargs: {}),
            ("solve", lambda _scope, **_kwargs: {}),
        ),
        run_steps=(("materialize", materialize), ("solve", solve)),
    )
    orchestrator = ComputeOrchestrator(compute_registry=build_compute_registry((registration,)))

    handle = orchestrator.submit(
        ComputeRequest(ctx=_ctx(sample_turn), scope=scope, runs_when_satisfied=runs_when_satisfied)
    )
    orchestrator.run_until_idle()

    assert steps_run == expected_steps
    assert handle.state == "complete"
    assert handle.result_wire == expected_wire
    assert orchestrator.metrics.satisfaction_short_circuits == expected_short_circuits


@pytest.mark.parametrize(
    ("first", "joining", "expected"),
    [(False, True, True), (True, False, True), (False, False, False)],
    ids=["join-raises", "join-cannot-clear", "neither-asks"],
)
def test_a_join_raises_the_flag_and_never_clears_it(sample_turn, first, joining, expected):
    scope = _shared_scope(sample_turn)
    ctx = _ctx(sample_turn)
    registration = replace(
        inline_compute_registration(SHARED_ID),
        persistence_policy=SatisfiedAtPolicy(scope, satisfied_wire=SAVED_WIRE),
    )
    orchestrator = ComputeOrchestrator(compute_registry=build_compute_registry((registration,)))
    release = orchestrator.observers.register_dispatch_gate(lambda _node: False)
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope, runs_when_satisfied=first))
    node = orchestrator.nodes[scope]

    orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope, runs_when_satisfied=joining))

    assert orchestrator.nodes[scope] is node
    assert node.runs_when_satisfied is expected
    release()
    orchestrator.run_until_idle()
    assert node.result_wire == ({"result": SHARED_ID} if expected else SAVED_WIRE)


def test_a_dependency_does_not_inherit_the_flag(sample_turn):
    export_scope = make_export_scope(sample_turn)
    shared = make_compute_scope(SHARED_ID, export_scope)
    root = make_compute_scope(BRANCH_B_ID, export_scope)
    policy = SatisfiedAtPolicy(shared, root, satisfied_wire=SAVED_WIRE)
    orchestrator = ComputeOrchestrator(
        compute_registry=build_compute_registry(
            replace(inline_compute_registration(analytic_id), persistence_policy=policy)
            for analytic_id in (SHARED_ID, BRANCH_B_ID)
        )
    )

    orchestrator.submit(
        ComputeRequest(
            ctx=_ctx(sample_turn),
            scope=root,
            step_kind="materialize",
            runs_when_satisfied=True,
        )
    )
    orchestrator.run_until_idle()

    assert orchestrator.nodes[root].dependency_scopes == (shared,)
    assert orchestrator.nodes[root].result_wire == {"result": BRANCH_B_ID}
    assert orchestrator.nodes[shared].runs_when_satisfied is False
    assert orchestrator.nodes[shared].result_wire == SAVED_WIRE


def _orchestrator_running_past(sample_turn, policy: SatisfiedAtPolicy):
    """A flagged pool step running at the shared scope, and an ensure request for that scope."""
    ctx = _ctx(sample_turn)
    scope = _shared_scope(sample_turn)
    orchestrator = ComputeOrchestrator(
        compute_registry=build_compute_registry(
            (pool_compute_registration(SHARED_ID, persistence_policy=policy),)
        ),
        pool_submitter=RecordingPoolSubmitter(),
    )
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope, runs_when_satisfied=True))
    assert orchestrator.nodes[scope].state == "running"
    return orchestrator, ComputeRequest(ctx=ctx, scope=scope)


def test_an_ensure_of_a_satisfied_scope_does_not_wait_for_its_flagged_node(sample_turn):
    scope = _shared_scope(sample_turn)
    orchestrator, ensure_request = _orchestrator_running_past(sample_turn, SatisfiedAtPolicy(scope))

    # With no time allowed, a wait would raise ComputeWaitTimeoutError.
    handle = orchestrator.ensure_scope(ensure_request, timeout=0)

    assert handle.state == "attach_inflight"
    assert orchestrator.nodes[scope].state == "running"


def test_an_ensure_of_an_unsatisfied_scope_waits_for_its_flagged_node(sample_turn):
    orchestrator, ensure_request = _orchestrator_running_past(sample_turn, SatisfiedAtPolicy())

    with pytest.raises(ComputeWaitTimeoutError):
        orchestrator.ensure_scope(ensure_request, timeout=0)


def test_an_ensure_of_a_satisfied_scope_does_not_raise_its_flagged_nodes_failure(sample_turn):
    """The saved result still holds when the run past it failed."""
    scope = _shared_scope(sample_turn)
    orchestrator, ensure_request = _orchestrator_running_past(sample_turn, SatisfiedAtPolicy(scope))
    failure = RuntimeError("run past the saved result failed")
    complete_running_pool_step(orchestrator, scope, error=failure)

    handle = orchestrator.ensure_scope(ensure_request, timeout=0)

    assert handle.state == "failed"
    assert handle.error is failure
