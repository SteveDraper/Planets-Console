"""Scores consumers of scoreboard rows whose change columns are not known.

An ``UNKNOWN`` row has no usable prior row; a ``JOINED`` row is a late joiner's first
row. Neither has a prior host turn to infer, so scores skips both as ``no_prior_turn``,
pairing leaves them out, the corpus classifier does not classify them, and the scores
table shows no increment for them.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.military_score_inference.analytic import (
    SkippedRun,
    run_inference_with_artifacts,
)
from api.analytics.military_score_inference.inference_admission import (
    resolve_inference_admission_skip,
)
from api.analytics.military_score_inference.inference_api_payload import STATUS_NO_PRIOR_TURN
from api.analytics.military_score_inference.inference_corpus_complexity import (
    MergedTurnInventory,
    classify_complexity,
)
from api.analytics.military_score_inference.inference_path import (
    InferableRowPath,
    InferencePath,
    NoPriorTurnPath,
    resolve_inference_path,
)
from api.analytics.military_score_inference.inference_stream_rows import (
    NoPriorTurnRowPlanError,
    build_inference_row_plan,
)
from api.analytics.military_score_inference.ship_transfer_families import (
    public_scoreboard_rows_from_scores,
)
from api.analytics.scores import get_scores_table
from api.models.game import TurnInfo
from api.models.player import Score, ScoreChangeSource

from tests.fixtures.military_score_inference import (
    score_with_cleared_columns,
    turn_with_scoreboard,
)

NOT_KNOWN_SOURCES = [ScoreChangeSource.UNKNOWN, ScoreChangeSource.JOINED]
BOARD_TURN = 10
TARGET_ID = 7
PEER_ID = 8


def _row(template: Score, *, ownerid: int, source: ScoreChangeSource, turn: int = BOARD_TURN):
    """A row with one warship, a planet and a military drop this turn."""
    row = score_with_cleared_columns(
        template,
        ownerid=ownerid,
        turn=turn,
        change_source=source,
        capitalships=3,
        shipchange=1,
        freighters=4,
        freighterchange=0,
        planets=2,
        planetchange=1,
        starbases=1,
        starbasechange=0,
        militaryscore=3000,
        militarychange=-4000,
    )
    return replace(row, prioritypoints=6, prioritypointchange=2)


def _board(sample_turn: TurnInfo, rows: list[Score], *, turn_number: int = BOARD_TURN):
    return turn_with_scoreboard(
        sample_turn, turn_number=turn_number, acceleratedturns=0, scores=rows
    )


def _target_board(sample_turn: TurnInfo, source: ScoreChangeSource) -> tuple[TurnInfo, Score]:
    template = sample_turn.scores[0]
    target = _row(template, ownerid=TARGET_ID, source=source)
    peer = _row(template, ownerid=PEER_ID, source=ScoreChangeSource.REPORTED)
    return _board(sample_turn, [target, peer]), target


@pytest.mark.parametrize("source", NOT_KNOWN_SOURCES)
def test_an_unknown_row_resolves_to_no_prior_turn_before_any_other_path(sample_turn, source):
    turn, target = _target_board(sample_turn, source)

    resolution = resolve_inference_path(target, turn, catalog=object())

    assert resolution == NoPriorTurnPath()
    assert resolution.path is InferencePath.NO_PRIOR_TURN


def test_a_known_row_resolves_with_its_deltas(sample_turn):
    turn, target = _target_board(sample_turn, ScoreChangeSource.PRIOR_ROW_TOTAL_DIFF)

    resolution = resolve_inference_path(target, turn)

    assert isinstance(resolution, InferableRowPath)
    assert resolution.path is InferencePath.POLICY_LADDER
    assert resolution.deltas.military_delta_2x == -8000
    assert resolution.deltas.warship_delta == 1


@pytest.mark.parametrize("source", NOT_KNOWN_SOURCES)
def test_admission_skips_an_unknown_row_as_no_prior_turn(sample_turn, source):
    turn, target = _target_board(sample_turn, source)

    skip = resolve_inference_admission_skip(turn, TARGET_ID, perspective=PEER_ID)

    assert skip is not None
    assert skip.status == STATUS_NO_PRIOR_TURN


@pytest.mark.parametrize("source", NOT_KNOWN_SOURCES)
def test_inference_skips_an_unknown_row_without_building_an_observation(sample_turn, source):
    turn, target = _target_board(sample_turn, source)

    run = run_inference_with_artifacts(target, turn)

    assert isinstance(run, SkippedRun)
    assert run.path is InferencePath.NO_PRIOR_TURN
    assert run.payload["status"] == STATUS_NO_PRIOR_TURN


@pytest.mark.parametrize("source", NOT_KNOWN_SOURCES)
def test_a_row_plan_for_an_unknown_row_raises(sample_turn, source):
    turn, target = _target_board(sample_turn, source)

    with pytest.raises(NoPriorTurnRowPlanError):
        build_inference_row_plan(
            score=target,
            turn=turn,
            player_id=TARGET_ID,
            game_id=turn.game.id,
            perspective=PEER_ID,
        )


@pytest.mark.parametrize("source", NOT_KNOWN_SOURCES)
def test_pairing_leaves_out_a_peer_whose_changes_are_not_known(sample_turn, source):
    template = sample_turn.scores[0]
    target = _row(template, ownerid=TARGET_ID, source=ScoreChangeSource.REPORTED)
    known_peer = _row(template, ownerid=PEER_ID, source=ScoreChangeSource.PRIOR_ROW_TOTAL_DIFF)
    unknown_peer = _row(template, ownerid=PEER_ID + 1, source=source)
    turn = _board(sample_turn, [target, known_peer, unknown_peer])

    peers = public_scoreboard_rows_from_scores(turn.scores, this_player_id=TARGET_ID, turn=turn)

    assert [peer.player_id for peer in peers] == [PEER_ID]
    assert peers[0].warship_delta == 1


def _unexplained_military_reasons(turn: TurnInfo, score: Score) -> list[str]:
    _, reasons = classify_complexity(
        prior_turn=turn,
        score_turn=turn,
        player_id=score.ownerid,
        score=score,
        merged=MergedTurnInventory(
            prior_ships=(),
            score_ships=(),
            prior_planet_count_by_owner={},
            score_planet_count_by_owner={},
            prior_starbase_count_by_owner={},
            score_starbase_count_by_owner={},
        ),
    )
    return [reason for reason in reasons if reason.startswith("unexplained_militarychange=")]


def test_the_corpus_classifier_flags_a_known_unexplained_military_drop(sample_turn):
    turn, target = _target_board(sample_turn, ScoreChangeSource.REPORTED)

    assert _unexplained_military_reasons(turn, target)


@pytest.mark.parametrize("source", NOT_KNOWN_SOURCES)
def test_the_corpus_classifier_does_not_classify_an_unknown_military_change(sample_turn, source):
    turn, target = _target_board(sample_turn, source)

    assert _unexplained_military_reasons(turn, target) == []


def _table_row(turn: TurnInfo, owner_id: int) -> dict[str, object]:
    return next(row for row in get_scores_table(turn)["rows"] if row["playerId"] == owner_id)


@pytest.mark.parametrize("source", NOT_KNOWN_SOURCES)
def test_the_scores_table_shows_no_increment_for_an_unknown_row(sample_turn, source):
    turn, _ = _target_board(sample_turn, source)

    row = _table_row(turn, TARGET_ID)

    assert row["warShips"] == {"value": 3, "change": None}
    assert row["military"] == {"value": 3000, "change": None}
    assert {cell["change"] for key, cell in row.items() if isinstance(cell, dict)} == {None}


def test_the_scores_table_shows_derived_increments(sample_turn):
    turn, _ = _target_board(sample_turn, ScoreChangeSource.PRIOR_ROW_TOTAL_DIFF)

    row = _table_row(turn, TARGET_ID)

    assert row["planets"] == {"value": 2, "change": 1}
    assert row["starbases"] == {"value": 1, "change": 0}
    assert row["warShips"] == {"value": 3, "change": 1}
    assert row["freighters"] == {"value": 4, "change": 0}
    assert row["military"] == {"value": 3000, "change": -4000}
    assert row["priorityPoints"] == {"value": 6, "change": 2}


def test_the_turn_2_scores_table_shows_its_columns_as_sent(sample_turn):
    """The opening reveal's inference deltas use the baseline; the table does not."""
    template = sample_turn.scores[0]
    turn = _board(
        sample_turn,
        [_row(template, ownerid=TARGET_ID, source=ScoreChangeSource.REPORTED, turn=2)],
        turn_number=2,
    )

    row = _table_row(turn, TARGET_ID)

    assert row["warShips"] == {"value": 3, "change": 1}
    assert row["military"] == {"value": 3000, "change": -4000}
