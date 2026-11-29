"""Core REST API requests resolve services from the process service stack."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from api.analytics.fleet.injected_services import resolve_fleet_services
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.fleet.registration import REGISTRATION as FLEET_REGISTRATION
from api.analytics.fleet.types import FleetAcquisitionLedger, PersistedFleetLedger
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.scores.export_services import resolve_scores_services
from api.compute.scope import ComputeScope
from api.config import ApiConfig, set_config
from api.routers.games import get_planets_client
from api.storage_factory import clear_backend_cache, get_process_service_stack, get_storage
from fastapi.testclient import TestClient

from tests.turn_stored_harness_helpers import (
    ASSETS_DIR,
    GAME_ID,
    PERSPECTIVE,
    USERNAME,
    FakePlanetsNu,
    HookFrames,
    TurnSource,
)

ENSURED_TURN = 111
LEDGER_TURN = ENSURED_TURN + 1
LEDGER_PLAYER_ID = 3


@pytest.fixture(autouse=True)
def _process_storage():
    clear_backend_cache()
    set_config(
        ApiConfig(
            storage_backend="ephemeral",
            storage_asset_path=None,
            include_dummy_data=False,
        )
    )
    yield
    clear_backend_cache()


@pytest.fixture
def core_app():
    from api.app import app

    yield app
    app.dependency_overrides.clear()


@pytest.fixture
def client(core_app):
    return TestClient(core_app, raise_server_exceptions=False)


def _store_game_around_missing_turn(turns: TurnSource) -> None:
    """Store game info, a login key and turns T-1 and T+1, plus a fleet ledger at T+1."""
    storage = get_storage()
    with open(ASSETS_DIR / "game_info_sample.json") as handle:
        storage.put(f"games/{GAME_ID}/info", json.load(handle))
    storage.put(f"credentials/accounts/{USERNAME}/api_key", "k")
    turns.store(storage, (ENSURED_TURN - 1, LEDGER_TURN))
    FleetSnapshotPersistenceService(storage).put_ledger(
        GAME_ID,
        PERSPECTIVE,
        LEDGER_TURN,
        LEDGER_PLAYER_ID,
        PersistedFleetLedger(ledger=FleetAcquisitionLedger(player_id=LEDGER_PLAYER_ID)),
    )


def test_core_turn_ensure_bumps_fleet_generations_on_the_process_stack(
    core_app, client, sample_turn
):
    turns = TurnSource(sample_turn)
    _store_game_around_missing_turn(turns)
    planets = FakePlanetsNu(hook_frames=HookFrames(), turns=turns)
    core_app.dependency_overrides[get_planets_client] = lambda: planets
    ctx = get_process_service_stack().analytics.export_query_context(
        GAME_ID, PERSPECTIVE, LEDGER_TURN, username=USERNAME
    )
    fleet_scope = ComputeScope(
        analytic_id=FLEET_REGISTRATION.catalog_entry.id,
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        turn=LEDGER_TURN,
        player_id=LEDGER_PLAYER_ID,
    )
    policy = FLEET_REGISTRATION.persistence_policy
    fleet_persistence = resolve_fleet_services(ctx).persistence
    player_generation_before = policy.invalidation_generation(ctx, fleet_scope)
    turn_generation_before = fleet_persistence.turn_invalidation_generation(
        GAME_ID, PERSPECTIVE, LEDGER_PLAYER_ID, LEDGER_TURN
    )

    resp = client.post(
        f"/v1/games/{GAME_ID}/{PERSPECTIVE}/turns/{ENSURED_TURN}/ensure",
        json={"username": USERNAME},
    )

    assert resp.status_code == 200, resp.text
    assert planets.fetched_turns() == [ENSURED_TURN]
    assert policy.invalidation_generation(ctx, fleet_scope) == player_generation_before + 1
    assert (
        fleet_persistence.turn_invalidation_generation(
            GAME_ID, PERSPECTIVE, LEDGER_PLAYER_ID, LEDGER_TURN
        )
        == turn_generation_before + 1
    )


def test_core_global_pause_reads_the_process_stack_scheduler(client):
    pause_path = (
        f"/v1/games/{GAME_ID}/{PERSPECTIVE}/turns/{ENSURED_TURN}"
        "/analytics/scores/inference/global-pause"
    )
    analytics = get_process_service_stack().analytics
    scheduler = analytics._inference_scheduler
    stream_scope = InferenceStreamScope(GAME_ID, PERSPECTIVE, ENSURED_TURN)
    stream_token = scheduler.begin_scope(stream_scope)
    try:
        paused = client.post(pause_path)
        assert paused.status_code == 200, paused.text
        status = analytics.get_inference_global_pause_status(GAME_ID, PERSPECTIVE, ENSURED_TURN)
        assert status["paused"] is True

        resumed = client.delete(pause_path)
        assert resumed.status_code == 200, resumed.text
        status = analytics.get_inference_global_pause_status(GAME_ID, PERSPECTIVE, ENSURED_TURN)
        assert status["paused"] is False
    finally:
        scheduler.end_table_stream(stream_scope, stream_token)


def test_core_hull_mask_change_moves_the_revision_on_the_process_stack(client, sample_turn):
    storage = get_storage()
    with open(ASSETS_DIR / "game_info_sample.json") as handle:
        storage.put(f"games/{GAME_ID}/info", json.load(handle))
    TurnSource(sample_turn).store(storage, (ENSURED_TURN,))
    player_id = sample_turn.scores[0].ownerid
    mask_path = (
        f"/v1/games/{GAME_ID}/{PERSPECTIVE}/turns/{ENSURED_TURN}"
        f"/analytics/scores/inference/hull-catalog?playerId={player_id}"
    )
    analytics = get_process_service_stack().analytics
    ctx = analytics.export_query_context(GAME_ID, PERSPECTIVE, ENSURED_TURN)
    mask_overrides = resolve_scores_services(ctx).mask_overrides
    assert analytics._hull_catalog_masks._mask_overrides is mask_overrides
    initial = client.get(mask_path)
    assert initial.status_code == 200, initial.text
    subset = sorted(entry["hullId"] for entry in initial.json()["masterCatalog"])[:2]
    revision_before = mask_overrides.revision(GAME_ID, player_id)

    saved = client.put(mask_path, json={"enabledHullIds": subset})

    assert saved.status_code == 200, saved.text
    assert mask_overrides.revision(GAME_ID, player_id) == revision_before + 1
    process_ctx = get_process_service_stack().analytics.export_query_context(
        GAME_ID, PERSPECTIVE, ENSURED_TURN
    )
    assert resolve_scores_services(process_ctx).mask_overrides is mask_overrides


def test_core_requests_resolve_the_process_stack_analytics(client, monkeypatch):
    analytics = get_process_service_stack().analytics
    pause_status = MagicMock(return_value={"paused": False})
    monkeypatch.setattr(analytics, "get_inference_global_pause_status", pause_status)
    pause_path = (
        f"/v1/games/{GAME_ID}/{PERSPECTIVE}/turns/{ENSURED_TURN}"
        "/analytics/scores/inference/global-pause"
    )

    first = client.get(pause_path)
    second = client.get(pause_path)

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert pause_status.call_count == 2
