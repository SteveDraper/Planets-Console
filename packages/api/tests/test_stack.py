"""Service graph builders and the process service stack."""

from __future__ import annotations

import copy
import json
import threading
from pathlib import Path

import pytest
from api import storage_factory
from api.analytics.military_score_inference.inference_scheduler import (
    get_inference_row_scheduler,
    inference_row_scheduler_if_initialized,
    reset_inference_row_scheduler_for_tests,
)
from api.analytics.turn_roster import iter_turn_players
from api.config import ApiConfig, set_config
from api.exceptions import DiscardedWorkRefused
from api.serialization.turn import turn_info_from_json
from api.services.credential_service import CredentialService
from api.services.game_service import GameService
from api.services.stack import build_game_credential_services, build_service_stack
from api.storage.memory_asset import MemoryAssetBackend
from api.storage_factory import clear_backend_cache, get_process_service_stack, get_storage

from tests.fleet_exports_helpers import partial_persisted_ledger

ASSETS_DIR = Path(__file__).resolve().parent.parent / "api" / "storage" / "assets"


@pytest.fixture(autouse=True)
def _ephemeral_process_storage():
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


def test_build_game_credential_services_returns_games_and_credentials(monkeypatch):
    constructed: list[str] = []

    class TrackingTurnAnalyticService:
        def __init__(self, *args, **kwargs) -> None:
            constructed.append("TurnAnalyticService")

    def tracking_scheduler(**kwargs):
        constructed.append("inference_scheduler")
        raise AssertionError("inference scheduler must not be created")

    monkeypatch.setattr(
        "api.services.stack.TurnAnalyticService",
        TrackingTurnAnalyticService,
    )
    monkeypatch.setattr(
        "api.services.stack.create_inference_row_scheduler",
        tracking_scheduler,
    )

    storage = MemoryAssetBackend(initial={})
    games, credentials = build_game_credential_services(storage)

    assert isinstance(games, GameService)
    assert isinstance(credentials, CredentialService)
    assert constructed == []


def test_get_process_service_stack_is_a_singleton():
    first = get_process_service_stack()
    second = get_process_service_stack()
    assert first is second
    assert first.games is second.games
    assert first.turns is second.turns


def test_clear_backend_cache_drops_process_service_stack(monkeypatch):
    first = get_process_service_stack()
    first_storage = get_storage()
    shutdown_calls: list[bool] = []
    original_shutdown = first.analytics.shutdown_background_workers

    def tracking_shutdown() -> None:
        shutdown_calls.append(True)
        original_shutdown()

    monkeypatch.setattr(first.analytics, "shutdown_background_workers", tracking_shutdown)
    clear_backend_cache()
    assert shutdown_calls == [True]
    rebuilt = get_process_service_stack()
    assert rebuilt is not first
    assert rebuilt.games is not first.games
    assert rebuilt.turns is not first.turns
    assert get_storage() is not first_storage


def test_clear_backend_cache_resets_analytic_singletons():
    reset_inference_row_scheduler_for_tests()
    scheduler = get_inference_row_scheduler()
    assert inference_row_scheduler_if_initialized() is scheduler
    clear_backend_cache()
    assert inference_row_scheduler_if_initialized() is None


