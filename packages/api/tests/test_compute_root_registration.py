"""Which nodes a fresh root replaces and registers, and the result wire each one carries.

A planned dependency scope that already holds a terminal node, ``complete``
or ``failed``, gets a fresh node. A root its plan leaves out is registered as
an ordinary node with no dependency edges. Satisfaction is decided at
dispatch, for roots and dependencies alike: a fresh node whose durable result
holds completes from the policy's ``satisfied_result_wire`` without running.
So a dependent always snapshots a real dependency output.
"""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass, field, replace

import pytest
from api.analytics.export_dependency_walk import is_export_scope_ensure_satisfied
from api.analytics.export_turn_fill import prepare_dependency_chain_turns
from api.compute import (
    AnalyticComputeProfile,
    ComputeOrchestrator,
    ComputeRequest,
    ComputeStepSpec,
    build_compute_registry,
)
from api.compute.errors import ComputeScopeAbortedError
from api.compute.root_plan import PlanAcceptance
from api.compute.submission_open import SubmissionOpen

from tests.compute_orchestrator_fixtures import (
    SatisfiedAtPolicy,
    StubPersistencePolicy,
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


def test_a_late_force_fresh_root_feeds_its_durable_wire_to_a_waiting_dependent(sample_turn):
    """A satisfied scope resubmitted under a live dependent still feeds that dependent.

    The dependent was planned on the first execution and has not dispatched.
    The ``force_fresh`` root plans nothing, so its planless node replaces that
    execution, completes at dispatch, and is what the dependent snapshots.
    """
    export_scope, shared, dependent = _scopes(sample_turn)
    policy = SatisfiedAtPolicy(satisfied_wire=SATISFIED_WIRE)
    orchestrator, recorded_dependency_outputs = _orchestrator(policy)
    release_dependent = orchestrator.observers.register_dispatch_gate(
        lambda node: node.scope != dependent
    )
    ctx = _ctx(sample_turn)
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=dependent))
    first = orchestrator.nodes[shared]
    assert first.state == "complete"
    assert orchestrator.nodes[dependent].state == "ready"
    FIXTURE_EXPORT_STATE.mark_persisted(SHARED_ID, export_scope)
    policy.satisfied_scopes.add(shared)

    orchestrator.submit(ComputeRequest(ctx=ctx, scope=shared, force_fresh=True))
    assert orchestrator.metrics.satisfaction_short_circuits == 1
    assert orchestrator.nodes[shared].execution_generation != first.execution_generation
    release_dependent()
    orchestrator.run_until_idle()

    dependent_node = orchestrator.nodes[dependent]
    assert dependent_node.error is None
    assert dependent_node.state == "complete"
    assert [outputs.get(shared) for outputs in recorded_dependency_outputs] == [SATISFIED_WIRE]


@pytest.mark.parametrize(
    ("policy_wire", "expected_wire"),
    [(SATISFIED_WIRE, SATISFIED_WIRE), (None, {})],
    ids=["policy-wire", "policy-has-none"],
)
def test_a_satisfied_planless_root_completes_at_dispatch_and_releases_its_dependent(
    sample_turn, policy_wire, expected_wire
):
    """A root its plan leaves out is registered ``ready`` and short-circuited at dispatch.

    The ``force_fresh`` root replaces the dependency a live dependent has not
    read yet, so that dependent waits on it. A dispatch gate (as diagnostics
    single-step uses) holds the root ``ready``; once it lifts, the root
    completes with the policy's wire, publishes one ``complete`` outcome and
    releases the dependent. No evidence mark is stored anywhere.
    """
    export_scope, shared, dependent = _scopes(sample_turn)
    policy = SatisfiedAtPolicy(satisfied_wire=policy_wire)
    orchestrator, recorded_dependency_outputs = _orchestrator(policy)
    ctx = _ctx(sample_turn)
    held_scopes = {shared, dependent}
    release_gate = orchestrator.observers.register_dispatch_gate(
        lambda node: node.scope not in held_scopes
    )
    held_scopes.remove(shared)
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=dependent))
    held_scopes.add(shared)
    FIXTURE_EXPORT_STATE.mark_persisted(SHARED_ID, export_scope)
    policy.satisfied_scopes.add(shared)
    outcomes: list = []
    orchestrator.observers.register_scope_outcome_listener(outcomes.append)

    handle = orchestrator.submit(ComputeRequest(ctx=ctx, scope=shared, force_fresh=True))

    assert handle.state == "ready"
    assert orchestrator.nodes[shared].dependency_scopes == ()
    assert orchestrator.nodes[dependent].state == "waiting_deps"
    held_scopes.remove(shared)
    orchestrator.dispatch_ready_work()
    orchestrator.observers.drain_post_lock_callbacks()

    assert handle.state == "complete"
    assert handle.result_wire == expected_wire
    assert orchestrator.metrics.satisfaction_short_circuits == 1
    assert [(outcome.scope, outcome.state, outcome.result_wire) for outcome in outcomes] == [
        (shared, "complete", expected_wire)
    ]
    assert orchestrator.nodes[dependent].state == "ready"
    release_gate()
    orchestrator.run_until_idle()
    assert orchestrator.nodes[dependent].state == "complete"
    assert [outputs.get(shared) for outputs in recorded_dependency_outputs] == [expected_wire]


