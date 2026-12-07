"""Tests for TurnLoadService."""

import copy
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from api.compute.turn_cache import TurnInfoCache
from api.errors import (
    LoginCredentialsRequiredError,
    NotFoundError,
    PreHostTurnRejectedError,
    UpstreamPlanetsError,
    ValidationError,
)
from api.models.game import TurnInfo
from api.serialization.turn import turn_info_from_json
from api.services.credential_service import CredentialService
from api.services.game_service import GameService
from api.services.load_all_archive import ArchiveTurnFile
from api.services.stack import build_service_stack
from api.services.stored_turn_info_reader import StoredTurnInfoReader, turn_store_key
from api.services.turn_load_service import TurnLoadService
from api.storage.memory_asset import MemoryAssetBackend
from api.transport.game_info_update import RefreshGameInfoParams
from api_test_support.game_info_test_helpers import (
    accelerated_game_info_json,
    accelerated_turn_json,
)

ASSETS_DIR = Path(__file__).resolve().parent.parent / "api" / "storage" / "assets"


@pytest.fixture
def turn_rst():
    with open(ASSETS_DIR / "turn_sample.json") as f:
        return json.load(f)


@pytest.fixture
def seeded_backend():
    backend = MemoryAssetBackend(initial={})
    with open(ASSETS_DIR / "game_info_sample.json") as f:
        backend.put("games/628580/info", json.load(f))
    with open(ASSETS_DIR / "turn_sample.json") as f:
        backend.put("games/628580/1/turns/111", json.load(f))
    return backend


@pytest.fixture
def turn_load_service(seeded_backend):
    _, turns, _, _, _, _, _ = build_service_stack(seeded_backend)
    return turns


class TestListStoredTurnPerspectives:
    def test_returns_perspectives_with_turn_in_storage(self, turn_load_service):
        assert turn_load_service.list_stored_turn_perspectives(628580, 111) == [1]

    def test_empty_when_turn_missing(self, turn_load_service):
        assert turn_load_service.list_stored_turn_perspectives(628580, 999) == []

    def test_empty_when_game_missing(self, turn_load_service):
        assert turn_load_service.list_stored_turn_perspectives(999999, 111) == []

    def test_lists_turn_prefix_without_getting_turn_documents(self):
        storage = MagicMock()
        storage.get.side_effect = NotFoundError("games/628580/info")
        storage.list.side_effect = [
            ["1", "2"],
            ["111"],
            ["111", "110"],
        ]
        credentials = CredentialService(storage)
        games = GameService(storage, credentials)
        turns = TurnLoadService(
            storage, credentials, games, stored_turns=StoredTurnInfoReader(storage)
        )

        assert turns.list_stored_turn_perspectives(628580, 111) == [1, 2]

        storage.get.assert_called_once_with("games/628580/info")
        storage.list.assert_any_call("games/628580")
        storage.list.assert_any_call("games/628580/1/turns")
        storage.list.assert_any_call("games/628580/2/turns")

    def test_includes_pseudo_perspective_zero(self):
        storage = MagicMock()
        storage.get.side_effect = NotFoundError("games/628580/info")
        storage.list.side_effect = [
            ["0", "1"],
            ["111"],
            ["111"],
        ]
        credentials = CredentialService(storage)
        games = GameService(storage, credentials)
        turns = TurnLoadService(
            storage, credentials, games, stored_turns=StoredTurnInfoReader(storage)
        )

        assert turns.list_stored_turn_perspectives(628580, 111) == [0, 1]


