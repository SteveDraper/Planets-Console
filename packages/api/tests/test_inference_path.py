"""Tests for which inference path a scoreboard row takes around accelerated start N."""

from __future__ import annotations

import pytest
from api.analytics.military_score_inference.inference_path import (
    AcceleratedBackfillPath,
    AcceleratedSplitPath,
    NoPriorTurnPath,
    resolve_inference_path,
)
from api.analytics.military_score_inference.inference_stream_rows import build_inference_row_plan
from api.analytics.military_score_inference.inference_target import (
    load_accelerated_backfill_source_for_host_turn,
)
from api.analytics.military_score_inference.search_effort import DEFAULT_SEARCH_EFFORT_LEVEL
from api.concepts.scoreboard_deltas import ScoreboardDeltaSource
from api.models.game import TurnInfo
from api.models.player import Score
from api.serialization.turn import turn_info_from_json
from api_test_support.game_info_test_helpers import (
    accelerated_turn_json,
    host_processed_turn_as,
    load_turn_sample_json,
)

ACCELERATED_TURNS = 3
BACKFILL_TURN = 2


def _pre_host_turn(turn_number: int) -> TurnInfo:
    """Turn ``turn_number`` played during accelerated start: host turn 1, turn-1 rows."""
    return turn_info_from_json(
        accelerated_turn_json(
            load_turn_sample_json(),
            turn_number=turn_number,
            game_turn=1,
            accelerated_turns=ACCELERATED_TURNS,
        )
    )


@pytest.fixture
def host_processed_n(sample_turn) -> TurnInfo:
    turn = host_processed_turn_as(sample_turn, ACCELERATED_TURNS)
    assert turn.settings.acceleratedturns == ACCELERATED_TURNS
    return turn


def _owner_score(turn: TurnInfo) -> Score:
    return next(score for score in turn.scores if score.ownerid != turn.player.id)


def _row_score(turn: TurnInfo, owner_id: int) -> Score:
    return next(score for score in turn.scores if score.ownerid == owner_id)


def test_a_pre_host_n_row_has_no_prior_turn() -> None:
    turn = _pre_host_turn(ACCELERATED_TURNS)

    resolution = resolve_inference_path(_owner_score(turn), turn)

    assert resolution == NoPriorTurnPath()


def test_a_host_processed_n_row_splits(host_processed_n) -> None:
    resolution = resolve_inference_path(_owner_score(host_processed_n), host_processed_n)

    assert isinstance(resolution, AcceleratedSplitPath)
    assert resolution.segments


def test_a_backfill_row_with_a_turn_one_board_backfills_from_a_host_processed_n(
    host_processed_n,
) -> None:
    backfill_turn = _pre_host_turn(BACKFILL_TURN)
    score = _row_score(backfill_turn, _owner_score(host_processed_n).ownerid)

    resolution = resolve_inference_path(
        score,
        backfill_turn,
        load_scoreboard_turn={ACCELERATED_TURNS: host_processed_n}.get,
    )

    assert isinstance(resolution, AcceleratedBackfillPath)
    assert resolution.source.source_turn is host_processed_n
    assert resolution.source.source_turn_number == ACCELERATED_TURNS
    assert resolution.target_segment.host_turn == BACKFILL_TURN - 1
    assert resolution.target_segment in resolution.source.segments


def _backfill_row(host_processed_n) -> tuple[TurnInfo, Score]:
    backfill_turn = _pre_host_turn(BACKFILL_TURN)
    return backfill_turn, _row_score(backfill_turn, _owner_score(host_processed_n).ownerid)


def test_a_backfill_row_observes_its_target_segment_on_its_own_turn(host_processed_n) -> None:
    backfill_turn, score = _backfill_row(host_processed_n)
    resolution = resolve_inference_path(
        score,
        backfill_turn,
        load_scoreboard_turn={ACCELERATED_TURNS: host_processed_n}.get,
    )
    assert isinstance(resolution, AcceleratedBackfillPath)

    observation = resolution.row_observation(score, backfill_turn)

    segment = resolution.target_segment
    assert observation.turn == BACKFILL_TURN
    assert observation.player_id == score.ownerid
    assert observation.military_delta_2x == segment.military_delta_2x
    assert observation.warship_delta == segment.warship_delta
    assert observation.freighter_delta == segment.freighter_delta
    assert observation.priority_point_delta == segment.priority_point_delta
    assert observation.scoreboard_delta_source is ScoreboardDeltaSource.ACCELERATED_SEGMENT


def test_a_streaming_backfill_row_plan_solves_the_resolved_source_without_reloading(
    host_processed_n,
) -> None:
    backfill_turn, score = _backfill_row(host_processed_n)
    loaded_turns: list[int] = []

    def load_scoreboard_turn(turn_number: int) -> TurnInfo | None:
        loaded_turns.append(turn_number)
        return {ACCELERATED_TURNS: host_processed_n}.get(turn_number)

    plan = build_inference_row_plan(
        score=score,
        turn=backfill_turn,
        player_id=score.ownerid,
        game_id=1,
        perspective=host_processed_n.player.id,
        load_scoreboard_turn=load_scoreboard_turn,
        search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
    )

    assert loaded_turns == [ACCELERATED_TURNS]
    orchestration = plan.orchestration
    assert orchestration is not None
    assert isinstance(orchestration.path, AcceleratedBackfillPath)
    assert orchestration.solve_turn is host_processed_n
    assert plan.session.observation == orchestration.path.row_observation(score, backfill_turn)
    assert plan.session.observation.turn == BACKFILL_TURN
    assert (
        plan.session.observation.military_delta_2x
        == orchestration.path.target_segment.military_delta_2x
    )


def test_a_backfill_row_reading_a_pre_host_n_has_no_prior_turn() -> None:
    pre_host_n = _pre_host_turn(ACCELERATED_TURNS)
    backfill_turn = _pre_host_turn(BACKFILL_TURN)
    score = _owner_score(backfill_turn)
    load_scoreboard_turn = {ACCELERATED_TURNS: pre_host_n}.get

    source = load_accelerated_backfill_source_for_host_turn(
        score,
        backfill_turn,
        host_turn=BACKFILL_TURN - 1,
        load_scoreboard_turn=load_scoreboard_turn,
    )
    resolution = resolve_inference_path(
        score, backfill_turn, load_scoreboard_turn=load_scoreboard_turn
    )

    assert source is None
    assert resolution == NoPriorTurnPath()