def test_a_step_kind_submit_for_a_catalogless_registration_runs_that_step(sample_turn):
    """A registration with no walkable catalog plans nothing; its root still enters at its step."""
    analytic_id = "catalogless-two-step"
    ran_steps: list[str] = []
    registration = replace(
        inline_compute_registration(analytic_id),
        compute_profile=AnalyticComputeProfile(
            steps=(
                ComputeStepSpec(step_kind="materialize", backend="inline"),
                ComputeStepSpec(step_kind="tier_solve", backend="inline"),
            ),
        ),
        build_step_job_wires=(
            ("materialize", lambda scope, **_kwargs: {"step": "materialize"}),
            ("tier_solve", lambda scope, **_kwargs: {"step": "tier_solve"}),
        ),
        run_steps=(
            ("materialize", lambda job: ran_steps.append(job["step"]) or {"result": "m"}),
            ("tier_solve", lambda job: ran_steps.append(job["step"]) or {"result": "t"}),
        ),
    )
    orchestrator = ComputeOrchestrator(compute_registry=build_compute_registry((registration,)))
    scope = make_compute_scope(analytic_id, make_export_scope(sample_turn))

    handle = orchestrator.submit(
        ComputeRequest(ctx=_ctx(sample_turn), scope=scope, step_kind="tier_solve")
    )
    orchestrator.run_until_idle()

    assert handle.state == "complete"
    assert handle.result_wire == {"result": "t"}
    assert ran_steps == ["tier_solve"]


def test_a_planless_root_later_planned_as_a_dependency_feeds_the_current_durable_wire(
    sample_turn,
):
    """A planless root later planned as a dependency completes from disk again.

    A root whose export is already ensured plans nothing and completes at
    dispatch with the wire stored at that time. Once the walk finds that
    export gone, a dependent plans the scope again. The policy reads satisfied
    with a newer result (a durable write landed after the walk), so the fresh
    node short-circuits with that wire instead of running.
    """
    export_scope, shared, dependent = _scopes(sample_turn)
    earlier_wire = {"result": "from an earlier durable write"}
    policy = SatisfiedAtPolicy(shared, satisfied_wire=earlier_wire)
    orchestrator, recorded_dependency_outputs = _orchestrator(policy)
    ctx = _ctx(sample_turn)
    FIXTURE_EXPORT_STATE.mark_persisted(SHARED_ID, export_scope)
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=shared))
    planless = orchestrator.nodes[shared]
    assert planless.state == "complete"
    assert planless.result_wire == earlier_wire
    policy.satisfied_wire = SATISFIED_WIRE
    short_circuits_before = orchestrator.metrics.satisfaction_short_circuits
    FIXTURE_EXPORT_STATE.persisted.discard((SHARED_ID, export_scope))

    orchestrator.submit(ComputeRequest(ctx=ctx, scope=dependent))

    rebuilt = orchestrator.nodes[shared]
    assert rebuilt.execution_generation != planless.execution_generation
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


@dataclass
class _RecordingRootPlan:
    """A root plan that keeps the submission's open and records each plan it is offered."""

    submission_open: SubmissionOpen
    accepted: list = field(default_factory=list)

    def accept_plan(self, planned) -> PlanAcceptance:
        self.accepted.append(planned)
        return PlanAcceptance.ACCEPTED


def _submit_root(orchestrator, request):
    return orchestrator.submit(request)


def _ensure_root(orchestrator, request):
    return orchestrator.ensure_scope(request)


@pytest.mark.parametrize("submit_root", [_submit_root, _ensure_root], ids=["submit", "ensure"])
def test_a_walk_satisfied_root_its_policy_fails_is_planned_with_its_edges_and_runs(
    monkeypatch, sample_turn, submit_root
):
    """The root's policy, not the walk, decides that its walk is forced.

    The root's export reads as ensured, so an unforced walk would plan
    nothing. Its persistence policy is unsatisfied, so the fill and the plan
    are both forced: the root is planned with its dependency edge, offered to
    its root plan, and runs after that dependency.
    """
    export_scope, shared, root = _scopes(sample_turn)
    root_plans: list[_RecordingRootPlan] = []

    def open_recording_root_plan(_scope, submission_open, _ctx):
        root_plan = _RecordingRootPlan(submission_open)
        root_plans.append(root_plan)
        return nullcontext(root_plan)

    fill_forces: list[bool] = []

    def recording_fill(*args, **kwargs):
        fill_forces.append(kwargs["force_root"])
        return prepare_dependency_chain_turns(*args, **kwargs)

    monkeypatch.setattr(
        "api.compute.orchestrator_submission.prepare_dependency_chain_turns", recording_fill
    )
    root_registration = replace(
        inline_compute_registration(BRANCH_B_ID),
        persistence_policy=StubPersistencePolicy(),
        open_root_plan=open_recording_root_plan,
    )
    shared_registration = replace(
        inline_compute_registration(SHARED_ID), persistence_policy=SatisfiedAtPolicy()
    )
    orchestrator = ComputeOrchestrator(
        compute_registry=build_compute_registry((shared_registration, root_registration))
    )
    ctx = _ctx(sample_turn)
    FIXTURE_EXPORT_STATE.mark_persisted(BRANCH_B_ID, export_scope)
    assert is_export_scope_ensure_satisfied(
        ctx, BRANCH_B_ID, export_scope, DIAMOND_FIXTURE_EXPORT_REGISTRY[BRANCH_B_ID]
    )

    handle = submit_root(orchestrator, ComputeRequest(ctx=ctx, scope=root))
    orchestrator.run_until_idle()

    assert fill_forces == [True]
    [root_plan] = root_plans
    [accepted] = root_plan.accepted
    planned_root = next(planned for planned in accepted if planned.scope == root)
    assert planned_root.dependency_scopes == (shared,)
    assert handle.state == "complete"
    assert handle.result_wire == {"result": BRANCH_B_ID}
    assert orchestrator.nodes[shared].state == "complete"
    assert orchestrator.metrics.satisfaction_short_circuits == 0