class TestGetTurnInfo:
    def test_returns_turn_info(self, turn_load_service):
        ti = turn_load_service.get_turn_info(628580, 1, 111)
        assert isinstance(ti, TurnInfo)
        assert ti.settings.turn == 111

    def test_backfills_historical_settings_from_stored_game_info(self, turn_rst):
        backend = MemoryAssetBackend(initial={})
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            backend.put("games/628580/info", json.load(f))
        historical = copy.deepcopy(turn_rst)
        del historical["settings"]["allplanetsvisible"]
        del historical["settings"]["spectatormode"]
        backend.put("games/628580/1/turns/50", historical)
        _, turns, _, _, _, _, _ = build_service_stack(backend)
        ti = turns.get_turn_info(628580, 1, 50)
        assert ti.settings.allplanetsvisible is False
        assert ti.settings.spectatormode is False

    def test_planets_populated(self, turn_load_service):
        ti = turn_load_service.get_turn_info(628580, 1, 111)
        assert len(ti.planets) > 0

    def test_ships_populated(self, turn_load_service):
        ti = turn_load_service.get_turn_info(628580, 1, 111)
        assert len(ti.ships) > 0

    def test_skips_game_info_fetch_when_turn_settings_complete(self, turn_rst):
        storage = MagicMock()
        storage.get.return_value = turn_rst
        credentials = CredentialService(storage)
        games = GameService(storage, credentials)
        turns = TurnLoadService(
            storage, credentials, games, stored_turns=StoredTurnInfoReader(storage)
        )

        turns.get_turn_info(628580, 1, 111)

        storage.get.assert_called_once_with("games/628580/1/turns/111")

    def test_settings_defaults_fetched_once_for_multiple_historical_turns(self, turn_rst):
        storage = MagicMock()
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            game_info = json.load(f)
        historical_a = copy.deepcopy(turn_rst)
        historical_b = copy.deepcopy(turn_rst)
        del historical_a["settings"]["allplanetsvisible"]
        del historical_b["settings"]["spectatormode"]

        def get_side_effect(key: str):
            if key == "games/628580/info":
                return game_info
            if key == "games/628580/1/turns/50":
                return historical_a
            if key == "games/628580/1/turns/51":
                return historical_b
            raise NotFoundError(key)

        storage.get.side_effect = get_side_effect
        credentials = CredentialService(storage)
        games = GameService(storage, credentials)
        turns = TurnLoadService(
            storage, credentials, games, stored_turns=StoredTurnInfoReader(storage)
        )

        turns.get_turn_info(628580, 1, 50)
        turns.get_turn_info(628580, 1, 51)

        info_fetches = [
            get_call
            for get_call in storage.get.call_args_list
            if get_call.args[0] == "games/628580/info"
        ]
        assert len(info_fetches) == 1

    def test_not_found_game(self, turn_load_service):
        with pytest.raises(NotFoundError):
            turn_load_service.get_turn_info(999999, 1, 111)

    def test_not_found_turn(self, turn_load_service):
        with pytest.raises(NotFoundError):
            turn_load_service.get_turn_info(628580, 1, 999)


class TestGetPlanetFromTurn:
    def test_returns_planet_by_id(self, turn_load_service):
        p = turn_load_service.get_planet_from_turn(628580, 1, 111, 1)
        assert p.id == 1
        assert p.name == "Lorthidonia"

    def test_unknown_planet_id_raises(self, turn_load_service):
        with pytest.raises(NotFoundError, match="No planet id"):
            turn_load_service.get_planet_from_turn(628580, 1, 111, 999999999)


class TestTurnStoreKeyAndIsTurnStored:
    def test_turn_store_key_format(self) -> None:
        assert turn_store_key(628580, 1, 111) == "games/628580/1/turns/111"

    def test_is_turn_stored_false_when_missing(self, turn_load_service) -> None:
        assert turn_load_service.is_turn_stored(628580, 1, 999) is False

    def test_is_turn_stored_true_when_present(self, turn_load_service) -> None:
        assert turn_load_service.is_turn_stored(628580, 1, 111) is True


class TestStoreArchiveTurnIfMissing:
    def test_writes_turn_when_missing(self, turn_rst) -> None:
        backend = MemoryAssetBackend(initial={})
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            backend.put("games/628580/info", json.load(f))
        _, turns, _, _, _, _, _ = build_service_stack(backend)
        archive_turn = ArchiveTurnFile(player_slot=1, turn_number=50, rst=copy.deepcopy(turn_rst))
        archive_turn.rst["settings"]["turn"] = 50
        archive_turn.rst["game"]["id"] = 628580

        assert turns.store_archive_turn_if_missing(628580, archive_turn) is True
        backend.get("games/628580/1/turns/50")

    def test_skips_when_already_stored(self, seeded_backend, turn_rst) -> None:
        _, turns, _, _, _, _, _ = build_service_stack(seeded_backend)
        archive_turn = ArchiveTurnFile(player_slot=1, turn_number=111, rst=turn_rst)
        assert turns.store_archive_turn_if_missing(628580, archive_turn) is False

    def test_rejects_settings_turn_mismatch(self, turn_rst) -> None:
        backend = MemoryAssetBackend(initial={})
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            backend.put("games/628580/info", json.load(f))
        _, turns, _, _, _, _, _ = build_service_stack(backend)
        rst = copy.deepcopy(turn_rst)
        rst["settings"]["turn"] = 42
        archive_turn = ArchiveTurnFile(player_slot=1, turn_number=50, rst=rst)

        with pytest.raises(ValidationError, match="^Loadall archive turn settings.turn"):
            turns.store_archive_turn_if_missing(628580, archive_turn)
        with pytest.raises(NotFoundError):
            backend.get("games/628580/1/turns/50")

    def test_rejects_game_id_mismatch(self, turn_rst) -> None:
        backend = MemoryAssetBackend(initial={})
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            backend.put("games/628580/info", json.load(f))
        _, turns, _, _, _, _, _ = build_service_stack(backend)
        rst = copy.deepcopy(turn_rst)
        rst["settings"]["turn"] = 50
        rst["game"]["id"] = 999999
        archive_turn = ArchiveTurnFile(player_slot=1, turn_number=50, rst=rst)

        with pytest.raises(ValidationError, match="^Loadall archive turn game.id"):
            turns.store_archive_turn_if_missing(628580, archive_turn)
        with pytest.raises(NotFoundError):
            backend.get("games/628580/1/turns/50")

    def test_accepts_game_turn_different_from_archive_turn(self, turn_rst) -> None:
        backend = MemoryAssetBackend(initial={})
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            backend.put("games/628580/info", json.load(f))
        _, turns, _, _, _, _, _ = build_service_stack(backend)
        rst = copy.deepcopy(turn_rst)
        rst["settings"]["turn"] = 50
        rst["game"]["id"] = 628580
        rst["game"]["turn"] = 111
        archive_turn = ArchiveTurnFile(player_slot=1, turn_number=50, rst=rst)

        assert turns.store_archive_turn_if_missing(628580, archive_turn) is True
        stored = backend.get("games/628580/1/turns/50")
        assert stored["game"]["turn"] == 111
        assert stored["settings"]["turn"] == 50


