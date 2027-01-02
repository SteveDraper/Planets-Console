"""A failed scores re-admit whose node ``submit`` registered still finishes its row.

The reschedule's ``submit`` raises as its root plan closes, after the plan
registered the scores node and its dispatch pass ran. The row shows the
re-admit error, recorded ``SOFT_PROVISIONAL``, and the orphan node's outcome
then repaints it: a payload upgrades the row in either order of the node's
ladder claim and the failed run's release; an empty completion paints the
admission wire when admission can paint, and otherwise leaves the error. A
cancel sealed before the soft transition keeps the row silent.
"""

from __future__ import annotations

import enum
from collections.abc import Callable
from dataclasses import dataclass

import pytest
from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
from api.analytics.military_score_inference.inference_stream_rows import ImmediateRowAdmission
from api.analytics.military_score_inference.inference_table_stream_controller import (
    InferenceTableStreamController,
)
from api.analytics.military_score_inference.inference_table_stream_registry import (
    reset_inference_table_stream_registry_for_tests,
)
from api.analytics.scores.tier_row_run_registry import (
    get_row_run,
    retained_row_run_ids_for_tests,
)
from api.compute.orchestrator import ComputeOrchestrator
from api.compute.pools import reset_compute_worker_pool_for_tests
from api.compute.runtime import get_compute_orchestrator, reset_orchestrators_for_tests
from api.compute.scope import ComputeScope
from api.models.search_effort_level import DEFAULT_SEARCH_EFFORT_LEVEL
from api.streaming.table_stream import stream_drain
from api.streaming.table_stream.row_stream_resolution import RowStreamResolutionState
from api.streaming.table_stream.row_stream_resolution_registry import get_stream_resolution

from tests.scores_exports_helpers import minimal_stream_query_context
from tests.scores_held_worker_helpers import (
    hold_first_ladder_claim,
    patch_tier_step_that_completes_the_ladder,
)
from tests.scores_row_lifecycle_test_helpers import (
    _patch_scores_dag_without_fleet_deps,
    _wait_until,
    stream_scope,
)
from tests.scores_tier_cross_binding_test_helpers import _outcome_snapshot
from tests.table_stream_test_helpers import end_stream_inline
from tests.worker_gate import WorkerGate

pytestmark = [
    pytest.mark.allows_contained_callback_errors,
    pytest.mark.usefixtures("no_scores_row_runs"),
]


class _RootPlanCloseError(RuntimeError):
    pass


_CLOSE_ERROR = _RootPlanCloseError("scores root plan close failed")
_ADMISSION_COMPLETE = {"type": "complete", "status": "noPriorTurn", "summary": "admission"}


