"""The search effort level setting: one stored choice per game, used by every new scores row."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from api.analytics.export_types import ExportScope
from api.analytics.fleet.fleet_table_stream_registry import (
    reset_fleet_table_stream_registry_for_tests,
)
from api.analytics.military_score_inference.inference_table_stream_registry import (
    reset_inference_table_stream_registry_for_tests,
)
from api.analytics.scores.exports import ensure_scores_export
from api.errors import NotFoundError, ValidationError
from api.models.search_effort_level import DEFAULT_SEARCH_EFFORT_LEVEL, SearchEffortLevel
from api.serialization.per_game_settings import BACKFILL_EARLIER_TURNS, SEARCH_EFFORT_LEVEL
from api.services.game_service import GameService
from api.storage_factory import get_storage
from api.transport.game_info_update import RefreshGameInfoParams
from api_test_support.game_info_test_helpers import load_game_info_sample_json

from tests.scores_exports_helpers import inference_target_player_id
from tests.turn_stored_harness_helpers import (
    GAME_ID,
    USERNAME,
    StoredGame,
    TurnSource,
    build_stored_game,
)

FAST, BALANCED, THOROUGH = SearchEffortLevel
MISSING_GAME_ID = 999999
STORE_KEY = f"games/{GAME_ID}/search-effort-level"
CORE_PATH = f"/v1/games/{GAME_ID}/search-effort-level"
ENSURED_TURN = 5
STREAM_TURN = 6


# --- The stored choice ---


def test_no_record_reads_as_balanced_and_creates_none(sample_game_service, sample_game_storage):
    assert sample_game_service.get_search_effort_level(GAME_ID) is BALANCED
    with pytest.raises(NotFoundError):
        sample_game_storage.get(STORE_KEY)


@pytest.mark.parametrize("level", list(SearchEffortLevel))
def test_a_level_is_one_record_for_the_game_kept_by_a_new_service_and_a_refresh(
    sample_game_service, sample_game_storage, level
):
    assert sample_game_service.set_search_effort_level(GAME_ID, level) is level
    assert sample_game_storage.get(STORE_KEY) == {"searchEffortLevel": level.value}

    reloaded = GameService(sample_game_storage)
    assert reloaded.get_search_effort_level(GAME_ID) is level

    sample_game_storage.put(f"credentials/accounts/{USERNAME}/api_key", "k")
    planets = SimpleNamespace(load_game_info=lambda _game_id: load_game_info_sample_json())
    reloaded.refresh_game_info(GAME_ID, RefreshGameInfoParams(username=USERNAME), planets)
    assert reloaded.get_search_effort_level(GAME_ID) is level


def test_a_missing_game_has_no_level_and_takes_none(sample_game_service, sample_game_storage):
    with pytest.raises(NotFoundError) as info_missing:
        sample_game_service.get_game_info(MISSING_GAME_ID)
    with pytest.raises(NotFoundError) as read_missing:
        sample_game_service.get_search_effort_level(MISSING_GAME_ID)
    with pytest.raises(NotFoundError) as write_missing:
        sample_game_service.set_search_effort_level(MISSING_GAME_ID, FAST)

    assert str(read_missing.value) == str(write_missing.value) == str(info_missing.value)
    with pytest.raises(NotFoundError):
        sample_game_storage.get(SEARCH_EFFORT_LEVEL.store_key(MISSING_GAME_ID))


def test_an_unknown_level_is_refused_and_keeps_the_stored_one(sample_game_service):
    sample_game_service.set_search_effort_level(GAME_ID, FAST)
    with pytest.raises(ValidationError, match="not a search effort level: 'extreme'"):
        sample_game_service.set_search_effort_level(GAME_ID, "extreme")  # type: ignore[arg-type]
    assert sample_game_service.get_search_effort_level(GAME_ID) is FAST


def test_storing_a_level_submits_nothing_and_notifies_nobody(
    sample_game_storage, compute_submissions
):
    notified: list[object] = []
    service = GameService(
        sample_game_storage,
        on_game_info_refreshed=lambda *change: notified.append(change),
        on_backfill_enabled=notified.append,
    )
    for level in (THOROUGH, FAST):
        service.set_search_effort_level(GAME_ID, level)
        assert service.get_search_effort_level(GAME_ID) is level
    assert compute_submissions == []
    assert notified == []


# --- Core HTTP ---


def test_core_http_reads_the_stored_level_back(sample_game_client):
    unset = sample_game_client.get(CORE_PATH)
    assert unset.status_code == 200
    assert unset.json() == {"searchEffortLevel": DEFAULT_SEARCH_EFFORT_LEVEL.value}

    saved = sample_game_client.put(CORE_PATH, json={"searchEffortLevel": "thorough"})
    assert saved.status_code == 200
    assert saved.json() == {"searchEffortLevel": "thorough"}
    assert sample_game_client.get(CORE_PATH).json() == {"searchEffortLevel": "thorough"}


@pytest.mark.parametrize(
    "body",
    [
        {"searchEffortLevel": "extreme"},
        {"searchEffortLevel": None},
        {"searchEffortLevel": "fast", "isCutOff": True},
        {},
    ],
    ids=["unknown level", "null", "extra field", "no field"],
)
def test_core_http_rejects_a_bad_body_and_stores_nothing(sample_game_client, body):
    assert sample_game_client.put(CORE_PATH, json=body).status_code == 422
    assert sample_game_client.get(CORE_PATH).json() == {"searchEffortLevel": "balanced"}


def test_core_http_missing_game_matches_game_info(sample_game_client):
    path = f"/v1/games/{MISSING_GAME_ID}/search-effort-level"
    info = sample_game_client.get(f"/v1/games/{MISSING_GAME_ID}/info")
    for response in (
        sample_game_client.get(path),
        sample_game_client.put(path, json={"searchEffortLevel": "fast"}),
    ):
        assert response.status_code == 404
        assert response.json() == info.json()


def test_a_put_repairs_a_record_that_fails_to_read(sample_game_client):
    get_storage().put(STORE_KEY, {"searchEffortLevel": "extreme"})
    unreadable = sample_game_client.get(CORE_PATH)
    assert unreadable.status_code == 422
    assert "extreme" in unreadable.json()["detail"]

    repaired = sample_game_client.put(CORE_PATH, json={"searchEffortLevel": "fast"})
    assert repaired.status_code == 200
    assert sample_game_client.get(CORE_PATH).json() == {"searchEffortLevel": "fast"}


# --- New rows use it ---


@pytest.fixture
def two_perspectives(sample_turn, monkeypatch):
    """The stored game with the same turns in perspectives 1 and 2, and no row solved.

    Backfill earlier turns is on, so an ensure also solves the turns it builds on.
    """
    reset_inference_table_stream_registry_for_tests()
    reset_fleet_table_stream_registry_for_tests()
    game = build_stored_game(TurnSource(sample_turn, quiet_scoreboard=True), monkeypatch)
    for perspective in (1, 2):
        game.turns.store(game.storage, range(1, STREAM_TURN + 1), perspective=perspective)
    BACKFILL_EARLIER_TURNS.write(game.storage, GAME_ID, True)
    yield game
    reset_inference_table_stream_registry_for_tests()
    reset_fleet_table_stream_registry_for_tests()
    game.stack.analytics.shutdown_background_workers()


def _solved_level(game: StoredGame, perspective: int, turn: int, player_id: int) -> object:
    ctx = game.stack.analytics.export_query_context(GAME_ID, perspective, turn)
    row = ctx.export_services["scores"].persistence.get_row(GAME_ID, perspective, turn, player_id)
    assert row is not None and row.search_effort is not None
    return row.search_effort.level


@pytest.mark.parametrize("level", [FAST, THOROUGH])
def test_a_stored_level_reaches_streamed_and_ensured_rows_in_every_perspective(
    two_perspectives, level
):
    game = two_perspectives
    player_id = inference_target_player_id(game.turns.turn_at(STREAM_TURN))
    game.stack.games.set_search_effort_level(GAME_ID, level)

    for perspective in (1, 2):
        ctx = game.stack.analytics.export_query_context(GAME_ID, perspective, ENSURED_TURN)
        assert ensure_scores_export(ctx, ExportScope(GAME_ID, perspective, ENSURED_TURN, player_id))
        assert _solved_level(game, perspective, ENSURED_TURN, player_id) is level

        events = game.stack.analytics.iter_scores_table_inference_stream(
            GAME_ID, perspective, STREAM_TURN, (player_id,)
        )
        terminal = next(event for event in events if event["type"] in {"complete", "error"})
        events.close()
        assert terminal["type"] == "complete"
        assert _solved_level(game, perspective, STREAM_TURN, player_id) is level


def test_a_scoreboard_with_an_unreadable_level_does_not_open(two_perspectives, compute_submissions):
    two_perspectives.storage.put(STORE_KEY, {"searchEffortLevel": "extreme"})
    player_id = inference_target_player_id(two_perspectives.turns.turn_at(STREAM_TURN))
    with pytest.raises(ValidationError, match="not a search effort level"):
        two_perspectives.stack.analytics.iter_scores_table_inference_stream(
            GAME_ID, 1, STREAM_TURN, (player_id,)
        )
    assert compute_submissions == []


def test_an_ensure_with_an_unreadable_level_fails_and_saves_no_row(two_perspectives):
    game = two_perspectives
    game.storage.put(STORE_KEY, {"searchEffortLevel": "extreme"})
    player_id = inference_target_player_id(game.turns.turn_at(ENSURED_TURN))
    ctx = game.stack.analytics.export_query_context(GAME_ID, 1, ENSURED_TURN)
    with pytest.raises(ValidationError, match="not a search effort level"):
        ensure_scores_export(ctx, ExportScope(GAME_ID, 1, ENSURED_TURN, player_id))
    persistence = ctx.export_services["scores"].persistence
    assert persistence.get_row(GAME_ID, 1, ENSURED_TURN, player_id) is None
