"""A scores run cancelled while the submit that started it has not returned.

A real scores stream on the production DAG. The row's queued work runs inside its own
submit, as it does when a worker picks a step up before the submit returns, and the row
is rescheduled there. The replacement run must solve and save the row.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator

import pytest
from api.analytics.scores import compute_orchestration
from api.compute.errors import ComputeScopeAbortedError
from api.compute.orchestrator_state import ComputeNodeRun

from tests.production_dag_harness import (
    STREAM_TURN,
    WAIT_SECONDS,
    ProductionDag,
    build_production_dag,
)
from tests.turn_stored_harness_helpers import GAME_ID, PERSPECTIVE


@pytest.fixture
def dag(sample_turn, monkeypatch) -> Iterator[ProductionDag]:
    yield from build_production_dag(sample_turn, monkeypatch)


def _open_stream_acting_inside_the_first_submit(
    dag: ProductionDag, monkeypatch, act: Callable[[], None]
) -> None:
    """Open the stream; the row's first submit calls ``act`` before it returns."""
    scope = dag.scope("scores", STREAM_TURN)
    submit = dag.orchestrator.submit
    is_first_submit = True
    has_first_submit_returned = threading.Event()

    def submit_then_act(request):
        nonlocal is_first_submit
        handle = submit(request)
        if request.scope == scope and is_first_submit:
            is_first_submit = False
            act()
            has_first_submit_returned.set()
        return handle

    monkeypatch.setattr(dag.orchestrator, "submit", submit_then_act)
    dag.open_stream()
    assert has_first_submit_returned.wait(WAIT_SECONDS)


def _assert_the_replacement_solves_and_saves(dag: ProductionDag, replaced_run_id: str) -> None:
    dag.run_recorded()
    assert dag.bound_run_id() != replaced_run_id
    dag.end_stream_once_its_row_is_read()
    (terminal,) = dag.stream.terminals_after(0)
    assert terminal["type"] == "complete"
    assert terminal["status"] != "stopped"
    stored = dag.scores_rows.get_row(GAME_ID, PERSPECTIVE, STREAM_TURN, dag.player_id)
    assert stored is not None
    assert stored.status == terminal["status"]


def test_a_cancel_during_the_solve_aborts_its_node_before_the_submit_returns(dag, monkeypatch):
    scope = dag.scope("scores", STREAM_TURN)
    solve = compute_orchestration.run_inference_tier_job
    cancelled: list[tuple[str, ComputeNodeRun]] = []

    def reschedule_during_the_first_row_solve(run, callbacks):
        if not cancelled and run.run_id == dag.bound_run_id():
            cancelled.append((run.run_id, dag.orchestrator.nodes[scope]))
            dag.controller.reschedule_player(dag.player_id)
        return solve(run, callbacks)

    monkeypatch.setattr(
        compute_orchestration, "run_inference_tier_job", reschedule_during_the_first_row_solve
    )

    _open_stream_acting_inside_the_first_submit(dag, monkeypatch, dag.run_recorded)

    ((cancelled_run_id, cancelled_node),) = cancelled
    assert isinstance(cancelled_node.error, ComputeScopeAbortedError)
    _assert_the_replacement_solves_and_saves(dag, cancelled_run_id)


def test_a_cancel_before_any_solve_lets_the_replacement_claim_the_node(dag, monkeypatch):
    replaced_run_ids: list[str] = []

    def reschedule() -> None:
        replaced_run_ids.append(dag.bound_run_id())
        dag.controller.reschedule_player(dag.player_id)

    _open_stream_acting_inside_the_first_submit(dag, monkeypatch, reschedule)

    (replaced_run_id,) = replaced_run_ids
    _assert_the_replacement_solves_and_saves(dag, replaced_run_id)