def test_concurrent_first_use_builds_one_backend_and_one_stack(monkeypatch):
    building = threading.Event()
    release = threading.Event()
    backend_opens: list[MemoryAssetBackend] = []
    stack_builds: list[object] = []
    real_backend = storage_factory.MemoryAssetBackend
    real_build_service_stack = storage_factory.build_service_stack

    def gated_backend(**kwargs) -> MemoryAssetBackend:
        building.set()
        assert release.wait(timeout=5)
        backend = real_backend(**kwargs)
        backend_opens.append(backend)
        return backend

    def gated_build_service_stack(storage):
        assert release.wait(timeout=5)
        stack = real_build_service_stack(storage)
        stack_builds.append(storage)
        return stack

    monkeypatch.setattr(storage_factory, "MemoryAssetBackend", gated_backend)
    monkeypatch.setattr(storage_factory, "build_service_stack", gated_build_service_stack)
    stacks: list[object] = []
    stacks_lock = threading.Lock()

    def first_use() -> None:
        stack = get_process_service_stack()
        with stacks_lock:
            stacks.append(stack)

    threads = [threading.Thread(target=first_use) for _ in range(8)]
    for thread in threads:
        thread.start()
    assert building.wait(timeout=5)
    release.set()
    for thread in threads:
        thread.join(timeout=5)

    assert len(stacks) == len(threads)
    assert all(stack is stacks[0] for stack in stacks)
    assert len(backend_opens) == 1
    assert stack_builds == [backend_opens[0]]
    assert get_storage() is backend_opens[0]


def test_scores_bundle_and_invalidation_read_settings_through_the_turn_reader():
    """Both settings readers see a turn store through the stack's turn loader."""
    with open(ASSETS_DIR / "turn_sample.json") as handle:
        turn_rst = json.load(handle)
    storage = MemoryAssetBackend(initial={})
    storage.put("games/628580/1/turns/111", turn_rst)
    stack = build_service_stack(storage)
    scores_settings = stack.analytics._scores_export_context().turn_settings
    invalidation_settings = stack.analytics._inference_invalidation._stored_turn_facts.settings
    accelerated = turn_rst["settings"]["acceleratedturns"]
    assert scores_settings(628580, 1, 111).acceleratedturns == accelerated
    assert invalidation_settings(628580, 1, 111).acceleratedturns == accelerated

    rewritten = copy.deepcopy(turn_rst)
    rewritten["settings"]["acceleratedturns"] = accelerated + 7
    stack.turns._store_turn_rst(628580, 1, 111, rewritten, turn=turn_info_from_json(rewritten))

    assert scores_settings(628580, 1, 111).acceleratedturns == accelerated + 7
    assert invalidation_settings(628580, 1, 111).acceleratedturns == accelerated + 7
    assert scores_settings == invalidation_settings == stack.turns._stored_turns.settings


def test_a_turn_one_stored_from_the_header_refuses_a_roster_players_in_flight_fleet_put():
    """The turn-write fan-out bumps a roster player that has no stored fleet ledger."""
    with open(ASSETS_DIR / "turn_sample.json") as handle:
        turn_rst = json.load(handle)
    assert turn_rst["settings"]["acceleratedturns"] > 0
    storage = MemoryAssetBackend(initial={})
    storage.put("games/628580/1/turns/111", turn_rst)
    stack = build_service_stack(storage)
    opening_rst = copy.deepcopy(turn_rst)
    opening_rst["settings"]["turn"] = 1
    opening_turn = turn_info_from_json(opening_rst)
    player_id = next(player.id for player in iter_turn_players(opening_turn))
    fleet = stack.analytics._fleet_persistence
    job_epoch = fleet.player_invalidation_generation(628580, 1, player_id)

    stack.turns._store_turn_rst(628580, 1, 1, opening_rst, turn=opening_turn)

    with pytest.raises(DiscardedWorkRefused):
        fleet.put_ledger(
            628580,
            1,
            111,
            player_id,
            partial_persisted_ledger(player_id),
            expected_player_epoch=job_epoch,
        )


def test_query_contexts_read_the_turn_readers_opening_turn_attempts():
    with open(ASSETS_DIR / "turn_sample.json") as handle:
        turn_rst = json.load(handle)
    storage = MemoryAssetBackend(initial={})
    storage.put("games/628580/1/turns/111", turn_rst)
    stack = build_service_stack(storage)

    ctx = stack.analytics.export_query_context(628580, 1, 111)

    assert ctx.opening_turn_attempts is stack.turns.opening_turn_attempts
    assert stack.turns.opening_turn_attempts is stack.turns._stored_turns.opening_turn_attempts