class TestMalformedTurnStoreData:
    def test_turn_info_non_dict_raises_validation(self):
        backend = MemoryAssetBackend(initial={})
        backend.put("games/1/1/turns/1", "just a string")
        _, turns, _, _, _, _, _ = build_service_stack(backend)
        with pytest.raises(ValidationError, match="Expected JSON object"):
            turns.get_turn_info(1, 1, 1)

    def test_turn_info_shape_error_includes_field_detail(self, turn_rst):
        backend = MemoryAssetBackend(initial={})
        historical = copy.deepcopy(turn_rst)
        del historical["settings"]["allplanetsvisible"]
        backend.put("games/1/1/turns/1", historical)
        _, turns, _, _, _, _, _ = build_service_stack(backend)
        with pytest.raises(ValidationError, match="settings\\.allplanetsvisible"):
            turns.get_turn_info(1, 1, 1)


class FakePlanetsNu:
    def __init__(self, load_payload: dict, *, login_returns: str = "fake-api-key") -> None:
        self._load_payload = load_payload
        self._login_returns = login_returns
        self.login_calls: list[tuple[str, str]] = []
        self.load_calls: list[int] = []
        self.load_turn_calls: list[tuple[int, int | None, int]] = []

    def login(self, username: str, password: str) -> str:
        self.login_calls.append((username, password))
        return self._login_returns

    def load_game_info(self, game_id: int) -> dict:
        self.load_calls.append(game_id)
        return copy.deepcopy(self._load_payload)

    def load_turn(
        self, *, game_id: int, turn: int | None, player_id: int, api_key: str | None = None
    ):
        self.load_turn_calls.append((game_id, turn, player_id))
        raise AssertionError("load_turn must be overridden when used")


class FakePlanetsNuWithTurn(FakePlanetsNu):
    def __init__(self, load_payload: dict, rst_payload: dict, **kwargs) -> None:
        super().__init__(load_payload, **kwargs)
        self._rst = rst_payload

    def load_turn(
        self, *, game_id: int, turn: int | None, player_id: int, api_key: str | None = None
    ):
        self.load_turn_calls.append((game_id, turn, player_id))
        return {"success": True, "rst": copy.deepcopy(self._rst)}


class FakePlanetsNuWithTurnByUpstreamTurn(FakePlanetsNu):
    def __init__(
        self, load_payload: dict, rst_by_upstream_turn: dict[int | None, dict], **kwargs
    ) -> None:
        super().__init__(load_payload, **kwargs)
        self._rst_by_upstream_turn = rst_by_upstream_turn

    def load_turn(
        self, *, game_id: int, turn: int | None, player_id: int, api_key: str | None = None
    ):
        self.load_turn_calls.append((game_id, turn, player_id))
        if turn not in self._rst_by_upstream_turn:
            return {"success": False, "error": f"No stub for turn={turn!r}"}
        return {"success": True, "rst": copy.deepcopy(self._rst_by_upstream_turn[turn])}


