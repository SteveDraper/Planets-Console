"""Tests for the BFF CoreClient facade."""

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from api.errors import NotFoundError, ValidationError
from api.models.game_info_operations import GameInfoUpdateOperation
from api.serialization.game import game_info_from_json
from api.services.game_service import GameService, clear_sector_title_cache
from api.services.stack import ServiceStack
from api.storage_factory import clear_backend_cache, get_process_service_stack
from api.transport.concept_warp_well import CoordinateInWarpWellRequest, WarpWellTypeParam
from api.transport.game_info_update import GameInfoUpdateRequest
from api.transport.turn_ensure import TurnEnsureRequest
from bff.core_client import CoreClient, get_core_client
from fastapi import HTTPException

ASSETS_DIR = Path(__file__).resolve().parent.parent.parent / "api" / "api" / "storage" / "assets"


def _core_client(**overrides: object) -> CoreClient:
    defaults: dict[str, object] = {
        "game_service": MagicMock(spec=GameService),
        "turn_load_service": MagicMock(),
        "load_all_turns_service": MagicMock(),
        "turn_concept_service": MagicMock(),
        "turn_analytic_service": MagicMock(),
        "credential_service": MagicMock(),
        "league_team_directory_service": MagicMock(),
    }
    defaults.update(overrides)
    return CoreClient(**defaults)  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def _clear_sector_cache():
    clear_sector_title_cache()
    clear_backend_cache()
    yield
    clear_sector_title_cache()
    clear_backend_cache()


def _assert_wraps_stack(client: CoreClient, stack: ServiceStack) -> None:
    assert client._games is stack.games
    assert client._turns is stack.turns
    assert client._load_all is stack.load_all
    assert client._concepts is stack.concepts
    assert client._analytics is stack.analytics
    assert client._credentials is stack.credentials
    assert client._league_teams is stack.league_teams


def test_get_core_client_wraps_process_service_stack():
    _assert_wraps_stack(get_core_client(), get_process_service_stack())


def test_get_core_client_wraps_live_stack_after_clear_backend_cache():
    old_stack = get_process_service_stack()
    get_core_client()

    clear_backend_cache()

    live_stack = get_process_service_stack()
    assert live_stack is not old_stack
    _assert_wraps_stack(get_core_client(), live_stack)


def test_get_turn_analytics_maps_core_errors_to_http():
    analytics = MagicMock()
    analytics.get_turn_analytics.side_effect = ValidationError("bad scope")
    client = _core_client(turn_analytic_service=analytics)

    with pytest.raises(HTTPException) as exc:
        client.get_turn_analytics(1, 1, 1, "connections")

    assert exc.value.status_code == 422
    assert exc.value.detail == "bad scope"


def test_a_withheld_core_message_is_logged_once_and_not_shown(caplog):
    error = ValidationError("bad perspective 97", client_detail="slot-free")
    analytics = MagicMock()
    analytics.get_turn_analytics.side_effect = error
    client = _core_client(turn_analytic_service=analytics)

    with pytest.raises(HTTPException) as exc:
        client.get_turn_analytics(1, 97, 1, "connections")

    assert exc.value.status_code == 422
    assert exc.value.detail == "slot-free"
    [record] = caplog.records
    assert record.exc_info[1] is error


def test_list_stored_games_delegates_to_game_service():
    games = MagicMock()
    games.list_stored_games.return_value = {"games": []}
    client = _core_client(game_service=games)

    assert client.list_stored_games() == {"games": []}
    games.list_stored_games.assert_called_once()


def test_list_stored_games_maps_game_service_errors_to_http():
    games = MagicMock()
    games.list_stored_games.side_effect = ValidationError("bad games path")
    client = _core_client(game_service=games)

    with pytest.raises(HTTPException) as exc:
        client.list_stored_games()

    assert exc.value.status_code == 422
    assert exc.value.detail == "bad games path"


def test_warp_well_coordinate_in_well_delegates_to_shared_handler():
    concepts = MagicMock()
    concepts.warp_well_coordinate_in_well.return_value = True
    client = _core_client(turn_concept_service=concepts)
    body = CoordinateInWarpWellRequest(
        planet_id=1,
        map_x=10.0,
        map_y=20.0,
        well_type=WarpWellTypeParam.NORMAL,
    )

    result = client.warp_well_coordinate_in_well(628580, 1, 111, body)

    assert result.inside is True
    concepts.warp_well_coordinate_in_well.assert_called_once()


def test_refresh_game_info_delegates_to_game_service():
    games = MagicMock(spec=GameService)
    with open(ASSETS_DIR / "game_info_sample.json") as handle:
        info = game_info_from_json(json.load(handle))
    games.update_game_info.return_value = info
    games.latest_turns_by_perspective.side_effect = GameService.latest_turns_by_perspective
    client = _core_client(
        game_service=games,
        planets_client_factory=lambda: MagicMock(),
    )
    body = GameInfoUpdateRequest(
        operation=GameInfoUpdateOperation.REFRESH,
        params={"username": "player1"},
    )

    result = client.refresh_game_info(628580, body)

    assert result.game.id == info.game.id
    assert [latest.perspective for latest in result.latest_turns] == [0, 1, 2, 3]
    games.update_game_info.assert_called_once()


def test_ensure_turn_returns_stored_turn_without_planets_client():
    turns = MagicMock()
    turn = MagicMock()
    turns.get_turn_info.return_value = turn
    factory = MagicMock()
    client = _core_client(
        turn_load_service=turns,
        planets_client_factory=factory,
    )
    body = TurnEnsureRequest(turn=111, perspective=1, username="player1")

    result = client.ensure_turn(628580, body)

    assert result is turn
    turns.get_turn_info.assert_called_once_with(628580, 1, 111)
    turns.ensure_turn_loaded.assert_not_called()
    factory.assert_not_called()


def test_ensure_turn_delegates_with_refresh_params():
    turns = MagicMock()
    turn = MagicMock()
    turns.get_turn_info.side_effect = NotFoundError("missing")
    turns.ensure_turn_loaded.return_value = turn
    planets = MagicMock()
    client = _core_client(
        turn_load_service=turns,
        planets_client_factory=lambda: planets,
    )
    body = TurnEnsureRequest(turn=111, perspective=1, username="player1")

    result = client.ensure_turn(628580, body)

    assert result is turn
    turns.get_turn_info.assert_called_once_with(628580, 1, 111)
    turns.ensure_turn_loaded.assert_called_once()
    assert turns.ensure_turn_loaded.call_args[0][4] is planets
