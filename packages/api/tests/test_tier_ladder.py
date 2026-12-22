"""A tier ladder's segment orchestration and the scores epoch its content is computed for."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.military_score_inference.solver import STATUS_STOPPED
from api.analytics.military_score_inference.tier_ladder import LadderRebuild, rebuild_tier_ladder
from api.analytics.scores.tier_row_run_registry import new_tier_row_run

from tests.accelerated_segment_helpers import (
    ACCELERATED_ROWS,
    REPORTED_SEGMENT_INDEX,
    ROW_WHILE_ANOTHER_SEGMENT_SOLVES,
    ROW_WHILE_ITS_OWN_SEGMENT_SOLVES,
    TWO_SEGMENTS,
    WINDOW_SEGMENT_INDEX,
    accelerated_split_orchestration,
    orchestration_at_segment,
    window_backfill_orchestration,
)
from tests.scores_exports_helpers import inference_solution, inference_target_player_id
from tests.scores_ladder_helpers import ladder_session


def test_the_ladder_a_run_registers_with_was_never_claimed(sample_turn):
    run = new_tier_row_run(ladder_session(sample_turn, inference_target_player_id(sample_turn)))

    assert run.ladder.scores_epoch is None
    assert run.ladder.serves_scores_epoch(0) is False


def test_a_rebuild_records_its_scores_epoch(sample_turn):
    session = ladder_session(sample_turn, inference_target_player_id(sample_turn))
    placeholder = new_tier_row_run(session).ladder

    rebuilt = rebuild_tier_ladder(
        session, placeholder, LadderRebuild(user_override=None, scores_epoch=4)
    )

    assert rebuilt.scores_epoch == 4
    assert rebuilt.serves_scores_epoch(4) is True
    assert rebuilt.serves_scores_epoch(5) is False


def test_a_restarted_orchestration_clears_progress_and_keeps_its_segments(sample_turn):
    orchestration = accelerated_split_orchestration(sample_turn, sample_turn.scores[0])
    orchestration.current_segment_index = 1
    orchestration.segment_solves.append(object())  # type: ignore[arg-type]
    orchestration.resolved_mask = object()  # type: ignore[assignment]

    restarted = orchestration.restarted()

    assert restarted is not orchestration
    assert restarted.current_segment_index == 0
    assert restarted.segment_solves == []
    assert restarted.resolved_mask is None
    assert restarted.segments == orchestration.segments
    assert restarted.path is orchestration.path
    assert orchestration.current_segment_index == 1


# --- What the row holds for the turn it shows ---

LIVE_SOLUTION = inference_solution(objective_value=40)
FINISHED_SOLUTION = inference_solution(objective_value=30)


@pytest.fixture
def live_run(sample_turn):
    """A run whose live ladder holds ``LIVE_SOLUTION``."""
    run = new_tier_row_run(ladder_session(sample_turn, inference_target_player_id(sample_turn)))
    run.ladder.ladder_state.merged_solutions.append(LIVE_SOLUTION)
    return run


@pytest.fixture
def ladder_at_segment(sample_turn, live_run):
    """``live_run``'s ladder solving one segment, each earlier one holding ``FINISHED_SOLUTION``."""

    def ladder(build_orchestration, segment_index):
        orchestration = orchestration_at_segment(
            build_orchestration,
            segment_index,
            sample_turn,
            sample_turn.scores[0],
            finished_solutions=(FINISHED_SOLUTION,),
        )
        return replace(live_run.ladder, orchestration=orchestration)

    return ladder


def test_an_ordinary_row_holds_its_live_ladder_on_the_session_observation(live_run):
    held = live_run.ladder.held_row_solve(live_run.session)

    assert live_run.ladder.is_solving_shown_turn is True
    assert held.result.solutions == (LIVE_SOLUTION,)
    assert held.observation is live_run.session.observation
    assert held.solve_turn is live_run.session.turn
    assert held.segment is None


