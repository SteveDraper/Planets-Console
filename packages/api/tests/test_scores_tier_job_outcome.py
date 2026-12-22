"""The tier job contract: a run always has a ladder, and every terminal status is durable."""

from __future__ import annotations

from types import ModuleType

import pytest
from api.analytics.military_score_inference import (
    inference_api_payload,
    inference_row_runner,
    solver,
    uncharacterized_roster,
)
from api.analytics.military_score_inference.actions import (
    ActionCatalog,
    build_inference_problem,
)
from api.analytics.military_score_inference.durable_turn_evidence import (
    DURABLE_TURN_EVIDENCE_ROW_STATUSES,
)
from api.analytics.military_score_inference.inference_row_runner import (
    InferenceTierJobCallbacks,
    TierJobRowComplete,
    run_inference_tier_job,
)
from api.analytics.military_score_inference.inference_stream_session import (
    InferenceRowStreamSession,
)
from api.analytics.military_score_inference.models import InferenceSolution
from api.analytics.military_score_inference.prior_turn_fleet_resolution import (
    PriorTurnFleetTorpResolution,
)
from api.analytics.military_score_inference.row_run import RowRun
from api.analytics.scores.tier_row_run_registry import new_tier_row_run
from api.transport.inference_stream_wire import row_complete_to_complete_wire_event

from tests.accelerated_segment_helpers import split_orchestration
from tests.inference_observation_helpers import reported_row_observation

# Every module that defines a row status a tier terminal can carry.
_ROW_STATUS_MODULES: tuple[ModuleType, ...] = (
    solver,
    inference_api_payload,
    uncharacterized_roster,
)


def _row_statuses(module: ModuleType) -> dict[str, str]:
    return {
        name: value
        for name, value in vars(module).items()
        if name.startswith("STATUS_") and isinstance(value, str)
    }


def _session(sample_turn) -> InferenceRowStreamSession:
    score = sample_turn.scores[0]
    return InferenceRowStreamSession(
        player_id=score.ownerid,
        observation=reported_row_observation(score, sample_turn),
        turn=sample_turn,
        game_id=628580,
        perspective=1,
        turn_number=sample_turn.settings.turn,
    )


def test_a_row_run_cannot_be_built_without_a_ladder(sample_turn) -> None:
    with pytest.raises(TypeError):
        RowRun(_session(sample_turn))  # type: ignore[call-arg]


def test_new_tier_row_run_seeds_its_ladder_and_keeps_the_orchestration(sample_turn) -> None:
    session = _session(sample_turn)
    score = sample_turn.scores[0]
    orchestration = split_orchestration(sample_turn, score, ())

    run = new_tier_row_run(session, orchestration=orchestration)

    assert run.session is session
    assert run.ladder.orchestration is orchestration
    assert run.ladder.ladder_state.resolved_mask is session.resolved_mask
    assert run.ladder.ladder_state.ladder_complete is False


@pytest.mark.parametrize("module", _ROW_STATUS_MODULES, ids=lambda module: module.__name__)
def test_every_row_status_a_terminal_can_carry_closes_turn_evidence(module) -> None:
    statuses = _row_statuses(module)
    assert statuses, f"{module.__name__} defines no STATUS_ constants"
    not_durable = {
        name: value
        for name, value in statuses.items()
        if value not in DURABLE_TURN_EVIDENCE_ROW_STATUSES
    }
    assert not_durable == {}


@pytest.mark.parametrize("is_halted", [False, True], ids=["finished", "halted"])
def test_a_row_holding_solutions_reports_its_fleet_torp_input_status(
    sample_turn, monkeypatch, is_halted
) -> None:
    session = _session(sample_turn)
    session.prior_fleet = PriorTurnFleetTorpResolution(overlay=None, input_status="applied")

    def _hold_one_solution(state, observation, _turn, **_kwargs) -> None:
        state.catalog = ActionCatalog((), (), {})
        state.problem = build_inference_problem(observation, state.catalog)
        state.merged_solutions = [InferenceSolution(objective_value=12, actions=())]
        if is_halted:
            session.cancel_token.cancel()
        else:
            state.ladder_complete = True

    monkeypatch.setattr(inference_row_runner, "run_policy_ladder_tier_step", _hold_one_solution)
    outcome = run_inference_tier_job(
        new_tier_row_run(session),
        InferenceTierJobCallbacks(
            emit_tier_started_progress=lambda: None,
            emit_progress=lambda: None,
            emit_held_solutions=lambda: None,
        ),
    )

    assert isinstance(outcome, TierJobRowComplete)
    complete = row_complete_to_complete_wire_event(outcome.row_complete)
    assert (complete["status"] == solver.STATUS_STOPPED) is is_halted
    assert complete["solutionCount"] == 1
    assert complete["fleetTorpInputStatus"] == "applied"
    assert complete["diagnostics"]["fleetTorpInputStatus"] == "applied"
