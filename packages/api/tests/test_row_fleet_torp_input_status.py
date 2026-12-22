"""A row that ran its search reports its own prior fleet's torpedo status, however it ended."""

from __future__ import annotations

import pytest
from api.analytics.military_score_inference import (
    analytic,
    inference_accelerated,
    inference_row_runner,
)
from api.analytics.military_score_inference.actions import (
    ActionCatalog,
    build_inference_problem,
)
from api.analytics.military_score_inference.inference_api_payload import STATUS_SOLVER_ERROR
from api.analytics.military_score_inference.inference_row_runner import (
    InferenceTierJobCallbacks,
    TierJobContinue,
    TierJobRowComplete,
    run_inference_tier_job,
)
from api.analytics.military_score_inference.inference_stream_orchestration import (
    InferenceStreamOrchestration,
)
from api.analytics.military_score_inference.inference_stream_session import (
    InferenceRowStreamSession,
)
from api.analytics.military_score_inference.models import InferenceResult, InferenceSolution
from api.analytics.military_score_inference.prior_turn_fleet_resolution import (
    PriorTurnFleetTorpResolution,
)
from api.analytics.military_score_inference.row_run import RowRun
from api.analytics.military_score_inference.solver import STATUS_EXACT, STATUS_STOPPED
from api.analytics.scores.tier_row_run_registry import new_tier_row_run
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.transport.inference_stream_wire import (
    inference_api_payload_to_wire_complete,
    row_complete_to_complete_wire_event,
)

from tests.accelerated_segment_helpers import (
    ROW_WHILE_ANOTHER_SEGMENT_SOLVES,
    ROW_WHILE_ITS_OWN_SEGMENT_SOLVES,
    accelerated_split_orchestration,
    orchestration_at_segment,
    window_backfill_orchestration,
)
from tests.inference_observation_helpers import reported_row_observation
from tests.scores_exports_helpers import ADMIT_EVERY_WRITE

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")

_GAME_ID = 628580
_PERSPECTIVE = 1
_SOLUTION = InferenceSolution(objective_value=12, actions=())
_WINDOW_PRIOR_FLEET = PriorTurnFleetTorpResolution(overlay=None, input_status="applied")

ACCELERATED_ROWS = pytest.mark.parametrize(
    ("build_orchestration", "input_status"),
    [
        pytest.param(accelerated_split_orchestration, "not_applicable", id="split"),
        pytest.param(window_backfill_orchestration, "pending", id="backfill"),
    ],
)


def _row_run(
    sample_turn, input_status, orchestration: InferenceStreamOrchestration | None = None
) -> RowRun:
    score = sample_turn.scores[0]
    session = InferenceRowStreamSession(
        player_id=score.ownerid,
        observation=reported_row_observation(score, sample_turn),
        turn=sample_turn,
        game_id=_GAME_ID,
        perspective=_PERSPECTIVE,
        turn_number=sample_turn.settings.turn,
        prior_fleet=PriorTurnFleetTorpResolution(overlay=None, input_status=input_status),
    )
    return new_tier_row_run(session, orchestration=orchestration)


def _finish_each_ladder(monkeypatch, solutions: tuple[InferenceSolution, ...] = ()) -> None:
    """Every tier step finishes its ladder holding ``solutions``."""

    def finish_ladder(state, observation, _turn, **_kwargs) -> None:
        state.catalog = ActionCatalog((), (), {})
        state.problem = build_inference_problem(observation, state.catalog)
        state.merged_solutions = list(solutions)
        state.ladder_complete = True

    monkeypatch.setattr(inference_row_runner, "run_policy_ladder_tier_step", finish_ladder)


def _complete_event(run: RowRun, persistence: InferenceRowPersistenceService) -> dict[str, object]:
    """Run the row to its terminal; the row stored from it has the same status."""
    callbacks = InferenceTierJobCallbacks(
        emit_tier_started_progress=lambda: None,
        emit_progress=lambda: None,
        emit_held_solutions=lambda: None,
    )
    outcome = run_inference_tier_job(run, callbacks)
    while isinstance(outcome, TierJobContinue):
        outcome = run_inference_tier_job(run, callbacks)
    assert isinstance(outcome, TierJobRowComplete)
    complete = row_complete_to_complete_wire_event(outcome.row_complete)

    session = run.session
    persistence.persist_row_complete_guarded(
        outcome.row_complete,
        guard=ADMIT_EVERY_WRITE,
        game_id=session.game_id,
        perspective=session.perspective,
        host_turn=session.turn_number,
        player_id=session.player_id,
        on_walk=False,
    )
    stored = persistence.get_row(
        session.game_id, session.perspective, session.turn_number, session.player_id
    )
    assert stored is not None
    assert stored.fleet_torp_input_status == complete.get("fleetTorpInputStatus")
    return complete


