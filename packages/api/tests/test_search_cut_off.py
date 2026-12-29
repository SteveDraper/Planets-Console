"""When a row's search counts as cut off, and how long its ladder remembers it."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest
from api.analytics.military_score_inference import policy_ladder_tier_step as tier_step_mod
from api.analytics.military_score_inference.inference_row_runner import run_inference_tier_job
from api.analytics.military_score_inference.inference_stream_orchestration import (
    continue_ladder_state,
    new_ladder_state,
)
from api.analytics.military_score_inference.models import InferenceProblem, InferenceResult
from api.analytics.military_score_inference.policy_ladder_state import PolicyLadderState
from api.analytics.military_score_inference.policy_ladder_tier_finish import (
    close_tier_without_solve,
)
from api.analytics.military_score_inference.search_effort import RowSearchEffort
from api.analytics.military_score_inference.solver import (
    STATUS_MINE_SCORE_RESIDUAL,
    STATUS_NO_EXACT_SOLUTION,
    STATUS_TIME_LIMITED,
)
from api.analytics.military_score_inference.tier_ladder import LadderRebuild, rebuild_tier_ladder
from api.analytics.scores.tier_row_run_registry import new_tier_row_run
from api.exceptions import InferenceSearchInvariantError
from api.models.search_effort_level import SearchEffortLevel

from tests.scores_exports_helpers import inference_target_player_id
from tests.scores_ladder_helpers import SILENT_CALLBACKS, ladder_session


@pytest.fixture
def session(sample_turn):
    return ladder_session(sample_turn, inference_target_player_id(sample_turn))


@dataclass(frozen=True)
class ScriptedSolve:
    """A solve that finds nothing, and the share of its clip it spends."""

    status: str
    clip_share: float


FINISHED = ScriptedSolve(STATUS_NO_EXACT_SOLUTION, clip_share=0.1)
LIMITED = ScriptedSolve(STATUS_TIME_LIMITED, clip_share=0.5)
FINISHED_ON_THE_WHOLE_CLIP = ScriptedSolve(STATUS_NO_EXACT_SOLUTION, clip_share=1.0)


@dataclass
class ScriptedTierSolves:
    """The main and band solve of one tier, in place of CP-SAT."""

    main: ScriptedSolve
    band: ScriptedSolve
    solved: list[ScriptedSolve] = field(default_factory=list)

    def __call__(self, problem: InferenceProblem, **_kwargs: object) -> InferenceResult:
        solve = self.band if problem.military_score_alpha > 0 else self.main
        self.solved.append(solve)
        return InferenceResult(
            status=solve.status,
            solutions=(),
            diagnostics={
                "deterministicTime": solve.clip_share * problem.solve_clip.max_deterministic_time,
                "time_limited": solve.status == STATUS_TIME_LIMITED,
            },
        )


def _run_first_tier(session) -> PolicyLadderState:
    run = new_tier_row_run(session)
    state = run.ladder.ladder_state
    run_inference_tier_job(run, SILENT_CALLBACKS)
    return state


@pytest.mark.parametrize(
    ("main", "band", "is_cut_off"),
    [
        pytest.param(LIMITED, FINISHED, True, id="main-solve"),
        pytest.param(FINISHED, LIMITED, True, id="band-solve"),
        pytest.param(FINISHED_ON_THE_WHOLE_CLIP, FINISHED, True, id="whole-allowance"),
        pytest.param(FINISHED, FINISHED, False, id="finished"),
    ],
)
def test_a_tiers_solves_decide_whether_its_search_was_cut_off(
    session, monkeypatch, main, band, is_cut_off
) -> None:
    solves = ScriptedTierSolves(main, band)
    monkeypatch.setattr(tier_step_mod, "solve_inference_problem", solves)
    monkeypatch.setattr(
        tier_step_mod, "negative_band_upper_bound_is_unreachable", lambda *_args: False
    )

    state = _run_first_tier(session)

    expected_solves = [main] if main is FINISHED_ON_THE_WHOLE_CLIP else [main, band]
    assert solves.solved == expected_solves
    assert state.search_cut_off is is_cut_off
    assert state.time_limited is (main is LIMITED)


def test_a_tier_skipped_for_want_of_allowance_cuts_the_search_off(session) -> None:
    run = new_tier_row_run(session)
    state = run.ladder.ladder_state
    state.search_effort_spent = state.search_effort.row_allowance

    run_inference_tier_job(run, SILENT_CALLBACKS)

    [diagnostics] = state.step_diagnostics
    assert diagnostics["skipped"]
    assert state.search_cut_off


# --- How long the ladder remembers it ---


def test_a_tier_closed_without_a_solve_leaves_the_search_cut_off(session) -> None:
    state = new_ladder_state(session)
    state.time_limited = state.search_cut_off = True

    close_tier_without_solve(
        state,
        problem=None,
        status=STATUS_MINE_SCORE_RESIDUAL,
        diagnostics={},
        stop_reason="closed",
        finish=lambda *, early_stop_reason: None,
    )

    assert not state.time_limited
    assert state.search_cut_off


@pytest.mark.parametrize("is_cut_off", [True, False])
def test_the_next_segment_keeps_what_the_last_one_recorded(session, is_cut_off) -> None:
    previous = new_ladder_state(session)
    previous.search_cut_off = is_cut_off

    assert continue_ladder_state(previous, session).search_cut_off is is_cut_off


def test_a_rebuilt_ladder_starts_with_nothing_cut_off(session) -> None:
    previous = new_tier_row_run(session).ladder
    previous.ladder_state.search_cut_off = True

    rebuilt = rebuild_tier_ladder(
        session, previous, LadderRebuild(user_override=None, scores_epoch=0)
    )

    assert not rebuilt.ladder_state.search_cut_off


# --- The effort a finished row records ---


@pytest.mark.parametrize("is_cut_off", [True, False])
@pytest.mark.parametrize("level", list(SearchEffortLevel))
def test_a_finished_ladder_reports_its_level_and_whether_it_was_cut_off(
    session, level, is_cut_off
) -> None:
    session.search_effort_level = level
    state = new_ladder_state(session)
    state.search_cut_off = is_cut_off

    assert state.row_search_effort() == RowSearchEffort(level, is_cut_off)


def test_a_wall_clock_ladder_has_no_row_search_effort() -> None:
    with pytest.raises(InferenceSearchInvariantError, match="no search effort limits"):
        PolicyLadderState(policy_steps=()).row_search_effort()