class TestEnsureTurnLoaded:
    def test_returns_stored_turn_without_calling_planets(self, seeded_backend, turn_rst):
        _, turns, _, _, _, _, _ = build_service_stack(seeded_backend)
        planets = FakePlanetsNuWithTurn({}, turn_rst)
        params = RefreshGameInfoParams(username="player1", password="x")
        ti = turns.ensure_turn_loaded(628580, 1, 111, params, planets)
        assert isinstance(ti, TurnInfo)
        assert ti.settings.turn == 111
        assert planets.load_turn_calls == []

    def test_allows_empty_username_when_turn_already_stored(self, seeded_backend, turn_rst):
        _, turns, _, _, _, _, _ = build_service_stack(seeded_backend)
        planets = FakePlanetsNuWithTurn({}, turn_rst)
        params = RefreshGameInfoParams(username="")
        ti = turns.ensure_turn_loaded(628580, 1, 111, params, planets)
        assert ti.settings.turn == 111
        assert planets.load_turn_calls == []

    def test_closed_game_player_latest_turn_loads_explicitly(self, turn_rst):
        backend = MemoryAssetBackend(initial={})
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            backend.put("games/628580/info", json.load(f))
        _, turns, _, _, _, _, _ = build_service_stack(backend)
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            info = json.load(f)
        planets = FakePlanetsNuWithTurn(info, turn_rst)
        backend.put("credentials/accounts/player1/api_key", "k")
        params = RefreshGameInfoParams(username="player1")
        ti = turns.ensure_turn_loaded(628580, 1, 111, params, planets)
        assert ti.settings.turn == 111
        assert planets.load_turn_calls == [(628580, 111, 1)]
        backend.get("games/628580/1/turns/111")

    def test_ensure_turn_stored_reports_a_fetch_and_reads_nothing_back(self, turn_rst):
        backend = MemoryAssetBackend(initial={})
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            info = json.load(f)
        backend.put("games/628580/info", info)
        _, turns, _, _, _, _, _ = build_service_stack(backend)
        planets = FakePlanetsNuWithTurn(info, turn_rst)
        backend.put("credentials/accounts/player1/api_key", "k")
        params = RefreshGameInfoParams(username="player1")

        assert turns.ensure_turn_stored(628580, 1, 111, params, planets) is True
        assert turns.ensure_turn_stored(628580, 1, 111, params, planets) is False
        assert planets.load_turn_calls == [(628580, 111, 1)]

    def test_fetches_with_pseudo_perspective_zero(self, turn_rst):
        backend = MemoryAssetBackend(initial={})
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            backend.put("games/628580/info", json.load(f))
        _, turns, _, _, _, _, _ = build_service_stack(backend)
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            info = json.load(f)
        planets = FakePlanetsNuWithTurn(info, turn_rst)
        backend.put("credentials/accounts/host/api_key", "k")
        params = RefreshGameInfoParams(username="host")
        ti = turns.ensure_turn_loaded(628580, 0, 111, params, planets)
        assert ti.settings.turn == 111
        assert planets.load_turn_calls == [(628580, None, 0)]
        backend.get("games/628580/0/turns/111")

    def test_fetches_historical_spectator_turn_with_explicit_turn(self, turn_rst):
        backend = MemoryAssetBackend(initial={})
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            backend.put("games/628580/info", json.load(f))
        _, turns, _, _, _, _, _ = build_service_stack(backend)
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            info = json.load(f)
        historical = copy.deepcopy(turn_rst)
        historical["settings"]["turn"] = 110
        historical["game"]["turn"] = 110
        planets = FakePlanetsNuWithTurn(info, historical)
        backend.put("credentials/accounts/host/api_key", "k")
        params = RefreshGameInfoParams(username="host")
        ti = turns.ensure_turn_loaded(628580, 0, 110, params, planets)
        assert ti.settings.turn == 110
        assert planets.load_turn_calls == [(628580, 110, 0)]
        backend.get("games/628580/0/turns/110")

    def test_rejects_wrong_turn_from_turnless_spectator_load_without_storing(self, turn_rst):
        backend = MemoryAssetBackend(initial={})
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            backend.put("games/628580/info", json.load(f))
        bad = copy.deepcopy(turn_rst)
        bad["settings"]["turn"] = 110
        bad["game"]["turn"] = 110
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            info = json.load(f)
        planets = FakePlanetsNuWithTurnByUpstreamTurn(info, {None: bad, 111: bad})
        backend.put("credentials/accounts/host/api_key", "k")
        params = RefreshGameInfoParams(username="host")
        _, turns, _, _, _, _, _ = build_service_stack(backend)
        with pytest.raises(UpstreamPlanetsError, match="settings.turn"):
            turns.ensure_turn_loaded(628580, 0, 111, params, planets)
        assert planets.load_turn_calls == [(628580, None, 0), (628580, 111, 0)]
        with pytest.raises(NotFoundError):
            backend.get("games/628580/0/turns/111")

    def test_retries_turnless_spectator_load_with_explicit_turn_when_game_info_stale(
        self, turn_rst
    ):
        backend = MemoryAssetBackend(initial={})
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            backend.put("games/628580/info", json.load(f))
        newer = copy.deepcopy(turn_rst)
        newer["settings"]["turn"] = 112
        newer["game"]["turn"] = 112
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            info = json.load(f)
        planets = FakePlanetsNuWithTurnByUpstreamTurn(info, {None: newer, 111: turn_rst})
        backend.put("credentials/accounts/host/api_key", "k")
        params = RefreshGameInfoParams(username="host")
        _, turns, _, _, _, _, _ = build_service_stack(backend)
        ti = turns.ensure_turn_loaded(628580, 0, 111, params, planets)
        assert ti.settings.turn == 111
        assert planets.load_turn_calls == [(628580, None, 0), (628580, 111, 0)]
        backend.get("games/628580/0/turns/111")

    def test_rejects_mismatched_settings_turn_without_storing(self, turn_rst):
        backend = MemoryAssetBackend(initial={})
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            backend.put("games/628580/info", json.load(f))
        bad = copy.deepcopy(turn_rst)
        bad["settings"]["turn"] = 42
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            info = json.load(f)
        planets = FakePlanetsNuWithTurn(info, bad)
        backend.put("credentials/accounts/player1/api_key", "k")
        params = RefreshGameInfoParams(username="player1")
        _, turns, _, _, _, _, _ = build_service_stack(backend)
        with pytest.raises(UpstreamPlanetsError, match="^Load turn response settings.turn"):
            turns.ensure_turn_loaded(628580, 1, 111, params, planets)
        with pytest.raises(NotFoundError):
            backend.get("games/628580/1/turns/111")

    def test_rejects_mismatched_game_id_without_storing(self, turn_rst):
        backend = MemoryAssetBackend(initial={})
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            backend.put("games/628580/info", json.load(f))
        bad = copy.deepcopy(turn_rst)
        bad["game"]["id"] = 999999
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            info = json.load(f)
        planets = FakePlanetsNuWithTurn(info, bad)
        backend.put("credentials/accounts/player1/api_key", "k")
        params = RefreshGameInfoParams(username="player1")
        _, turns, _, _, _, _, _ = build_service_stack(backend)
        with pytest.raises(UpstreamPlanetsError, match="^Load turn response game.id"):
            turns.ensure_turn_loaded(628580, 1, 111, params, planets)
        with pytest.raises(NotFoundError):
            backend.get("games/628580/1/turns/111")

    def test_requires_password_when_no_key(self, turn_rst):
        backend = MemoryAssetBackend(initial={})
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            backend.put("games/628580/info", json.load(f))
        _, turns, _, _, _, _, _ = build_service_stack(backend)
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            info = json.load(f)
        planets = FakePlanetsNuWithTurn(info, turn_rst)
        params = RefreshGameInfoParams(username="player1")
        with pytest.raises(LoginCredentialsRequiredError):
            turns.ensure_turn_loaded(628580, 1, 42, params, planets)
        assert planets.load_turn_calls == []

    def test_rejects_empty_username_when_turn_missing(self, turn_rst):
        backend = MemoryAssetBackend(initial={})
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            backend.put("games/628580/info", json.load(f))
        _, turns, _, _, _, _, _ = build_service_stack(backend)
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            info = json.load(f)
        planets = FakePlanetsNuWithTurn(info, turn_rst)
        params = RefreshGameInfoParams(username="")
        with pytest.raises(LoginCredentialsRequiredError, match="not already in storage"):
            turns.ensure_turn_loaded(628580, 1, 111, params, planets)
        assert planets.load_turn_calls == []
        with pytest.raises(NotFoundError):
            backend.get("games/628580/1/turns/111")

    def test_invalidates_key_and_raises_when_loadturn_rejects_apikey(self, turn_rst):
        backend = MemoryAssetBackend(initial={})
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            backend.put("games/628580/info", json.load(f))
        _, turns, _, _, _, credentials, _ = build_service_stack(backend)
        credentials.store_api_key("player1", "stale-key")
        with open(ASSETS_DIR / "game_info_sample.json") as f:
            info = json.load(f)

        class FakePlanetsNuRejectedKey(FakePlanetsNu):
            def load_turn(
                self,
                *,
                game_id: int,
                turn: int | None,
                player_id: int,
                api_key: str | None = None,
            ):
                self.load_turn_calls.append((game_id, turn, player_id))
                return {"success": False, "error": "Invalid apikey"}

        planets = FakePlanetsNuRejectedKey(info)
        params = RefreshGameInfoParams(username="player1")
        with pytest.raises(
            LoginCredentialsRequiredError,
            match="Stored account API key was rejected",
        ):
            turns.ensure_turn_loaded(628580, 1, 111, params, planets)
        assert planets.load_turn_calls == [(628580, 111, 1)]
        assert credentials.probe("player1") is False
        with pytest.raises(NotFoundError):
            backend.get("games/628580/1/turns/111")


