"""Tests for the rule that a scoreboard row belongs to the turn it reports."""

from __future__ import annotations

from dataclasses import replace

from api.concepts.scoreboard_rows import (
    current_turn_score_for_player,
    is_current_turn_score,
    iter_current_turn_scores,
)


def test_row_reporting_the_turn_belongs_to_it(sample_turn) -> None:
    score = sample_turn.scores[0]
    assert score.turn == sample_turn.settings.turn
    assert is_current_turn_score(score, sample_turn) is True


def test_row_reporting_another_turn_does_not_belong_to_it(sample_turn) -> None:
    earlier = replace(sample_turn.scores[0], turn=sample_turn.settings.turn - 1)
    later = replace(sample_turn.scores[0], turn=sample_turn.settings.turn + 1)
    assert is_current_turn_score(earlier, sample_turn) is False
    assert is_current_turn_score(later, sample_turn) is False


def test_iter_current_turn_scores_keeps_only_rows_for_the_turn(sample_turn) -> None:
    current = sample_turn.scores[:2]
    stale = [replace(score, turn=1) for score in sample_turn.scores[2:]]
    turn = replace(sample_turn, scores=[*stale[:1], *current, *stale[1:]])
    assert list(iter_current_turn_scores(turn)) == list(current)


def test_iter_current_turn_scores_is_empty_when_no_row_reports_the_turn(sample_turn) -> None:
    pre_host = replace(sample_turn, scores=[replace(score, turn=1) for score in sample_turn.scores])
    assert list(iter_current_turn_scores(pre_host)) == []


def test_current_turn_score_for_player_returns_the_players_row(sample_turn) -> None:
    score = sample_turn.scores[1]
    assert current_turn_score_for_player(sample_turn, score.ownerid) is score


def test_current_turn_score_for_player_is_none_without_a_row_for_the_player(sample_turn) -> None:
    absent_player_id = max(score.ownerid for score in sample_turn.scores) + 1
    assert current_turn_score_for_player(sample_turn, absent_player_id) is None


def test_current_turn_score_for_player_ignores_a_row_for_another_turn(sample_turn) -> None:
    score = sample_turn.scores[0]
    stale = replace(score, turn=sample_turn.settings.turn - 1)
    turn = replace(sample_turn, scores=[stale, *sample_turn.scores[1:]])
    assert current_turn_score_for_player(turn, score.ownerid) is None
