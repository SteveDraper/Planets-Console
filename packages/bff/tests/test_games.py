"""Unit tests for BFF games list route."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from api.config import ApiConfig
from api.config import set_config as set_api_config
from api.errors import UpstreamPlanetsError
from api.planets_nu import PlanetsNuClient
from api.services.game_service import clear_sector_title_cache
from api.storage_factory import clear_backend_cache, get_storage
from bff.app import app
from bff.config import BffConfig
from bff.config import set_config as set_bff_config
from bff.diagnostics_buffer import get_diagnostics_buffer
from fastapi.testclient import TestClient

client = TestClient(app)

ASSETS_DIR = Path(__file__).resolve().parent.parent.parent / "api" / "api" / "storage" / "assets"


@pytest.fixture(autouse=True)
def _reset_storage():
    clear_backend_cache()
    clear_sector_title_cache()
    set_bff_config(BffConfig())
    get_diagnostics_buffer().clear()
    set_api_config(
        ApiConfig(
            storage_backend="ephemeral",
            storage_asset_path=None,
            include_dummy_data=False,
        )
    )
    yield
    clear_backend_cache()


def test_list_games_empty_when_no_games_path():
    """GET /games returns empty list when store has no `games` node."""
    response = client.get("/games")
    assert response.status_code == 200
    assert response.json() == {"games": []}


def test_list_games_returns_child_ids():
    """GET /games returns shallow children of store path `games` as id objects."""
    storage = get_storage()
    storage.put("games/628580/info", {"stub": True})
    storage.put("games/999/1/turns/1", {"stub": True})
    response = client.get("/games")
    assert response.status_code == 200
    data = response.json()
    assert "games" in data
    ids = {g["id"] for g in data["games"]}
    assert ids == {"628580", "999"}
    for g in data["games"]:
        assert "id" in g
        assert set(g.keys()) <= {"id", "sectorName"}


def test_list_games_includes_sector_name_when_cached_info_has_title():
    """Each game may include sectorName from stored `games/{id}/info` when present."""
    storage = get_storage()
    with open(ASSETS_DIR / "game_info_sample.json") as f:
        storage.put("games/628580/info", json.load(f))
    response = client.get("/games")
    assert response.status_code == 200
    games = response.json()["games"]
    hit = next(g for g in games if g["id"] == "628580")
    assert hit.get("sectorName") == "Serada 9 Sector"


def test_list_games_does_not_re_read_info_when_sector_titles_are_cached():
    """Second list uses the in-process sector title cache (no N store reads per game)."""
    storage = get_storage()
    with open(ASSETS_DIR / "game_info_sample.json") as f:
        payload = json.load(f)
    storage.put("games/111/info", payload)
    storage.put("games/222/info", payload)

    info_reads: list[str] = []
    original_get = storage.get

    def counting_get(path: str) -> object:
        if path.startswith("games/") and path.endswith("/info"):
            info_reads.append(path)
        return original_get(path)

    with patch.object(storage, "get", counting_get):
        r1 = client.get("/games")
        r2 = client.get("/games")

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert info_reads == ["games/111/info", "games/222/info"]


@patch("bff.core_client.PlanetsNuClient")
def test_post_game_info_refresh_with_cached_key(mock_pc_class):
    """POST /games/{id}/info delegates to Core refresh; Planets client is used for loadinfo."""
    with open(ASSETS_DIR / "game_info_sample.json") as f:
        sample = json.load(f)
    mock_instance = mock_pc_class.from_config.return_value
    mock_instance.load_game_info.return_value = sample

    storage = get_storage()
    storage.put("credentials/accounts/player1/api_key", "cached-key")

    response = client.post(
        "/games/628580/info",
        json={"operation": "refresh", "params": {"username": "player1"}},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["game"]["id"] == 628580
    assert "diagnostics" not in data
    mock_instance.load_game_info.assert_called_once_with(628580)
    mock_instance.login.assert_not_called()


@patch("bff.core_client.PlanetsNuClient")
def test_post_game_info_refresh_401_without_credentials(mock_pc_class):
    mock_pc_class.from_config.return_value = object()
    response = client.post(
        "/games/628580/info",
        json={"operation": "refresh", "params": {"username": "nobody"}},
    )
    assert response.status_code == 401


@patch("bff.core_client.PlanetsNuClient")
def test_post_turns_ensure_uses_loadturn_when_missing(mock_pc_class):
    with open(ASSETS_DIR / "turn_sample.json") as f:
        rst = json.load(f)
    mock_instance = mock_pc_class.from_config.return_value
    mock_instance.load_turn.return_value = {"success": True, "rst": rst}

    storage = get_storage()
    with open(ASSETS_DIR / "game_info_sample.json") as f:
        storage.put("games/628580/info", json.load(f))
    storage.put("credentials/accounts/player1/api_key", "cached-key")

    response = client.post(
        "/games/628580/turns/ensure",
        json={
            "turn": 111,
            "perspective": 1,
            "username": "player1",
        },
    )
    assert response.status_code == 200
    mock_instance.load_turn.assert_called_once()
    _, kwargs = mock_instance.load_turn.call_args
    assert kwargs["game_id"] == 628580
    assert kwargs["turn"] == 111
    assert kwargs["player_id"] == 1
    storage.get("games/628580/1/turns/111")


@pytest.mark.parametrize(
    ("setting", "field", "default", "chosen"),
    [
        ("backfill-earlier-turns", "backfillEarlierTurns", False, True),
        ("search-effort-level", "searchEffortLevel", "balanced", "thorough"),
    ],
    ids=["backfill-earlier-turns", "search-effort-level"],
)
def test_per_game_setting_matches_core(setting: str, field: str, default: object, chosen: object):
    """The BFF stores one choice per game, and the Core read returns it."""
    storage = get_storage()
    with open(ASSETS_DIR / "game_info_sample.json") as handle:
        storage.put("games/628580/info", json.load(handle))
    from api.app import app as api_app

    core = TestClient(api_app, raise_server_exceptions=False)
    path = f"/games/628580/{setting}"
    core_path = f"/v1/games/628580/{setting}"

    assert client.get(path).json() == {field: default}
    saved = client.put(path, json={field: chosen})
    assert saved.status_code == 200
    assert saved.json() == {field: chosen}
    assert client.get(path).json() == core.get(core_path).json() == {field: chosen}
    info = client.get("/games/628580/info")
    assert field not in info.text


def test_search_effort_level_refuses_an_unknown_level_and_a_missing_game():
    storage = get_storage()
    with open(ASSETS_DIR / "game_info_sample.json") as handle:
        storage.put("games/628580/info", json.load(handle))
    path = "/games/628580/search-effort-level"

    assert client.put(path, json={"searchEffortLevel": "extreme"}).status_code == 422
    assert client.get(path).json() == {"searchEffortLevel": "balanced"}

    missing = "/games/999999/search-effort-level"
    assert client.get(missing).status_code == 404
    assert client.put(missing, json={"searchEffortLevel": "fast"}).status_code == 404


def test_get_stored_game_info():
    """GET /games/{id}/info returns game info from storage without Planets.nu."""
    storage = get_storage()
    with open(ASSETS_DIR / "game_info_sample.json") as f:
        storage.put("games/628580/info", json.load(f))
    response = client.get("/games/628580/info")
    assert response.status_code == 200
    assert response.json()["game"]["id"] == 628580
    assert "diagnostics" not in response.json()


def test_get_stored_game_info_includes_diagnostics_when_requested():
    with open(ASSETS_DIR / "game_info_sample.json") as f:
        get_storage().put("games/628580/info", json.load(f))
    response = client.get("/games/628580/info", params={"includeDiagnostics": "true"})
    assert response.status_code == 200
    assert response.json()["diagnostics"]["name"] == "GET /games/628580/info"


def _accelerated_start_payload(*, game_turn: int) -> dict:
    """Sample game 628580 (N = 3) with players on turns 3, 2, 1 at host turn ``game_turn``."""
    with open(ASSETS_DIR / "game_info_sample.json") as handle:
        payload = json.load(handle)
    payload["game"]["turn"] = game_turn
    payload["settings"]["turn"] = game_turn
    for player, turn in zip(payload["players"], (3, 2, 1), strict=True):
        player["turn"] = turn
    return payload


@pytest.mark.parametrize(
    ("game_turn", "expected"),
    [
        (1, [(0, 1), (1, 3), (2, 2), (3, 1)]),
        (5, [(0, 5), (1, 5), (2, 5), (3, 5)]),
    ],
    ids=["accelerated-start-open", "accelerated-start-closed"],
)
def test_get_stored_game_info_latest_turns(game_turn: int, expected: list[tuple[int, int]]):
    """``latest_turns`` lists the spectator and every slot; players lead only while open."""
    get_storage().put("games/628580/info", _accelerated_start_payload(game_turn=game_turn))

    response = client.get("/games/628580/info")

    assert response.status_code == 200
    assert response.json()["latest_turns"] == [
        {"perspective": perspective, "turn": turn} for perspective, turn in expected
    ]


@patch("bff.core_client.PlanetsNuClient")
def test_post_game_info_refresh_returns_latest_turns(mock_pc_class):
    mock_pc_class.from_config.return_value.load_game_info.return_value = _accelerated_start_payload(
        game_turn=1
    )
    get_storage().put("credentials/accounts/player1/api_key", "cached-key")

    response = client.post(
        "/games/628580/info",
        json={"operation": "refresh", "params": {"username": "player1"}},
    )

    assert response.status_code == 200
    assert [entry["turn"] for entry in response.json()["latest_turns"]] == [1, 3, 2, 1]


def test_bff_league_teams_returns_core_body():
    """GET /games/{id}/league-teams returns the Core directory body unchanged."""
    storage = get_storage()
    with open(ASSETS_DIR / "game_info_sample.json") as handle:
        payload = json.load(handle)
    payload["players"][0]["username"] = "alpha"
    payload["players"][0]["leagueteamid"] = 76
    payload["players"][1]["username"] = "broken"
    payload["players"][1]["leagueteamid"] = 88
    payload["players"][2]["leagueteamid"] = 0
    storage.put("games/628580/info", payload)
    storage.put(
        "league-teams/76",
        {"id": 76, "name": "Die Schattenfalken (The Shadowhawks)"},
    )

    def _fail(self, username: str) -> dict:
        raise UpstreamPlanetsError("Planets.nu load profile request failed.")

    with patch.object(PlanetsNuClient, "load_profile", _fail):
        from api.app import app as api_app

        core = TestClient(api_app, raise_server_exceptions=False)
        bff_response = client.get("/games/628580/league-teams")
        core_response = core.get("/v1/games/628580/league-teams")

    assert bff_response.status_code == 200
    assert core_response.status_code == 200
    assert bff_response.json() == core_response.json()
    assert bff_response.json() == {
        "teams": [
            {"id": 76, "name": "Die Schattenfalken (The Shadowhawks)"},
            {"id": 88, "name": None},
        ]
    }


def _put_sample_game_info(*, status: int | None = None) -> None:
    storage = get_storage()
    with open(ASSETS_DIR / "game_info_sample.json") as f:
        payload = json.load(f)
    if status is not None:
        payload["game"]["status"] = status
    storage.put("games/628580/info", payload)


def test_viewpoint_eligibility_requires_username():
    _put_sample_game_info()
    response = client.get("/games/628580/viewpoint-eligibility")
    assert response.status_code == 422


def test_viewpoint_eligibility_rejects_empty_username():
    _put_sample_game_info()
    response = client.get("/games/628580/viewpoint-eligibility?username=")
    assert response.status_code == 422


def test_viewpoint_eligibility_response_field_is_sorted_perspectives():
    """JSON field is `perspectives`; values are sorted ints."""
    _put_sample_game_info()
    response = client.get("/games/628580/viewpoint-eligibility?username=nobody")
    assert response.status_code == 200
    body = response.json()
    assert "perspectives" in body
    slots = body["perspectives"]
    assert isinstance(slots, list)
    assert all(isinstance(slot, int) for slot in slots)
    assert slots == sorted(slots)


def test_viewpoint_eligibility_username_query_does_not_collide():
    """Two usernames on the same stored game produce independent response bodies."""
    _put_sample_game_info(status=1)
    first = client.get("/games/628580/viewpoint-eligibility?username=arlowat")
    second = client.get("/games/628580/viewpoint-eligibility?username=nobody")
    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json() != second.json()


def test_get_stored_turn_perspectives():
    """GET /games/{id}/turns/{turn}/stored-perspectives lists slots with stored turn data."""
    storage = get_storage()
    with open(ASSETS_DIR / "turn_sample.json") as f:
        storage.put("games/628580/1/turns/111", json.load(f))
    response = client.get("/games/628580/turns/111/stored-perspectives")
    assert response.status_code == 200
    assert response.json() == {"perspectives": [1]}


def test_get_load_all_turns_status_incomplete():
    storage = get_storage()
    with open(ASSETS_DIR / "game_info_sample.json") as f:
        storage.put("games/628580/info", json.load(f))
    response = client.get("/games/628580/turns/load-all-status?username=player1")
    assert response.status_code == 200
    body = response.json()
    assert body["complete"] is False
    assert body["is_game_finished"] is True
    assert body["latest_turn"] == 111


@patch("bff.core_client.PlanetsNuClient")
def test_post_load_all_turns_stream_finished_game(mock_pc_class):
    import io
    import zipfile

    storage = get_storage()
    with open(ASSETS_DIR / "game_info_sample.json") as f:
        info_payload = json.load(f)
    info_payload["game"]["turn"] = 1
    info_payload["settings"]["turn"] = 1
    info_payload["players"] = info_payload["players"][:1]
    storage.put("games/628580/info", info_payload)
    storage.put("credentials/accounts/player1/api_key", "cached-key")

    with open(ASSETS_DIR / "turn_sample.json") as f:
        archive_rst = json.load(f)
    archive_rst["settings"]["turn"] = 1
    archive_rst["game"]["id"] = 628580
    archive_rst["game"]["turn"] = 1

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("player1-turn1.trn", json.dumps(archive_rst))
    mock_instance = mock_pc_class.from_config.return_value
    mock_instance.load_game_info.return_value = info_payload
    mock_instance.load_all.return_value = buf.getvalue()
    mock_instance.load_turn.return_value = {"success": True, "rst": archive_rst}

    response = client.post(
        "/games/628580/turns/load-all/stream",
        json={"username": "player1"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-ndjson")
    lines = [line for line in response.text.strip().split("\n") if line]
    assert lines[0].startswith('{"type": "progress"')
    assert '"phase": "download"' in lines[0]
    assert lines[-1].startswith('{"type": "complete"')
    complete = json.loads(lines[-1])
    assert complete["result"]["is_game_finished"] is True
    storage.get("games/628580/1/turns/1")


def test_get_stored_turn_perspectives_empty_when_missing():
    response = client.get("/games/628580/turns/111/stored-perspectives")
    assert response.status_code == 200
    assert response.json() == {"perspectives": []}


def test_get_stored_turn_perspectives_includes_diagnostics_when_requested():
    storage = get_storage()
    with open(ASSETS_DIR / "turn_sample.json") as f:
        storage.put("games/628580/1/turns/111", json.load(f))
    response = client.get("/games/628580/turns/111/stored-perspectives?includeDiagnostics=true")
    assert response.status_code == 200
    body = response.json()
    assert body["perspectives"] == [1]
    assert "diagnostics" in body
    assert body["diagnostics"]["name"] == ("GET /games/628580/turns/111/stored-perspectives")


@patch("bff.core_client.PlanetsNuClient")
def test_post_turns_ensure_skips_planets_when_present(mock_pc_class):
    mock_instance = mock_pc_class.from_config.return_value
    storage = get_storage()
    with open(ASSETS_DIR / "game_info_sample.json") as f:
        storage.put("games/628580/info", json.load(f))
    with open(ASSETS_DIR / "turn_sample.json") as f:
        storage.put("games/628580/1/turns/111", json.load(f))
    storage.put("credentials/accounts/player1/api_key", "cached-key")

    response = client.post(
        "/games/628580/turns/ensure",
        json={
            "turn": 111,
            "perspective": 1,
            "username": "player1",
        },
    )
    assert response.status_code == 200
    mock_instance.load_turn.assert_not_called()


@patch("bff.core_client.PlanetsNuClient")
def test_post_turns_ensure_empty_username_when_turn_in_storage(mock_pc_class):
    """Turn already in storage: no username and no Planets.nu loadturn."""
    mock_instance = mock_pc_class.from_config.return_value
    storage = get_storage()
    with open(ASSETS_DIR / "game_info_sample.json") as f:
        storage.put("games/628580/info", json.load(f))
    with open(ASSETS_DIR / "turn_sample.json") as f:
        storage.put("games/628580/1/turns/111", json.load(f))

    response = client.post(
        "/games/628580/turns/ensure",
        json={
            "turn": 111,
            "perspective": 1,
            "username": "",
        },
    )
    assert response.status_code == 200
    mock_instance.load_turn.assert_not_called()
    mock_instance.login.assert_not_called()


def test_post_warp_well_coordinate_in_well_matches_core():
    storage = get_storage()
    with open(ASSETS_DIR / "game_info_sample.json") as f:
        storage.put("games/628580/info", json.load(f))
    with open(ASSETS_DIR / "turn_sample.json") as f:
        storage.put("games/628580/1/turns/111", json.load(f))

    response = client.post(
        "/games/628580/1/turns/111/concepts/warp-wells/coordinate-in-well",
        json={
            "planet_id": 1,
            "map_x": 2078,
            "map_y": 1149,
            "well_type": "normal",
        },
    )
    assert response.status_code == 200
    assert response.json() == {"inside": True}


def test_get_warp_well_cells_matches_core():
    storage = get_storage()
    with open(ASSETS_DIR / "game_info_sample.json") as f:
        storage.put("games/628580/info", json.load(f))
    with open(ASSETS_DIR / "turn_sample.json") as f:
        storage.put("games/628580/1/turns/111", json.load(f))

    response = client.get(
        "/games/628580/1/turns/111/concepts/warp-wells/cells",
        params={"planet_id": 1, "well_type": "normal"},
    )
    assert response.status_code == 200
    data = response.json()
    assert {"x": 2078, "y": 1149} in data["cells"]


def test_get_stellar_cartography_sample_matches_core():
    storage = get_storage()
    with open(ASSETS_DIR / "game_info_sample.json") as f:
        storage.put("games/628580/info", json.load(f))
    with open(ASSETS_DIR / "turn_stellar_cartography_sample.json") as f:
        storage.put("games/628580/1/turns/111", json.load(f))

    response = client.get(
        "/games/628580/1/turns/111/concepts/stellar-cartography/sample",
        params={"x": 100, "y": 200},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["x"] == 100
    assert any(e["layer"] == "nebulae" for e in data["entries"])


def test_get_stellar_cartography_turn_summary_shapes_for_spa():
    storage = get_storage()
    with open(ASSETS_DIR / "game_info_sample.json") as f:
        storage.put("games/628580/info", json.load(f))
    with open(ASSETS_DIR / "turn_stellar_cartography_sample.json") as f:
        storage.put("games/628580/1/turns/111", json.load(f))

    response = client.get("/games/628580/1/turns/111/concepts/stellar-cartography/summary")
    assert response.status_code == 200
    assert response.json() == {"ionStormCount": 3, "nuIonStorms": True}