def _assert_reports(complete: dict[str, object], input_status: str) -> None:
    assert complete.get("fleetTorpInputStatus") == input_status
    assert complete["diagnostics"]["fleetTorpInputStatus"] == input_status


@pytest.mark.parametrize("solutions", [(), (_SOLUTION,)], ids=["no-solutions", "one-solution"])
@pytest.mark.parametrize("is_halted", [False, True], ids=["finished", "halted"])
def test_an_ordinary_row_reports_its_status(
    sample_turn, persistence, monkeypatch, is_halted, solutions
) -> None:
    run = _row_run(sample_turn, "applied")
    _finish_each_ladder(monkeypatch, solutions)
    if is_halted:
        run.ladder.ladder_state.merged_solutions = list(solutions)
        run.ladder.ladder_state.catalog = ActionCatalog((), (), {})
        run.session.cancel_token.cancel()

    complete = _complete_event(run, persistence)

    assert (complete["status"] == STATUS_STOPPED) is is_halted
    assert complete["solutionCount"] == len(solutions)
    _assert_reports(complete, "applied")


@ACCELERATED_ROWS
def test_a_finished_accelerated_row_reports_its_own_status_in_batch_and_stream(
    sample_turn, persistence, monkeypatch, build_orchestration, input_status
) -> None:
    """The window's stand-in fleet reads as applied; the row's own prior fleet does not."""
    for solving_module in (inference_row_runner, inference_accelerated):
        monkeypatch.setattr(
            solving_module, "prior_fleet_for_segment", lambda *_args, **_kwargs: _WINDOW_PRIOR_FLEET
        )
    _finish_each_ladder(monkeypatch)
    score = sample_turn.scores[0]
    orchestration = build_orchestration(sample_turn, score)
    run = _row_run(sample_turn, input_status, orchestration)

    _assert_reports(_complete_event(run, persistence), input_status)

    monkeypatch.setattr(
        inference_accelerated,
        "solve_with_policy_ladder",
        lambda *_args, **_kwargs: (
            InferenceResult(status=STATUS_EXACT, solutions=(), diagnostics={}),
            None,
            None,
            [],
            [],
        ),
    )
    batch = analytic._run_accelerated_inference(
        score, sample_turn, orchestration.path, prior_fleet=run.session.prior_fleet
    )
    _assert_reports(inference_api_payload_to_wire_complete(batch.payload), input_status)


@pytest.mark.parametrize(
    ("build_orchestration", "segment_index"),
    ROW_WHILE_ITS_OWN_SEGMENT_SOLVES + ROW_WHILE_ANOTHER_SEGMENT_SOLVES,
)
def test_a_halted_accelerated_row_reports_its_status(
    sample_turn, persistence, build_orchestration, segment_index
) -> None:
    orchestration = orchestration_at_segment(
        build_orchestration, segment_index, sample_turn, sample_turn.scores[0]
    )
    run = _row_run(sample_turn, "not_applicable", orchestration)
    run.session.cancel_token.cancel()

    complete = _complete_event(run, persistence)

    assert complete["status"] == STATUS_STOPPED
    _assert_reports(complete, "not_applicable")


def test_a_batch_row_whose_solver_failed_reports_its_status(sample_turn) -> None:
    def fail():
        raise RuntimeError("solver failed")

    failed = analytic._run_solver_inference_path(
        fail,
        sample_turn,
        reported_row_observation(sample_turn.scores[0], sample_turn),
        catalog=None,
        prior_fleet=PriorTurnFleetTorpResolution(overlay=None, input_status="applied"),
    )

    assert failed.payload["status"] == STATUS_SOLVER_ERROR
    _assert_reports(inference_api_payload_to_wire_complete(failed.payload), "applied")