GAME_ID = 628580
# 691384-shaped: N=5, the first full host has not run (game.turn 1).
ACCELERATED_TURNS = 5
OPEN_ACCELERATED_PLAYER_TURNS = (4, 1, 5)


def _open_accelerated_game_info() -> dict:
    return accelerated_game_info_json(
        accelerated_turns=ACCELERATED_TURNS, game_turn=1, player_turns=OPEN_ACCELERATED_PLAYER_TURNS
    )


def _accelerated_turn_rst(turn_rst: dict, turn_number: int) -> dict:
    """A turn ``turn_number`` rst from inside accelerated start, where game.turn is 1."""
    return accelerated_turn_json(
        turn_rst, turn_number=turn_number, game_turn=1, accelerated_turns=ACCELERATED_TURNS
    )


def _open_accelerated_turns(
    rst_by_upstream_turn: dict[int | None, dict],
) -> tuple[MemoryAssetBackend, TurnLoadService, FakePlanetsNuWithTurnByUpstreamTurn]:
    info = _open_accelerated_game_info()
    backend = MemoryAssetBackend(initial={})
    backend.put(f"games/{GAME_ID}/info", info)
    backend.put("credentials/accounts/player1/api_key", "k")
    _, turns, _, _, _, _, _ = build_service_stack(backend)
    return backend, turns, FakePlanetsNuWithTurnByUpstreamTurn(info, rst_by_upstream_turn)


