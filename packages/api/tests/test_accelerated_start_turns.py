"""Accelerated-start turn rules over GameInfo."""

from dataclasses import replace

import pytest
from api.concepts.accelerated_start_turns import (
    PerspectiveLatestTurn,
    StoredTurnHeader,
    is_accelerated_start_open,
    latest_turns_by_perspective,
    supersedable_pre_host_turn,
    superseded_pre_host_turn,
    turnless_latest_turn,
)
from api_test_support.game_info_test_helpers import accelerated_game_info

# 691384-shaped: N=5, the host has not run, players on their own accelerated turns.
OPEN_GAME = accelerated_game_info(accelerated_turns=5, game_turn=1, player_turns=(4, 1, 5))
# 628580-shaped: N=3, closed long ago, every players[].turn frozen at N.
CLOSED_GAME = accelerated_game_info(accelerated_turns=3, game_turn=111, player_turns=(3, 3, 3))


class TestIsAcceleratedStartOpen:
    @pytest.mark.parametrize(
        ("accelerated_turns", "game_turn", "is_open"),
        [
            (0, 1, False),
            (1, 1, False),
            (5, 1, True),
            (5, 4, True),
            (5, 5, False),
            (5, 6, False),
            (3, 111, False),
        ],
    )
    def test_open_only_while_game_turn_is_below_n(
        self, accelerated_turns: int, game_turn: int, is_open: bool
    ) -> None:
        info = accelerated_game_info(
            accelerated_turns=accelerated_turns, game_turn=game_turn, player_turns=(1,)
        )
        assert is_accelerated_start_open(info) is is_open


class TestLatestTurnsByPerspective:
    def test_open_game_players_get_their_own_turn(self) -> None:
        assert latest_turns_by_perspective(OPEN_GAME) == (
            PerspectiveLatestTurn(perspective=0, turn=1),
            PerspectiveLatestTurn(perspective=1, turn=4),
            PerspectiveLatestTurn(perspective=2, turn=1),
            PerspectiveLatestTurn(perspective=3, turn=5),
        )

    def test_closed_game_ignores_frozen_player_turns(self) -> None:
        assert latest_turns_by_perspective(CLOSED_GAME) == (
            PerspectiveLatestTurn(perspective=0, turn=111),
            PerspectiveLatestTurn(perspective=1, turn=111),
            PerspectiveLatestTurn(perspective=2, turn=111),
            PerspectiveLatestTurn(perspective=3, turn=111),
        )

    def test_game_without_accelerated_start_uses_game_turn(self) -> None:
        info = accelerated_game_info(accelerated_turns=0, game_turn=7, player_turns=(1, 1))
        assert {entry.turn for entry in latest_turns_by_perspective(info)} == {7}


class TestTurnlessLatestTurn:
    def test_spectator_of_open_game(self) -> None:
        assert turnless_latest_turn(OPEN_GAME, 0) == 1

    def test_spectator_of_closed_game(self) -> None:
        assert turnless_latest_turn(CLOSED_GAME, 0) == 111

    def test_open_game_player(self) -> None:
        assert turnless_latest_turn(OPEN_GAME, 1) == 4

    def test_open_game_player_who_has_not_played(self) -> None:
        assert turnless_latest_turn(OPEN_GAME, 2) == 1

    def test_closed_game_player_loads_explicitly(self) -> None:
        assert turnless_latest_turn(CLOSED_GAME, 1) is None

    def test_player_of_game_without_accelerated_start_loads_explicitly(self) -> None:
        info = accelerated_game_info(accelerated_turns=0, game_turn=7, player_turns=(1,))
        assert turnless_latest_turn(info, 1) is None


class TestStoredTurnHeader:
    @pytest.mark.parametrize(
        ("turn_number", "game_turn", "is_pre_host"),
        [(1, 1, False), (3, 1, True), (5, 1, True), (5, 5, False), (111, 111, False)],
    )
    def test_pre_host_while_game_turn_trails_settings_turn(
        self, turn_number: int, game_turn: int, is_pre_host: bool
    ) -> None:
        settings = replace(CLOSED_GAME.settings, turn=turn_number)
        header = StoredTurnHeader(settings=settings, game_turn=game_turn)
        assert header.is_pre_host is is_pre_host


class TestSupersedablePreHostTurn:
    @pytest.mark.parametrize("accelerated_turns", [-1, 0, 1])
    def test_no_pre_host_turn_below_two(self, accelerated_turns: int) -> None:
        assert supersedable_pre_host_turn(accelerated_turns) is None

    @pytest.mark.parametrize("accelerated_turns", [2, 5])
    def test_turn_n_from_two(self, accelerated_turns: int) -> None:
        assert supersedable_pre_host_turn(accelerated_turns) == accelerated_turns


class TestSupersededPreHostTurn:
    def test_closed_accelerated_game_supersedes_turn_n(self) -> None:
        assert superseded_pre_host_turn(CLOSED_GAME) == 3

    def test_closed_on_the_first_full_host(self) -> None:
        info = accelerated_game_info(accelerated_turns=5, game_turn=5, player_turns=(5,))
        assert superseded_pre_host_turn(info) == 5

    def test_open_game_supersedes_nothing(self) -> None:
        assert superseded_pre_host_turn(OPEN_GAME) is None

    def test_game_with_one_accelerated_turn_supersedes_nothing(self) -> None:
        info = accelerated_game_info(accelerated_turns=1, game_turn=7, player_turns=(1,))
        assert superseded_pre_host_turn(info) is None

    def test_game_without_accelerated_start_supersedes_nothing(self) -> None:
        info = accelerated_game_info(accelerated_turns=0, game_turn=7, player_turns=(1,))
        assert superseded_pre_host_turn(info) is None