def _raise_as_the_next_scores_root_plan_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the next scores submit raise as its root plan closes, after it registered."""
    real_plan_root = ComputeOrchestrator._plan_root
    raised: list[None] = []

    def raise_close_error() -> None:
        raise _CLOSE_ERROR

    def plan_root(self, submission, root_plans):
        planned = real_plan_root(self, submission, root_plans)
        if submission.request.scope.analytic_id == "scores" and not raised:
            raised.append(None)
            root_plans.callback(raise_close_error)
        return planned

    monkeypatch.setattr(ComputeOrchestrator, "_plan_root", plan_root)


@dataclass(frozen=True)
class _FailedRow:
    """A stream row whose re-admit raised after its submit registered the scores node."""

    controller: InferenceTableStreamController
    player_id: int

    @property
    def scheduler(self) -> InferenceRowScheduler:
        return self.controller.scheduler

    @property
    def run_id(self) -> str:
        return self.controller.scheduled_rows[self.player_id].session.run_id

    @property
    def compute_scope(self) -> ComputeScope:
        return ComputeScope(
            analytic_id="scores",
            game_id=self.controller.game_id,
            perspective=self.controller.perspective,
            turn=self.controller.scope.turn_number,
            player_id=self.player_id,
        )

    def pending_types(self) -> list[object]:
        return [event["type"] for event in self.controller.pending_wire_events]

    def resolution_state(self) -> RowStreamResolutionState:
        resolution = get_stream_resolution(self.run_id)
        assert resolution is not None
        return resolution.state

    def end_stream(self) -> None:
        end_stream_inline(self.scheduler, self.controller.scope, self.controller.stream_token)
        _wait_until(lambda: not retained_row_run_ids_for_tests())


def _fail_readmit(
    sample_turn,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    make_inference_scheduler,
    *,
    worker_count: int,
    before_release: Callable[[], None] = lambda: None,
) -> _FailedRow:
    """Attach a one-row stream and fail the row's re-admit as its root plan closes."""
    reset_inference_table_stream_registry_for_tests()
    reset_orchestrators_for_tests()
    reset_compute_worker_pool_for_tests(worker_count=worker_count)
    _patch_scores_dag_without_fleet_deps(monkeypatch)
    scheduler = make_inference_scheduler()
    player_id = sample_turn.scores[0].ownerid
    scope = stream_scope(sample_turn)
    stream_token = scheduler.begin_scope(scope)

    def cleanup() -> None:
        end_stream_inline(scheduler, scope, stream_token)
        reset_orchestrators_for_tests()
        reset_compute_worker_pool_for_tests(worker_count=1)
        reset_inference_table_stream_registry_for_tests()

    request.addfinalizer(cleanup)
    controller = InferenceTableStreamController(
        scope=scope,
        stream_token=stream_token,
        turn=sample_turn,
        reload_host_turn=lambda: sample_turn,
        player_ids=(player_id,),
        scheduler=scheduler,
        game_id=628580,
        perspective=1,
        query_context=minimal_stream_query_context(sample_turn),
        search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
    )
    controller.attach()
    real_release = controller.release_attempt_run

    def release(run_id: str) -> None:
        before_release()
        real_release(run_id)

    monkeypatch.setattr(controller, "release_attempt_run", release)
    _raise_as_the_next_scores_root_plan_closes(monkeypatch)

    assert controller.reschedule_player(player_id) is True

    failed = _FailedRow(controller=controller, player_id=player_id)
    assert get_compute_orchestrator().nodes.get(failed.compute_scope) is not None
    assert failed.pending_types() == ["no_stored_row", "error"]
    assert controller.pending_wire_events[-1]["runId"] == failed.run_id
    assert stream_drain.is_closed(failed.run_id)
    assert failed.resolution_state() is RowStreamResolutionState.SOFT_PROVISIONAL
    assert failed.run_id not in scheduler._runs
    return failed


class ClaimOrder(enum.Enum):
    """Which comes first: the orphan node's ladder claim, or the failed run's release."""

    CLAIM_FIRST = "claim_first"
    RELEASE_FIRST = "release_first"


@pytest.mark.parametrize("order", list(ClaimOrder))
def test_the_orphan_nodes_row_complete_repaints_the_failed_row(
    order: ClaimOrder,
    sample_turn,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    make_inference_scheduler,
) -> None:
    claim_gate = WorkerGate()
    step_gate = WorkerGate()
    hold_first_ladder_claim(monkeypatch, claim_gate)
    patch_tier_step_that_completes_the_ladder(monkeypatch, step_gate)
    request.addfinalizer(claim_gate.release.set)
    request.addfinalizer(step_gate.release.set)

    def claim_before_release() -> None:
        if order is ClaimOrder.CLAIM_FIRST:
            claim_gate.release.set()
            _wait_until(step_gate.held.is_set)

    failed = _fail_readmit(
        sample_turn,
        monkeypatch,
        request,
        make_inference_scheduler,
        worker_count=1,
        before_release=claim_before_release,
    )
    # A claimed run is stamped, so its release keeps it for the late persist;
    # an unclaimed one is retired, and the claim admits the scope afresh.
    assert (get_row_run(failed.run_id) is not None) is (order is ClaimOrder.CLAIM_FIRST)
    claim_gate.release.set()
    step_gate.release.set()

    _wait_until(lambda: failed.pending_types()[-1] == "complete")
    upgrade = failed.controller.pending_wire_events[-1]
    assert upgrade["runId"] == failed.run_id
    assert upgrade["playerId"] == failed.player_id
    assert upgrade["isComplete"] is True
    assert failed.pending_types() == ["no_stored_row", "error", "complete"]
    assert failed.resolution_state() is RowStreamResolutionState.HARD_TERMINAL
    failed.end_stream()


