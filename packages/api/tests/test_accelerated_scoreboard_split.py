"""Tests for the first reliable accelerated row's split into inference segments."""

from dataclasses import replace

import pytest
from api.concepts.accelerated_scoreboard import (
    HOMEBASE_STARTING_FREIGHTERS,
    cumulative_military_delta_2x,
    starting_scoreboard_snapshot,
)
from api.concepts.accelerated_scoreboard_split import (
    ACCEL_WINDOW_SEGMENT_ID,
    REPORTED_HOST_TURN_SEGMENT_ID,
    FirstReliableRowChangesUnknownError,
    accelerated_inference_segments,
    accelerated_window_military_delta_2x,
    first_reliable_row_changes,
    first_reliable_row_deltas,
    infer_accelerated_window_ship_builds,
    synthetic_scoreboard_before_reported_deltas,
)
from api.models.player import ScoreChangeSource

from tests.inference_corpus.fixtures import load_turn_fixture

FIRST_RELIABLE_TURN_PATH = "628580/1/turns/3.json"


def _first_reliable_row(player_id: int):
    turn = load_turn_fixture(FIRST_RELIABLE_TURN_PATH)
    return turn, next(s for s in turn.scores if s.ownerid == player_id)


def test_turn3_scoreboard_infers_accel_freighter_and_host2_warship():
    """Freighters 2 (+0) and Military 1 (+1) on first reliable turn (N=3)."""
    turn, score = _first_reliable_row(1)
    builds = infer_accelerated_window_ship_builds(score, turn)
    assert builds is not None
    assert score.freighters == 2
    assert score.freighterchange == 0
    assert score.capitalships == 1
    assert score.shipchange == 1
    assert builds.turn_one_baseline.freighters == HOMEBASE_STARTING_FREIGHTERS
    assert builds.inferred_prior_to_reported_host_turn.freighters == 2
    assert builds.inferred_prior_to_reported_host_turn.capitalships == 0
    assert builds.freighters_built_before_reported_host_turn == 1
    assert builds.warships_built_before_reported_host_turn == 0
    assert builds.freighters_built_on_reported_host_turn == 0
    assert builds.warships_built_on_reported_host_turn == 1


def test_synthetic_prior_from_turn3_matches_subtracted_totals():
    turn, score = _first_reliable_row(1)
    snapshot = synthetic_scoreboard_before_reported_deltas(
        score, first_reliable_row_changes(score, turn)
    )
    assert snapshot.militaryscore == 6440 - 4275
    assert snapshot.capitalships == 0


def test_accelerated_window_residual_matches_cumulative_minus_reported_delta():
    turn, score = _first_reliable_row(1)
    baseline = starting_scoreboard_snapshot(turn.settings)
    cumulative_2x = cumulative_military_delta_2x(score, turn.settings)
    reported = first_reliable_row_deltas(score, turn)
    reported_2x = 2 * score.militarychange
    assert reported.military_delta_2x == reported_2x
    assert cumulative_2x == 2 * (score.militaryscore - baseline.militaryscore)
    assert (
        accelerated_window_military_delta_2x(score, turn.settings, reported)
        == cumulative_2x - reported_2x
    )
    segments = accelerated_inference_segments(score, turn)
    assert segments is not None
    assert segments[-1].segment_id == REPORTED_HOST_TURN_SEGMENT_ID
    assert segments[-1].military_delta_2x == reported_2x
    assert segments[0].segment_id == ACCEL_WINDOW_SEGMENT_ID
    assert segments[0].military_delta_2x == cumulative_2x - reported_2x
    assert segments[0].military_delta_2x == 110
    assert segments[0].freighter_delta == 1


def test_synthetic_prior_carries_prior_planet_count():
    turn, score = _first_reliable_row(1)
    score = replace(score, planets=5, planetchange=2)
    assert (
        synthetic_scoreboard_before_reported_deltas(
            score, first_reliable_row_changes(score, turn)
        ).planets
        == 3
    )


def test_p2_turn3_accel_segment_includes_freighter_only_window():
    turn, score = _first_reliable_row(2)
    segments = accelerated_inference_segments(score, turn)
    assert segments is not None
    assert segments[0].segment_id == ACCEL_WINDOW_SEGMENT_ID
    assert segments[0].military_delta_2x == 0
    assert segments[0].freighter_delta == 1
    assert segments[-1].freighter_delta == 1


def test_split_is_not_defined_off_the_first_reliable_turn():
    turn, score = _first_reliable_row(1)
    later = replace(turn, settings=replace(turn.settings, turn=4))
    score = replace(score, turn=4)
    assert accelerated_inference_segments(score, later) is None
    assert infer_accelerated_window_ship_builds(score, later) is None


@pytest.mark.parametrize("source", [ScoreChangeSource.UNKNOWN, ScoreChangeSource.JOINED])
def test_unknown_changes_on_the_first_reliable_row_raise(source):
    turn, score = _first_reliable_row(1)
    score = replace(score, change_source=source)
    with pytest.raises(FirstReliableRowChangesUnknownError, match="Player 1"):
        accelerated_inference_segments(score, turn)
    with pytest.raises(FirstReliableRowChangesUnknownError):
        infer_accelerated_window_ship_builds(score, turn)
    with pytest.raises(FirstReliableRowChangesUnknownError):
        first_reliable_row_deltas(score, turn)
