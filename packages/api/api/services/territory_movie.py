"""Load a perspective's stored span and pack one Territory movie."""

from __future__ import annotations

from itertools import chain

from api.analytics.territory_movie import build_territory_movie
from api.analytics.turn_roster import iter_turn_players
from api.concepts.player_usernames import is_player_username
from api.exceptions import NotFoundError, ValidationError, turn_not_stored_client_detail
from api.models.game import GameInfo, TurnInfo
from api.services.game_service import GameService
from api.services.league_team_directory import LeagueTeamDirectoryService, LeagueTeamProfileClient
from api.services.turn_load_service import TurnLoadService
from api.transport.territory_movie import TerritoryMovieResponse


class TerritoryMovieService:
    """Pack turns 1 through ``GameInfo.game.turn`` for one perspective.

    A missing stored turn fails the request. This service does not fetch turns
    from Planets.nu. League team names come from the directory.
    """

    def __init__(
        self,
        games: GameService,
        turns: TurnLoadService,
        directory: LeagueTeamDirectoryService,
    ) -> None:
        self._games = games
        self._turns = turns
        self._directory = directory

    def for_perspective(
        self,
        game_id: int,
        perspective: int,
        planets: LeagueTeamProfileClient,
    ) -> TerritoryMovieResponse:
        info = self._games.get_game_info(game_id)
        end = info.game.turn
        if end < 1:
            raise ValidationError(f"Game {game_id} has no host turn to pack (game.turn is {end}).")
        stored = [self._stored_turn(game_id, perspective, number) for number in range(1, end + 1)]
        return build_territory_movie(
            stored,
            player_names=_player_names(info, stored),
            team_names=self._team_names(game_id, planets),
        )

    def _stored_turn(self, game_id: int, perspective: int, turn_number: int) -> TurnInfo:
        try:
            return self._turns.get_turn_info(game_id, perspective, turn_number)
        except NotFoundError as exc:
            raise NotFoundError(
                f"Stored turn {turn_number} is missing for game {game_id} "
                f"perspective {perspective}.",
                client_detail=turn_not_stored_client_detail(turn_number),
            ) from exc

    def _team_names(
        self,
        game_id: int,
        planets: LeagueTeamProfileClient,
    ) -> dict[int, str | None]:
        directory = self._directory.teams_for_game(game_id, planets)
        return {team.id: team.name for team in directory.teams}


def _player_names(info: GameInfo, turns: list[TurnInfo]) -> dict[int, str | None]:
    """Each player's real username: game info's, else the newest stored turn's, else None."""
    newest_first = (player for turn in reversed(turns) for player in iter_turn_players(turn))
    names: dict[int, str | None] = {}
    for player in chain(info.players, newest_first):
        if names.get(player.id) is None:
            username = player.username
            names[player.id] = username.strip() if is_player_username(username) else None
    return names