@pytest.mark.parametrize(("build_orchestration", "segment_index"), ROW_WHILE_ITS_OWN_SEGMENT_SOLVES)
def test_a_row_solving_its_own_segment_holds_its_live_ladder(
    live_run, ladder_at_segment, build_orchestration, segment_index
):
    ladder = ladder_at_segment(build_orchestration, segment_index)

    held = ladder.held_row_solve(live_run.session)

    assert ladder.is_solving_shown_turn is True
    assert held.result.solutions == (LIVE_SOLUTION,)
    assert held.segment == TWO_SEGMENTS[segment_index]
    assert held.observation.military_delta_2x == TWO_SEGMENTS[segment_index].military_delta_2x


@pytest.mark.parametrize(("build_orchestration", "segment_index"), ROW_WHILE_ANOTHER_SEGMENT_SOLVES)
def test_a_ladder_on_another_segment_is_not_solving_the_shown_turn(
    ladder_at_segment, build_orchestration, segment_index
):
    assert ladder_at_segment(build_orchestration, segment_index).is_solving_shown_turn is False


def test_a_split_row_holds_nothing_before_its_own_segment_starts(live_run, ladder_at_segment):
    ladder = ladder_at_segment(accelerated_split_orchestration, WINDOW_SEGMENT_INDEX)

    assert ladder.held_row_solve(live_run.session) is None


@pytest.mark.parametrize("segment_index", [REPORTED_SEGMENT_INDEX, len(TWO_SEGMENTS)])
def test_a_backfill_row_holds_its_finished_window_once_it_is_done(
    live_run, ladder_at_segment, segment_index
):
    held = ladder_at_segment(window_backfill_orchestration, segment_index).held_row_solve(
        live_run.session
    )

    assert held.result.solutions == (FINISHED_SOLUTION,)
    assert held.segment == TWO_SEGMENTS[WINDOW_SEGMENT_INDEX]
    assert held.observation.military_delta_2x == held.segment.military_delta_2x


def test_a_ladder_read_before_its_segment_ended_never_passes_for_the_next_segment(
    live_run, ladder_at_segment
):
    """The orchestration moves on before the next segment's ladder is installed."""
    window_ladder = ladder_at_segment(accelerated_split_orchestration, WINDOW_SEGMENT_INDEX)
    window_ladder.orchestration.current_segment_index = REPORTED_SEGMENT_INDEX

    assert window_ladder.held_row_solve(live_run.session) is None


# --- Whether the row's search has stopped ---


def test_a_time_limit_stops_an_ordinary_row(live_run):
    assert live_run.ladder.is_stopped is False

    live_run.ladder.ladder_state.time_limited = True

    assert live_run.ladder.is_stopped is True


def test_a_cancel_stops_an_ordinary_row_without_a_time_limit(live_run):
    live_run.ladder.ladder_state.cancelled = True

    assert live_run.ladder.is_stopped is True


def test_a_time_limited_window_read_after_it_was_recorded_does_not_stop_the_row(
    live_run, ladder_at_segment
):
    """The orchestration moves on before the next segment's ladder is installed."""
    live_run.ladder.ladder_state.time_limited = True
    window_ladder = ladder_at_segment(accelerated_split_orchestration, WINDOW_SEGMENT_INDEX)
    window_ladder.orchestration.current_segment_index = REPORTED_SEGMENT_INDEX

    assert window_ladder.is_stopped is False


@pytest.mark.parametrize("build_orchestration", ACCELERATED_ROWS)
@pytest.mark.parametrize("segment_index", [WINDOW_SEGMENT_INDEX, REPORTED_SEGMENT_INDEX])
@pytest.mark.parametrize(
    "stopped_state",
    [
        pytest.param({"last_status": STATUS_STOPPED}, id="solve-stopped"),
        pytest.param({"cancelled": True}, id="cancelled"),
        pytest.param({"time_limited": True, "cancelled": True}, id="cancelled-after-time-limit"),
    ],
)
def test_a_cancelled_row_is_stopped_on_any_segment(
    live_run, ladder_at_segment, build_orchestration, segment_index, stopped_state
):
    for name, value in stopped_state.items():
        setattr(live_run.ladder.ladder_state, name, value)

    assert ladder_at_segment(build_orchestration, segment_index).is_stopped is True
