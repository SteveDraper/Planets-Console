"""Tests for accelerated-start scoreboard reconstruction."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from api.analytics.military_score_inference.accelerated_start import (
    SCOREBOARD_MILITARY_PARTITION_SLACK_2X,
)
from api.analytics.military_score_inference.analytic import (
    SkippedRun,
    infer_military_score_build,
    run_inference_with_artifacts,
)
from api.analytics.military_score_inference.inference_api_payload import (
    STATUS_NO_PRIOR_TURN,
)
from api.concepts.accelerated_scoreboard import (
    FIRST_BUILD_APPEARANCE_TURN,
    AppearanceTurns,
    InvalidBuildAppearanceError,
    accelerated_backfill_scoreboard_turns,
    accelerated_start_max_ships_per_player,
    homeworld_baseline_military_2x,
    is_accelerated_backfill_scoreboard_turn,
    is_first_reliable_scoreboard_turn,
    is_unreliable_accelerated_scoreboard_turn,
    starting_scoreboard_snapshot,
)
from api.concepts.scoreboard_deltas import reported_scoreboard_deltas
from api.concepts.scoreboard_rows import has_inferable_scoreboard_row
from api.serialization.game import game_info_from_json
from api.serialization.turn import turn_info_from_json

from tests.inference_corpus.fixtures import load_turn_fixture
from tests.inference_corpus.manifest import load_manifest, resolve_player_id
from tests.inference_observation_helpers import reported_row_observation

ASSETS_DIR = Path(__file__).resolve().parent.parent / "api" / "storage" / "assets"
REPO_ROOT = Path(__file__).resolve().parents[3]
DATA_ROOT = REPO_ROOT / ".data" / "games" / "628580" / "1" / "turns"
GAME_INFO_PATH = REPO_ROOT / ".data" / "games" / "628580" / "info.json"


def _game_settings_from_sample():
    with open(ASSETS_DIR / "game_info_sample.json") as handle:
        return game_info_from_json(json.load(handle)).settings


def _load_store_turn(turn_number: int):
    with open(GAME_INFO_PATH) as info_handle:
        settings_defaults = json.load(info_handle)["settings"]
    with open(DATA_ROOT / f"{turn_number}.json") as handle:
        return turn_info_from_json(json.load(handle), settings_defaults=settings_defaults)


def test_sample_game_has_three_accelerated_turns():
    settings = _game_settings_from_sample()
    assert settings.acceleratedturns == 3


def test_unreliable_scoreboard_turns_for_accelerated_start():
    game_settings = _game_settings_from_sample()
    assert is_unreliable_accelerated_scoreboard_turn(1, game_settings)
    assert is_unreliable_accelerated_scoreboard_turn(2, game_settings)
    assert not is_unreliable_accelerated_scoreboard_turn(3, game_settings)


@pytest.mark.skipif(not DATA_ROOT.joinpath("2.json").is_file(), reason="local store only")
def test_prior_turn_unavailable_during_accelerated_window():
    turn = _load_store_turn(2)
    assert not has_inferable_scoreboard_row(turn.scores[0], turn)
    turn_three = _load_store_turn(3)
    assert has_inferable_scoreboard_row(turn_three.scores[0], turn_three)


@pytest.mark.parametrize("acceleratedturns", [0, 1, 2, 3, 5])
def test_backfill_scoreboard_turns_start_at_first_build_appearance_turn(acceleratedturns):
    settings = replace(_game_settings_from_sample(), acceleratedturns=acceleratedturns)
    assert accelerated_backfill_scoreboard_turns(settings) == range(
        FIRST_BUILD_APPEARANCE_TURN, acceleratedturns
    )
    for turn in range(1, acceleratedturns + 2):
        assert is_accelerated_backfill_scoreboard_turn(turn, settings) is (
            FIRST_BUILD_APPEARANCE_TURN <= turn < acceleratedturns
        )


def test_appearance_turns_single_is_one_turn_range():
    assert AppearanceTurns.single(3) == AppearanceTurns(first=3, last=3)


def test_appearance_turns_accepts_range_from_first_build_appearance_turn():
    turns = AppearanceTurns(first=FIRST_BUILD_APPEARANCE_TURN, last=4)
    assert (turns.first, turns.last) == (2, 4)


@pytest.mark.parametrize(
    ("first", "last"),
    [(FIRST_BUILD_APPEARANCE_TURN - 1, 3), (0, 0), (4, 3)],
)
def test_appearance_turns_rejects_invalid_ranges(first, last):
    with pytest.raises(InvalidBuildAppearanceError):
        AppearanceTurns(first=first, last=last)


def test_starting_baseline_uses_twenty_fighters_and_one_freighter():
    settings = _game_settings_from_sample()
    baseline = starting_scoreboard_snapshot(settings)
    assert baseline.militaryscore == 2110
    assert homeworld_baseline_military_2x(settings) == 4220
    assert baseline.freighters == 1
    assert baseline.capitalships == 0
    assert baseline.starbases == 1


@pytest.mark.parametrize(
    ("acceleratedturns", "homeworld_has_starbase", "expected"),
    [
        pytest.param(3, True, 1 + 2, id="starting freighter, two accelerated builds"),
        pytest.param(3, False, 0 + 2, id="no starting ships"),
        pytest.param(0, True, 1, id="no accelerated start"),
    ],
)
def test_accelerated_start_max_ships_per_player(acceleratedturns, homeworld_has_starbase, expected):
    settings = replace(
        _game_settings_from_sample(),
        acceleratedturns=acceleratedturns,
        homeworldhasstarbase=homeworld_has_starbase,
    )
    assert accelerated_start_max_ships_per_player(settings) == expected


def test_scoreboard_partition_slack_constant():
    assert SCOREBOARD_MILITARY_PARTITION_SLACK_2X == 1


@pytest.mark.skipif(not DATA_ROOT.joinpath("3.json").is_file(), reason="local store only")
def test_first_reliable_turn_observation_uses_reported_host_turn_deltas():
    turn = _load_store_turn(3)
    score = next(s for s in turn.scores if s.ownerid == 1)
    assert is_first_reliable_scoreboard_turn(3, turn.settings)
    deltas = reported_scoreboard_deltas(score, turn)
    assert deltas.military_delta_2x == 2 * score.militarychange
    assert deltas.warship_delta == score.shipchange
    assert deltas.freighter_delta == score.freighterchange
    observation = reported_row_observation(score, turn)
    assert observation.military_delta_2x == deltas.military_delta_2x
    assert observation.freighter_delta == deltas.freighter_delta


@pytest.mark.skipif(not DATA_ROOT.joinpath("4.json").is_file(), reason="local store only")
def test_turn4_uses_scoreboard_delta_fields():
    turn = _load_store_turn(4)
    score = next(s for s in turn.scores if s.ownerid == 1)
    deltas = reported_scoreboard_deltas(score, turn)
    assert deltas.military_delta_2x == 2 * score.militarychange
    assert deltas.warship_delta == score.shipchange
    assert deltas.freighter_delta == score.freighterchange


def test_fixture_turn3_observation_uses_reported_host_turn_delta():
    _, cases = load_manifest()
    turn = load_turn_fixture(cases[0].score_turn_path)
    player_id = resolve_player_id(cases[0])
    score = next(s for s in turn.scores if s.ownerid == player_id)
    assert turn.settings.acceleratedturns == 3
    observation = reported_row_observation(score, turn)
    assert observation.military_delta_2x == 2 * score.militarychange
    assert observation.warship_delta == score.shipchange
    assert observation.freighter_delta == score.freighterchange


@pytest.mark.skipif(not DATA_ROOT.joinpath("3.json").is_file(), reason="local store only")
def test_unreliable_turn2_backfills_host_turn1_when_turn3_stored():
    turn_two = _load_store_turn(2)
    score = next(s for s in turn_two.scores if s.ownerid == 1)

    without_loader = run_inference_with_artifacts(score, turn_two)
    assert without_loader.payload["status"] == STATUS_NO_PRIOR_TURN

    def load_scoreboard_turn(turn_number: int):
        if turn_number != 3:
            return None
        return _load_store_turn(3)

    run = run_inference_with_artifacts(
        score,
        turn_two,
        load_scoreboard_turn=load_scoreboard_turn,
    )
    assert not isinstance(run, SkippedRun)
    with_loader, observation = run.payload, run.observation
    assert with_loader["status"] == "exact"
    assert with_loader["solutionCount"] >= 1
    assert with_loader["diagnostics"]["accelerated_backfill"] is True
    assert with_loader["diagnostics"]["accelerated_backfill_host_turn"] == 1
    assert with_loader["diagnostics"]["accelerated_backfill_source_turn"] == 3
    assert observation.military_delta_2x == 110
    action_labels = [
        action["label"] for solution in with_loader["solutions"] for action in solution["actions"]
    ]
    assert any("Planet defense" in label for label in action_labels)


@pytest.mark.skipif(not DATA_ROOT.joinpath("3.json").is_file(), reason="local store only")
def test_unreliable_turn2_fails_when_turn3_not_stored():
    turn_two = _load_store_turn(2)
    score = next(s for s in turn_two.scores if s.ownerid == 1)
    run = run_inference_with_artifacts(
        score,
        turn_two,
        load_scoreboard_turn=lambda _turn_number: None,
    )
    assert run == SkippedRun(run.payload)
    payload = run.payload
    assert payload["status"] == STATUS_NO_PRIOR_TURN
    assert payload["summary"] == "Prior turn score data unavailable"
    assert "diagnostics" not in payload


def test_corpus_case_still_infers_exact_with_accelerated_adjustment():
    _, cases = load_manifest()
    case = next(entry for entry in cases if entry.id == "628580-p1-host2")
    turn = load_turn_fixture(case.score_turn_path)
    player_id = resolve_player_id(case)
    score = next(s for s in turn.scores if s.ownerid == player_id)
    result = infer_military_score_build(score, turn)
    assert result["status"] == "exact"
    assert result["solutionCount"] >= 1


def test_p2_unreliable_turn2_backfills_host_turn1_freighter_only():
    turn_two = load_turn_fixture("628580/1/turns/2.json")
    score = next(s for s in turn_two.scores if s.ownerid == 2)

    without_loader = run_inference_with_artifacts(score, turn_two)
    assert without_loader.payload["status"] == STATUS_NO_PRIOR_TURN

    loaded_turns: list[int] = []

    def load_scoreboard_turn(turn_number: int):
        loaded_turns.append(turn_number)
        if turn_number != 3:
            return None
        return load_turn_fixture("628580/1/turns/3.json")

    run = run_inference_with_artifacts(
        score,
        turn_two,
        load_scoreboard_turn=load_scoreboard_turn,
    )
    assert loaded_turns == [3]
    assert not isinstance(run, SkippedRun)
    with_loader, observation = run.payload, run.observation
    assert with_loader["status"] == "exact"
    assert with_loader["solutionCount"] >= 1
    assert observation.military_delta_2x == 0
    assert observation.freighter_delta == 1
    assert with_loader["diagnostics"]["accelerated_backfill"] is True
    assert with_loader["diagnostics"]["accelerated_backfill_host_turn"] == 1
    # The detail view labels the row it opened from, not the backfill source turn.
    assert observation.turn == 2
    assert with_loader["diagnostics"]["constraints"]["turn"] == 2
    assert with_loader["diagnostics"]["constraints"]["hostTurn"] == 1