@pytest.fixture
def failed_row_with_a_waiting_node(
    sample_turn,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    make_inference_scheduler,
) -> _FailedRow:
    """A failed row whose orphan node is registered on a workerless orchestrator."""
    return _fail_readmit(
        sample_turn, monkeypatch, request, make_inference_scheduler, worker_count=0
    )


def _complete_the_node_without_a_payload(failed: _FailedRow) -> None:
    """Finish the orphan node as an empty completion (a peer persisted the row) does."""
    node = get_compute_orchestrator().nodes[failed.compute_scope]
    node.state = "complete"
    node.result_wire = {"exportTree": {"ok": True}}
    failed.scheduler._on_orchestrator_scope_outcome(
        _outcome_snapshot(
            failed.compute_scope,
            state="complete",
            result_wire=node.result_wire,
            execution_generation=node.execution_generation,
        )
    )


def _admission_can_paint(failed: _FailedRow, monkeypatch: pytest.MonkeyPatch) -> None:
    admission = ImmediateRowAdmission(
        events=({**_ADMISSION_COMPLETE, "playerId": failed.player_id},)
    )
    monkeypatch.setattr(
        failed.controller, "resolve_row_admission", lambda _player_id, **_kwargs: admission
    )


def test_an_empty_completion_paints_the_admission_wire_over_the_error(
    failed_row_with_a_waiting_node: _FailedRow, monkeypatch: pytest.MonkeyPatch
) -> None:
    failed = failed_row_with_a_waiting_node
    _admission_can_paint(failed, monkeypatch)

    _complete_the_node_without_a_payload(failed)

    assert failed.pending_types() == ["no_stored_row", "error", "complete"]
    assert failed.controller.pending_wire_events[-1]["runId"] == failed.run_id
    assert failed.resolution_state() is RowStreamResolutionState.SOFT_PROVISIONAL
    failed.end_stream()


def test_a_second_empty_completion_paints_the_admission_wire_again(
    failed_row_with_a_waiting_node: _FailedRow, monkeypatch: pytest.MonkeyPatch
) -> None:
    failed = failed_row_with_a_waiting_node
    _admission_can_paint(failed, monkeypatch)

    _complete_the_node_without_a_payload(failed)
    _complete_the_node_without_a_payload(failed)

    assert failed.pending_types() == ["no_stored_row", "error", "complete", "complete"]
    assert failed.resolution_state() is RowStreamResolutionState.SOFT_PROVISIONAL
    failed.end_stream()


def test_an_empty_completion_admission_cannot_paint_leaves_the_error(
    failed_row_with_a_waiting_node: _FailedRow,
) -> None:
    failed = failed_row_with_a_waiting_node

    _complete_the_node_without_a_payload(failed)

    assert failed.pending_types() == ["no_stored_row", "error"]
    assert failed.resolution_state() is RowStreamResolutionState.SOFT_PROVISIONAL
    failed.end_stream()


def test_a_cancel_sealed_before_the_empty_completion_keeps_the_row_silent(
    failed_row_with_a_waiting_node: _FailedRow, monkeypatch: pytest.MonkeyPatch
) -> None:
    failed = failed_row_with_a_waiting_node
    _admission_can_paint(failed, monkeypatch)
    stream_drain.seal_canceled(failed.run_id)

    _complete_the_node_without_a_payload(failed)

    assert failed.pending_types() == ["no_stored_row", "error"]
    assert failed.resolution_state() is RowStreamResolutionState.CANCELED
    failed.end_stream()