class TestEnsureTurnLoadedDuringAcceleratedStart:
    params = RefreshGameInfoParams(username="player1")

    def test_player_latest_turn_loads_turnless(self, turn_rst) -> None:
        rst = _accelerated_turn_rst(turn_rst, 4)
        backend, turns, planets = _open_accelerated_turns({None: rst})

        loaded = turns.ensure_turn_loaded(GAME_ID, 1, 4, self.params, planets)

        assert loaded.settings.turn == 4
        assert planets.load_turn_calls == [(GAME_ID, None, 1)]
        backend.get(f"games/{GAME_ID}/1/turns/4")

    def test_player_earlier_accelerated_turn_loads_explicitly(self, turn_rst) -> None:
        _, turns, planets = _open_accelerated_turns({3: _accelerated_turn_rst(turn_rst, 3)})

        turns.ensure_turn_loaded(GAME_ID, 1, 3, self.params, planets)

        assert planets.load_turn_calls == [(GAME_ID, 3, 1)]

    @pytest.mark.parametrize("turn_number", [2, 3, 4, 5])
    def test_turns_up_to_n_validate_with_game_turn_one(self, turn_rst, turn_number) -> None:
        rst = _accelerated_turn_rst(turn_rst, turn_number)
        backend, turns, planets = _open_accelerated_turns({None: rst, turn_number: rst})

        loaded = turns.ensure_turn_loaded(GAME_ID, 3, turn_number, self.params, planets)

        assert loaded.settings.turn == turn_number
        assert loaded.game.turn == 1
        backend.get(f"games/{GAME_ID}/3/turns/{turn_number}")

    def test_retries_turnless_player_load_explicitly_when_upstream_is_newer(self, turn_rst) -> None:
        backend, turns, planets = _open_accelerated_turns(
            {None: _accelerated_turn_rst(turn_rst, 5), 4: _accelerated_turn_rst(turn_rst, 4)}
        )

        loaded = turns.ensure_turn_loaded(GAME_ID, 1, 4, self.params, planets)

        assert loaded.settings.turn == 4
        assert planets.load_turn_calls == [(GAME_ID, None, 1), (GAME_ID, 4, 1)]
        backend.get(f"games/{GAME_ID}/1/turns/4")


def _closed_accelerated_info() -> dict:
    """N=5, closed: the first full host has run."""
    return accelerated_game_info_json(
        accelerated_turns=ACCELERATED_TURNS,
        game_turn=ACCELERATED_TURNS + 2,
        player_turns=(ACCELERATED_TURNS,) * 3,
    )


def _host_processed_turn_n_rst(turn_rst: dict) -> dict:
    return accelerated_turn_json(
        turn_rst,
        turn_number=ACCELERATED_TURNS,
        game_turn=ACCELERATED_TURNS,
        accelerated_turns=ACCELERATED_TURNS,
    )


def _turns_over_info(
    info: dict,
    *,
    on_turn_stored=None,
) -> tuple[MemoryAssetBackend, TurnLoadService, StoredTurnInfoReader]:
    """The turn loader over ``info``, a TurnInfo cache and a stored player1 API key."""
    backend = MemoryAssetBackend(initial={})
    backend.put(f"games/{GAME_ID}/info", info)
    backend.put("credentials/accounts/player1/api_key", "k")
    credentials = CredentialService(backend)
    reader = StoredTurnInfoReader(backend, TurnInfoCache())
    turns = TurnLoadService(
        backend,
        credentials,
        GameService(backend, credentials),
        stored_turns=reader,
        on_turn_stored=on_turn_stored,
    )
    return backend, turns, reader


