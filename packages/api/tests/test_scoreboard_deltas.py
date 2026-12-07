"""Tests for the scoreboard change-column reader and decode-time normalization."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from api.concepts.accelerated_scoreboard import starting_scoreboard_snapshot
from api.concepts.scoreboard_deltas import (
    ScoreboardRowChanges,
    board_normalizes,
    board_omits_change_columns,
    normalize_scoreboard,
    scoreboard_row_changes,
)
from api.exceptions import CoreAPIError
from api.models.game import TurnInfo
from api.models.player import Score, ScoreChangeSource
from api.serialization.turn import turn_info_from_json

from tests.fixtures.military_score_inference import turn_with_scoreboard

FIXTURE_691384 = Path(__file__).resolve().parent / "fixtures" / "scoreboard_691384"


def _row(template: Score, *, ownerid: int, turn: int, **fields) -> Score:
    """A score row with all six change columns at zero, then ``fields`` applied."""
    zeroed_columns = {
        "shipchange": 0,
        "freighterchange": 0,
        "planetchange": 0,
        "starbasechange": 0,
        "militarychange": 0,
        "prioritypointchange": 0,
    }
    return replace(
        template,
        ownerid=ownerid,
        turn=turn,
        change_source=ScoreChangeSource.REPORTED,
        **{**zeroed_columns, **fields},
    )


def _board(sample_turn: TurnInfo, turn_number: int, rows: list[Score], accelerated: int = 0):
    return turn_with_scoreboard(
        sample_turn, turn_number=turn_number, acceleratedturns=accelerated, scores=rows
    )


def _baseline_fields(sample_turn: TurnInfo) -> dict[str, int]:
    """Starting totals on a board built by ``_board`` (homeworld has a starbase)."""
    baseline = starting_scoreboard_snapshot(
        replace(sample_turn.settings, homeworldhasstarbase=True)
    )
    return {
        "capitalships": baseline.capitalships,
        "freighters": baseline.freighters,
        "planets": baseline.planets,
        "starbases": baseline.starbases,
        "militaryscore": baseline.militaryscore,
    }


def _no_prior_load() -> TurnInfo:
    raise AssertionError("the prior turn must not be loaded")


def _by_owner(turn: TurnInfo) -> dict[int, Score]:
    return {score.ownerid: score for score in turn.scores}


# --- scoreboard_row_changes -------------------------------------------------


@pytest.mark.parametrize(
    "source", [ScoreChangeSource.REPORTED, ScoreChangeSource.PRIOR_ROW_TOTAL_DIFF]
)
def test_row_changes_returns_the_six_columns_as_stored(sample_turn, source) -> None:
    score = replace(
        sample_turn.scores[0],
        shipchange=1,
        freighterchange=-2,
        planetchange=3,
        starbasechange=-4,
        militarychange=500,
        prioritypointchange=6,
        change_source=source,
    )
    assert scoreboard_row_changes(score) == ScoreboardRowChanges(
        ships=1, freighters=-2, planets=3, starbases=-4, military=500, priority_points=6
    )


@pytest.mark.parametrize("source", [ScoreChangeSource.UNKNOWN, ScoreChangeSource.JOINED])
def test_row_changes_is_none_when_columns_are_not_known(sample_turn, source) -> None:
    score = replace(sample_turn.scores[0], change_source=source)
    assert scoreboard_row_changes(score) is None


# --- board_omits_change_columns ---------------------------------------------


def test_all_zero_board_omits_change_columns(sample_turn) -> None:
    template = sample_turn.scores[0]
    turn = _board(
        sample_turn, 5, [_row(template, ownerid=1, turn=5), _row(template, ownerid=2, turn=5)]
    )
    assert board_omits_change_columns(turn) is True


def test_idle_rows_on_a_populated_board_do_not_make_it_omitting(sample_turn) -> None:
    template = sample_turn.scores[0]
    idle = _row(template, ownerid=1, turn=5)
    active = _row(template, ownerid=2, turn=5, starbasechange=1)
    assert board_omits_change_columns(_board(sample_turn, 5, [idle, active])) is False


def test_board_with_no_current_rows_does_not_omit(sample_turn) -> None:
    pre_host = _board(sample_turn, 4, [_row(sample_turn.scores[0], ownerid=1, turn=1)], 4)
    assert board_omits_change_columns(pre_host) is False


# --- board_normalizes -------------------------------------------------------


@pytest.mark.parametrize(
    ("turn_number", "accelerated", "expected"),
    [
        (1, 0, False),  # turn 1
        (2, 0, False),  # non-accelerated opening reveal
        (3, 0, True),
        (2, 3, False),  # unreliable accelerated turn
        (3, 3, False),  # first reliable turn N starts its chain
        (4, 3, True),
    ],
)
def test_board_normalizes_by_turn(sample_turn, turn_number, accelerated, expected) -> None:
    row = _row(sample_turn.scores[0], ownerid=1, turn=turn_number)
    turn = _board(sample_turn, turn_number, [row], accelerated)
    assert board_normalizes(turn) is expected


def test_pre_host_board_does_not_normalize(sample_turn) -> None:
    pre_host = _board(sample_turn, 4, [_row(sample_turn.scores[0], ownerid=1, turn=1)], 4)
    assert board_normalizes(pre_host) is False


# --- normalize_scoreboard ---------------------------------------------------


def test_populated_board_is_returned_unchanged_without_loading_prior(sample_turn) -> None:
    row = _row(sample_turn.scores[0], ownerid=1, turn=5, shipchange=1)
    turn = _board(sample_turn, 5, [row])
    assert normalize_scoreboard(turn, _no_prior_load) is turn


def test_board_that_does_not_normalize_is_returned_unchanged(sample_turn) -> None:
    turn = _board(sample_turn, 2, [_row(sample_turn.scores[0], ownerid=1, turn=2)])
    assert normalize_scoreboard(turn, _no_prior_load) is turn


def test_omitting_board_takes_the_totals_difference_from_the_prior_row(sample_turn) -> None:
    template = sample_turn.scores[0]
    prior = _board(
        sample_turn,
        4,
        [
            _row(
                template,
                ownerid=1,
                turn=4,
                capitalships=3,
                freighters=2,
                planets=5,
                starbases=1,
                militaryscore=4000,
                prioritypoints=10,
            )
        ],
    )
    turn = _board(
        sample_turn,
        5,
        [
            _row(
                template,
                ownerid=1,
                turn=5,
                capitalships=4,
                freighters=1,
                planets=7,
                starbases=2,
                militaryscore=5500,
                prioritypoints=12,
            )
        ],
    )

    normalized = normalize_scoreboard(turn, lambda: prior).scores[0]

    assert normalized.change_source is ScoreChangeSource.PRIOR_ROW_TOTAL_DIFF
    assert scoreboard_row_changes(normalized) == ScoreboardRowChanges(
        ships=1, freighters=-1, planets=2, starbases=1, military=1500, priority_points=2
    )


def test_missing_prior_turn_marks_every_row_unknown(sample_turn) -> None:
    template = sample_turn.scores[0]
    turn = _board(
        sample_turn, 5, [_row(template, ownerid=1, turn=5), _row(template, ownerid=2, turn=5)]
    )

    normalized = normalize_scoreboard(turn, lambda: None)

    assert [score.change_source for score in normalized.scores] == [ScoreChangeSource.UNKNOWN] * 2
    assert [scoreboard_row_changes(score) for score in normalized.scores] == [None, None]
    assert [score.shipchange for score in normalized.scores] == [0, 0]


def test_absent_owner_at_baseline_is_a_late_joiner(sample_turn) -> None:
    template = sample_turn.scores[0]
    prior = _board(sample_turn, 4, [_row(template, ownerid=1, turn=4)])
    joiner = _row(template, ownerid=2, turn=5, prioritypoints=2, **_baseline_fields(sample_turn))
    turn = _board(sample_turn, 5, [_row(template, ownerid=1, turn=5), joiner])

    normalized = _by_owner(normalize_scoreboard(turn, lambda: prior))

    assert normalized[2].change_source is ScoreChangeSource.JOINED
    assert normalized[2].shipchange == 0
    assert scoreboard_row_changes(normalized[2]) is None


def test_absent_owner_off_baseline_is_unknown(sample_turn) -> None:
    template = sample_turn.scores[0]
    prior = _board(sample_turn, 4, [_row(template, ownerid=1, turn=4)])
    replacement_fields = {**_baseline_fields(sample_turn), "planets": 6}
    turn = _board(
        sample_turn,
        5,
        [
            _row(template, ownerid=1, turn=5),
            _row(template, ownerid=2, turn=5, **replacement_fields),
        ],
    )

    normalized = _by_owner(normalize_scoreboard(turn, lambda: prior))

    assert normalized[2].change_source is ScoreChangeSource.UNKNOWN


def test_absent_owner_at_baseline_on_an_empty_prior_board_is_unknown(sample_turn) -> None:
    template = sample_turn.scores[0]
    prior = _board(sample_turn, 4, [_row(template, ownerid=1, turn=1)])
    turn = _board(
        sample_turn, 5, [_row(template, ownerid=2, turn=5, **_baseline_fields(sample_turn))]
    )

    normalized = normalize_scoreboard(turn, lambda: prior)

    assert normalized.scores[0].change_source is ScoreChangeSource.UNKNOWN


def test_owner_missing_from_the_roster_is_unknown(sample_turn) -> None:
    template = sample_turn.scores[0]
    prior = _board(sample_turn, 4, [_row(template, ownerid=1, turn=4)])
    roster_board = _board(sample_turn, 5, [_row(template, ownerid=1, turn=5)])
    stranger = _row(template, ownerid=99, turn=5, **_baseline_fields(sample_turn))
    turn = replace(roster_board, scores=[*roster_board.scores, stranger])
    assert all(player.id != 99 for player in turn.players)

    normalized = _by_owner(normalize_scoreboard(turn, lambda: prior))

    assert normalized[99].change_source is ScoreChangeSource.UNKNOWN


def test_present_owner_reset_to_baseline_takes_the_prior_difference(sample_turn) -> None:
    template = sample_turn.scores[0]
    prior = _board(
        sample_turn,
        4,
        [_row(template, ownerid=1, turn=4, capitalships=1, starbases=0, militaryscore=609)],
    )
    turn = _board(
        sample_turn, 5, [_row(template, ownerid=1, turn=5, **_baseline_fields(sample_turn))]
    )

    normalized = normalize_scoreboard(turn, lambda: prior).scores[0]

    assert normalized.change_source is ScoreChangeSource.PRIOR_ROW_TOTAL_DIFF
    assert normalized.shipchange == -1
    assert normalized.starbasechange == 1


def test_normalize_does_not_mutate_its_input(sample_turn) -> None:
    template = sample_turn.scores[0]
    prior = _board(sample_turn, 4, [_row(template, ownerid=1, turn=4, capitalships=1)])
    turn = _board(sample_turn, 5, [_row(template, ownerid=1, turn=5, capitalships=3)])
    original_scores = list(turn.scores)

    normalized = normalize_scoreboard(turn, lambda: prior)

    assert normalized is not turn
    assert list(turn.scores) == original_scores
    assert turn.scores[0].shipchange == 0
    assert turn.scores[0].change_source is ScoreChangeSource.REPORTED
    assert normalized.scores[0].shipchange == 2


def test_prior_turn_with_the_wrong_number_is_refused(sample_turn) -> None:
    template = sample_turn.scores[0]
    wrong_prior = _board(sample_turn, 3, [_row(template, ownerid=1, turn=3)])
    turn = _board(sample_turn, 5, [_row(template, ownerid=1, turn=5)])

    with pytest.raises(CoreAPIError):
        normalize_scoreboard(turn, lambda: wrong_prior)


# --- 691384 turns 3-4 -------------------------------------------------------


def _load_691384(turn_number: int) -> TurnInfo:
    with open(FIXTURE_691384 / f"{turn_number}.json") as handle:
        return turn_info_from_json(json.load(handle))


def test_691384_turn_4_normalizes_against_turn_3() -> None:
    turn_three = _load_691384(3)
    turn_four = _load_691384(4)
    assert board_omits_change_columns(turn_four)

    normalized = _by_owner(normalize_scoreboard(turn_four, lambda: turn_three))

    assert normalized[4].change_source is ScoreChangeSource.JOINED
    assert normalized[6].change_source is ScoreChangeSource.PRIOR_ROW_TOTAL_DIFF
    assert scoreboard_row_changes(normalized[6]) == ScoreboardRowChanges(
        ships=-1, freighters=0, planets=0, starbases=1, military=1501, priority_points=2
    )
    assert {
        owner
        for owner, score in normalized.items()
        if score.change_source is ScoreChangeSource.PRIOR_ROW_TOTAL_DIFF
    } == {1, 2, 3, 5, 6, 7, 8, 9, 10, 11}
    assert normalized[1].shipchange == 1
