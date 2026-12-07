"""Spectator scoreboard rows omit change columns; normalization derives them from prior totals."""

import json
from pathlib import Path

import pytest
from api.concepts.scoreboard_deltas import ScoreboardDeltaSource, normalize_scoreboard
from api.serialization.turn import turn_info_from_json

from tests.inference_observation_helpers import reported_row_observation

DATA_ROOT = Path(__file__).resolve().parents[3] / ".data" / "games" / "673864" / "0" / "turns"


def _load_store_turn(turn_number: int):
    with DATA_ROOT.joinpath(f"{turn_number}.json").open(encoding="utf-8") as handle:
        return turn_info_from_json(json.load(handle))


@pytest.mark.skipif(not DATA_ROOT.joinpath("3.json").is_file(), reason="local store only")
def test_spectator_turn3_observation_uses_deltas_derived_from_prior_row_totals():
    raw_turn = _load_store_turn(3)
    raw_score = next(s for s in raw_turn.scores if s.ownerid == 1)
    assert raw_score.militarychange == 0
    assert raw_score.shipchange == 0

    turn = normalize_scoreboard(raw_turn, lambda: _load_store_turn(2))
    score = next(s for s in turn.scores if s.ownerid == 1)
    observation = reported_row_observation(score, turn)

    assert observation.scoreboard_delta_source is ScoreboardDeltaSource.PRIOR_ROW_TOTAL_DIFF
    assert observation.military_delta_2x == 2 * 855
    assert observation.warship_delta == 1