class TestSupersededPreHostTurnN:
    params = RefreshGameInfoParams(username="player1")
    turn_key = f"games/{GAME_ID}/1/turns/{ACCELERATED_TURNS}"

    def test_explicit_load_of_pre_host_n_is_rejected_and_not_stored(self, turn_rst) -> None:
        info = _closed_accelerated_info()
        backend, turns, _ = _turns_over_info(info)
        planets = FakePlanetsNuWithTurnByUpstreamTurn(
            info, {ACCELERATED_TURNS: _accelerated_turn_rst(turn_rst, ACCELERATED_TURNS)}
        )

        with pytest.raises(PreHostTurnRejectedError, match="pre-host"):
            turns.ensure_turn_loaded(GAME_ID, 1, ACCELERATED_TURNS, self.params, planets)

        assert planets.load_turn_calls == [(GAME_ID, ACCELERATED_TURNS, 1)]
        with pytest.raises(NotFoundError):
            backend.get(self.turn_key)

    def test_late_turnless_rejection_retries_explicitly_and_stores_post_host_n(
        self, turn_rst
    ) -> None:
        backend, turns, reader = _turns_over_info(_open_accelerated_game_info())
        pre_host = _accelerated_turn_rst(turn_rst, ACCELERATED_TURNS)
        host_processed = _host_processed_turn_n_rst(turn_rst)

        class HostRunsDuringTheLoad(FakePlanetsNu):
            def load_turn(self, *, game_id, turn, player_id, api_key=None):
                self.load_turn_calls.append((game_id, turn, player_id))
                if turn is None:
                    backend.put(f"games/{GAME_ID}/info", _closed_accelerated_info())
                    reader.record_game_info_write(GAME_ID)
                    return {"success": True, "rst": copy.deepcopy(pre_host)}
                return {"success": True, "rst": copy.deepcopy(host_processed)}

        planets = HostRunsDuringTheLoad({})

        loaded = turns.ensure_turn_loaded(GAME_ID, 3, ACCELERATED_TURNS, self.params, planets)

        assert loaded.game.turn == ACCELERATED_TURNS
        assert planets.load_turn_calls == [(GAME_ID, None, 3), (GAME_ID, ACCELERATED_TURNS, 3)]
        assert backend.get(f"games/{GAME_ID}/3/turns/{ACCELERATED_TURNS}")["game"]["turn"] == (
            ACCELERATED_TURNS
        )

    def test_turnless_store_guard_checks_supersession_once_per_store(
        self, turn_rst, monkeypatch
    ) -> None:
        backend, turns, reader = _turns_over_info(_open_accelerated_game_info())
        rst = _accelerated_turn_rst(turn_rst, ACCELERATED_TURNS)
        checked: list[int] = []
        is_superseded_document = reader.is_superseded_document

        def spy(game_id: int, turn_number: int, turn) -> bool:
            checked.append(turn_number)
            return is_superseded_document(game_id, turn_number, turn)

        monkeypatch.setattr(reader, "is_superseded_document", spy)
        planets = FakePlanetsNuWithTurnByUpstreamTurn({}, {None: rst})

        assert turns.ensure_turn_stored(GAME_ID, 3, ACCELERATED_TURNS, self.params, planets)

        assert checked == [ACCELERATED_TURNS]
        assert planets.load_turn_calls == [(GAME_ID, None, 3)]
        assert backend.get(f"games/{GAME_ID}/3/turns/{ACCELERATED_TURNS}")["game"]["turn"] == 1

    def test_explicit_retry_that_is_still_pre_host_is_rejected_without_another_retry(
        self, turn_rst
    ) -> None:
        backend, turns, reader = _turns_over_info(_open_accelerated_game_info())
        pre_host = _accelerated_turn_rst(turn_rst, ACCELERATED_TURNS)

        class HostRunsDuringTheLoad(FakePlanetsNu):
            def load_turn(self, *, game_id, turn, player_id, api_key=None):
                self.load_turn_calls.append((game_id, turn, player_id))
                if turn is None:
                    backend.put(f"games/{GAME_ID}/info", _closed_accelerated_info())
                    reader.record_game_info_write(GAME_ID)
                return {"success": True, "rst": copy.deepcopy(pre_host)}

        planets = HostRunsDuringTheLoad({})

        with pytest.raises(PreHostTurnRejectedError, match="pre-host"):
            turns.ensure_turn_loaded(GAME_ID, 3, ACCELERATED_TURNS, self.params, planets)

        assert planets.load_turn_calls == [(GAME_ID, None, 3), (GAME_ID, ACCELERATED_TURNS, 3)]
        with pytest.raises(NotFoundError):
            backend.get(f"games/{GAME_ID}/3/turns/{ACCELERATED_TURNS}")

    def test_overwriting_a_hidden_n_fires_the_hook_with_the_new_document_present(
        self, turn_rst
    ) -> None:
        seen_in_hook: list[int] = []
        info = _closed_accelerated_info()
        backend, turns, reader = _turns_over_info(
            info,
            on_turn_stored=lambda write: seen_in_hook.append(
                reader.get_turn_info(write.game_id, write.perspective, write.turn_number).game.turn
            ),
        )
        planets = FakePlanetsNuWithTurnByUpstreamTurn(
            info, {ACCELERATED_TURNS: _host_processed_turn_n_rst(turn_rst)}
        )
        backend.put(self.turn_key, _accelerated_turn_rst(turn_rst, ACCELERATED_TURNS))
        assert turns.is_turn_stored(GAME_ID, 1, ACCELERATED_TURNS) is False

        loaded = turns.ensure_turn_loaded(GAME_ID, 1, ACCELERATED_TURNS, self.params, planets)

        assert loaded.game.turn == ACCELERATED_TURNS
        assert planets.load_turn_calls == [(GAME_ID, ACCELERATED_TURNS, 1)]
        assert seen_in_hook == [ACCELERATED_TURNS]
        assert turns.is_turn_stored(GAME_ID, 1, ACCELERATED_TURNS) is True

    def test_archive_import_of_post_host_n_over_a_hidden_one_stores_it(self, turn_rst) -> None:
        backend, turns, _ = _turns_over_info(_closed_accelerated_info())
        backend.put(self.turn_key, _accelerated_turn_rst(turn_rst, ACCELERATED_TURNS))
        archive_turn = ArchiveTurnFile(
            player_slot=1,
            turn_number=ACCELERATED_TURNS,
            rst=_host_processed_turn_n_rst(turn_rst),
        )

        assert turns.store_archive_turn_if_missing(GAME_ID, archive_turn) is True
        assert backend.get(self.turn_key)["game"]["turn"] == ACCELERATED_TURNS
        assert turns.get_turn_info(GAME_ID, 1, ACCELERATED_TURNS).game.turn == ACCELERATED_TURNS


