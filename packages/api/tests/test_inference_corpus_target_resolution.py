"""Tests for the corpus target resolver following the inference path."""

from __future__ import annotations

import pytest
from api.analytics.military_score_inference.analytic import build_inference_observation
from api.models.game import TurnInfo
from api.models.player import Score
from api.serialization.turn import turn_info_from_json
from api_test_support.game_info_test_helpers import (
    accelerated_turn_json,
    host_processed_turn_as,
    load_turn_sample_json,
)

from tests.inference_corpus.case_helpers import score_for_player
from tests.inference_corpus.fixtures import load_turn_fixture
from tests.inference_corpus.manifest import FIXTURES_ROOT, load_manifest, resolve_player_id
from tests.inference_corpus.target_resolution import resolve_inference_target_for_host_turn

ACCELERATED_TURNS = 3
BACKFILL_CASE_ID = "628580-p1-host1"
BACKFILL_SOURCE_TURN = 3


def _owner_score(turn: TurnInfo) -> Score:
    return next(score for score in turn.scores if score.ownerid != turn.player.id)


def test_a_backfill_case_resolves_from_the_first_reliable_turn() -> None:
    _, cases = load_manifest()
    case = next(case for case in cases if case.id == BACKFILL_CASE_ID)
    score_turn = load_turn_fixture(case.score_turn_path, fixtures_root=FIXTURES_ROOT)
    source_turn = load_turn_fixture(
        f"{case.game_id}/{case.perspective}/turns/{BACKFILL_SOURCE_TURN}.json",
        fixtures_root=FIXTURES_ROOT,
    )
    player_id = resolve_player_id(case, fixtures_root=FIXTURES_ROOT)

    resolved = resolve_inference_target_for_host_turn(
        score_for_player(score_turn.scores, player_id, case.id),
        score_turn,
        host_turn=case.host_turn,
        load_scoreboard_turn={BACKFILL_SOURCE_TURN: source_turn}.get,
    )

    assert resolved is not None
    assert resolved.turn_info.settings.turn == BACKFILL_SOURCE_TURN
    assert resolved.score.ownerid == player_id
    assert resolved.observation.scoreboard_delta_source == "accelerated_segment"


def test_a_pre_host_n_resolves_no_target() -> None:
    pre_host_n = turn_info_from_json(
        accelerated_turn_json(
            load_turn_sample_json(),
            turn_number=ACCELERATED_TURNS,
            game_turn=1,
            accelerated_turns=ACCELERATED_TURNS,
        )
    )

    resolved = resolve_inference_target_for_host_turn(
        _owner_score(pre_host_n),
        pre_host_n,
        host_turn=ACCELERATED_TURNS - 1,
    )

    assert resolved is None


@pytest.mark.parametrize("host_turn", [ACCELERATED_TURNS - 1, ACCELERATED_TURNS - 2])
def test_a_host_processed_n_resolves_each_split_host_turn(sample_turn, host_turn: int) -> None:
    host_processed_n = host_processed_turn_as(sample_turn, ACCELERATED_TURNS)
    score = _owner_score(host_processed_n)

    resolved = resolve_inference_target_for_host_turn(
        score,
        host_processed_n,
        host_turn=host_turn,
    )

    assert resolved is not None
    assert resolved.turn_info is host_processed_n
    assert resolved.score is score
    assert resolved.observation.scoreboard_delta_source == "accelerated_segment"


def test_a_policy_ladder_row_resolves_its_own_host_turn(sample_turn) -> None:
    score = _owner_score(sample_turn)

    resolved = resolve_inference_target_for_host_turn(
        score,
        sample_turn,
        host_turn=sample_turn.settings.turn - 1,
    )

    assert resolved is not None
    assert resolved.observation == build_inference_observation(score, sample_turn)


def test_a_policy_ladder_row_resolves_no_target_for_another_host_turn(sample_turn) -> None:
    resolved = resolve_inference_target_for_host_turn(
        _owner_score(sample_turn),
        sample_turn,
        host_turn=sample_turn.settings.turn - 2,
    )

    assert resolved is None
