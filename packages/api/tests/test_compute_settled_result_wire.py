"""What a settled node keeps of its result wire.

An analytic's ``settled_result_wire`` names it. Outcome listeners still get the
whole wire, and a parked node, which is not settled, keeps its own.
"""

from __future__ import annotations

import gc
import traceback
import weakref
from dataclasses import replace

import pytest
from api.compute import ComputeOrchestrator, ComputeRequest, build_compute_registry
from api.compute.orchestrator_observers import ScopeLifecycleSnapshot
from api.compute.wire import StepResult

from tests.compute_orchestrator_fixtures import (
    StubPersistencePolicy,
    inline_compute_registration,
    make_compute_scope,
    make_export_scope,
)
from tests.fixtures.export_framework.diamond_exports import SHARED_ID
from tests.fixtures.export_framework.harness import (
    DIAMOND_FIXTURE_EXPORT_REGISTRY,
    make_fixture_query_context,
)

WHOLE_WIRE = {"key": "k", "bulk": "every combo"}
SETTLED_WIRE = {"key": "k"}


class _WeaklyReferableWire(dict):
    """A result wire a test can watch being released."""


class _RefusingPersistencePolicy(StubPersistencePolicy):
    def persist(self, ctx, scope, result_wire):
        raise RuntimeError("write refused")


def _run_root(sample_turn, step_result: StepResult, **registration_changes):
    """Run one inline step that returns ``step_result``; return its node and its outcomes."""
    # Popped, so the registration does not hold the result after the step ran.
    pending_results = [step_result]
    registration = replace(
        inline_compute_registration(SHARED_ID),
        run_steps=(("materialize", lambda _job: pending_results.pop()),),
        **registration_changes,
    )
    orchestrator = ComputeOrchestrator(compute_registry=build_compute_registry((registration,)))
    outcomes: list[ScopeLifecycleSnapshot] = []
    orchestrator.observers.register_scope_outcome_listener(outcomes.append)
    scope = make_compute_scope(SHARED_ID, make_export_scope(sample_turn))
    ctx = make_fixture_query_context(sample_turn, registry=DIAMOND_FIXTURE_EXPORT_REGISTRY)
    orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope))
    return orchestrator.nodes[scope], outcomes


def _keep_key(result_wire: object) -> object:
    assert isinstance(result_wire, dict)
    return {"key": result_wire["key"]}


@pytest.mark.parametrize("outcome", ["complete", "persist"])
def test_a_completed_node_keeps_the_settled_wire_and_listeners_get_the_whole(sample_turn, outcome):
    node, outcomes = _run_root(
        sample_turn,
        StepResult(outcome=outcome, payload=WHOLE_WIRE),
        settled_result_wire=_keep_key,
    )

    assert node.state == "complete"
    assert node.result_wire == SETTLED_WIRE
    assert [(seen.state, seen.result_wire) for seen in outcomes] == [("complete", WHOLE_WIRE)]


def test_a_node_whose_persist_fails_keeps_the_settled_wire(sample_turn):
    node, outcomes = _run_root(
        sample_turn,
        StepResult(outcome="persist", payload=WHOLE_WIRE),
        settled_result_wire=_keep_key,
        persistence_policy=_RefusingPersistencePolicy(),
    )

    assert node.state == "failed"
    assert node.result_wire == SETTLED_WIRE
    assert [(seen.state, seen.result_wire) for seen in outcomes] == [("failed", WHOLE_WIRE)]


def test_a_node_whose_persist_fails_holds_the_whole_wire_nowhere(sample_turn):
    whole_wire = _WeaklyReferableWire(WHOLE_WIRE)
    held_wire = weakref.ref(whole_wire)
    node, outcomes = _run_root(
        sample_turn,
        StepResult(outcome="persist", payload=whole_wire),
        settled_result_wire=_keep_key,
        persistence_policy=_RefusingPersistencePolicy(),
    )
    del whole_wire
    outcomes.clear()
    gc.collect()

    assert held_wire() is None
    assert node.error is not None
    printed = "".join(traceback.format_exception(node.error))
    assert 'raise RuntimeError("write refused")' in printed


def test_a_parked_node_keeps_the_whole_wire(sample_turn):
    node, _outcomes = _run_root(
        sample_turn,
        StepResult(outcome="park", payload=WHOLE_WIRE),
        settled_result_wire=_keep_key,
    )

    assert node.state == "parked"
    assert node.result_wire == WHOLE_WIRE


def test_an_analytic_that_names_no_settled_wire_keeps_the_whole(sample_turn):
    node, _outcomes = _run_root(sample_turn, StepResult(outcome="complete", payload=WHOLE_WIRE))

    assert node.result_wire == WHOLE_WIRE


def test_a_settled_result_wire_that_is_not_callable_is_refused():
    registration = replace(inline_compute_registration(SHARED_ID), settled_result_wire=None)

    with pytest.raises(RuntimeError, match="settled_result_wire must be callable"):
        build_compute_registry((registration,))