def _turn_load_over(storage) -> tuple[TurnLoadService, StoredTurnInfoReader]:
    credentials = CredentialService(storage)
    reader = StoredTurnInfoReader(storage)
    turns = TurnLoadService(
        storage, credentials, GameService(storage, credentials), stored_turns=reader
    )
    return turns, reader


class TestStoredTurnSettings:
    def test_settings_cache_hits_once_filled(self, turn_rst):
        storage = MagicMock()
        storage.get.return_value = turn_rst
        reader = StoredTurnInfoReader(storage)

        first = reader.settings(628580, 1, 111)
        second = reader.settings(628580, 1, 111)

        assert first.turn == 111
        assert second is first
        storage.get.assert_called_once_with("games/628580/1/turns/111")

    def test_turn_store_evicts_cached_settings(self, seeded_backend, turn_rst):
        turns, reader = _turn_load_over(seeded_backend)
        assert (
            reader.settings(628580, 1, 111).acceleratedturns
            == turn_rst["settings"]["acceleratedturns"]
        )
        rewritten = copy.deepcopy(turn_rst)
        rewritten["settings"]["acceleratedturns"] = turn_rst["settings"]["acceleratedturns"] + 7

        turns._store_turn_rst(628580, 1, 111, rewritten, turn=turn_info_from_json(rewritten))

        assert (
            reader.settings(628580, 1, 111).acceleratedturns
            == rewritten["settings"]["acceleratedturns"]
        )

    def test_not_found_is_not_cached(self, turn_rst):
        storage = MagicMock()
        storage.get.side_effect = [NotFoundError("games/628580/1/turns/111"), turn_rst]
        reader = StoredTurnInfoReader(storage)

        with pytest.raises(NotFoundError):
            reader.settings(628580, 1, 111)

        assert reader.settings(628580, 1, 111).turn == 111
        assert storage.get.call_count == 2

    def test_game_info_write_rebuilds_backfilled_turn_and_settings(self, historical_backend):
        turn_info_cache = TurnInfoCache()
        reader = StoredTurnInfoReader(historical_backend, turn_info_cache)
        games = GameService(
            historical_backend,
            on_game_info_refreshed=lambda game_id, _previous, _updated: (
                reader.record_game_info_write(game_id)
            ),
        )
        assert reader.get_turn_info(628580, 1, 50).settings.allplanetsvisible is False
        assert reader.settings(628580, 1, 50).allplanetsvisible is False

        _refresh_with_all_planets_visible(games, historical_backend)

        assert reader.get_turn_info(628580, 1, 50).settings.allplanetsvisible is True
        assert reader.settings(628580, 1, 50).allplanetsvisible is True

    def test_stack_game_info_refresh_rebuilds_backfilled_turn(self, historical_backend):
        games, turns, _, _, _, _, _ = build_service_stack(historical_backend)
        assert turns.get_turn_info(628580, 1, 50).settings.allplanetsvisible is False

        _refresh_with_all_planets_visible(games, historical_backend)

        assert turns.get_turn_info(628580, 1, 50).settings.allplanetsvisible is True


@pytest.fixture
def historical_backend(turn_rst) -> MemoryAssetBackend:
    """Game 628580 info hiding all planets, and a turn-50 snapshot missing that setting."""
    with open(ASSETS_DIR / "game_info_sample.json") as f:
        game_info = json.load(f)
    game_info["settings"]["allplanetsvisible"] = False
    backend = MemoryAssetBackend(initial={})
    backend.put("games/628580/info", game_info)
    historical = copy.deepcopy(turn_rst)
    del historical["settings"]["allplanetsvisible"]
    backend.put("games/628580/1/turns/50", historical)
    return backend


def _refresh_with_all_planets_visible(games: GameService, backend: MemoryAssetBackend) -> None:
    refreshed = copy.deepcopy(backend.get("games/628580/info"))
    refreshed["settings"]["allplanetsvisible"] = True
    games.refresh_game_info(
        628580,
        RefreshGameInfoParams(username="player1", password="secret"),
        FakePlanetsNu(refreshed),
    )
