"""The stored sample game, its ``GameService`` and a Core HTTP client over it."""

from __future__ import annotations

import pytest
from api.compute.orchestrator_submission import OrchestratorSubmissionMixin
from api.config import ApiConfig, set_config
from api.services.game_service import GameService
from api.storage.memory_asset import MemoryAssetBackend
from api.storage_factory import clear_backend_cache, get_storage
from api_test_support.game_info_test_helpers import (
    load_game_info_sample_json,
    load_turn_sample_json,
)
from fastapi.testclient import TestClient

from tests.turn_stored_harness_helpers import GAME_ID


@pytest.fixture
def sample_game_storage() -> MemoryAssetBackend:
    """A store holding the sample game's info and its turn 111 in perspective 1."""
    backend = MemoryAssetBackend(initial={})
    backend.put(f"games/{GAME_ID}/info", load_game_info_sample_json())
    backend.put(f"games/{GAME_ID}/1/turns/111", load_turn_sample_json())
    return backend


@pytest.fixture
def sample_game_service(sample_game_storage) -> GameService:
    return GameService(sample_game_storage)


@pytest.fixture
def sample_game_client():
    """A Core client on the process store, which holds the sample game's info."""
    clear_backend_cache()
    set_config(
        ApiConfig(
            storage_backend="ephemeral",
            storage_asset_path=None,
            include_dummy_data=False,
        )
    )
    get_storage().put(f"games/{GAME_ID}/info", load_game_info_sample_json())
    from api.app import app

    yield TestClient(app, raise_server_exceptions=False)
    clear_backend_cache()


@pytest.fixture
def compute_submissions(monkeypatch) -> list[object]:
    """Record each compute submission from now on, in place of running it."""
    submitted: list[object] = []
    monkeypatch.setattr(
        OrchestratorSubmissionMixin, "submit", lambda _self, request: submitted.append(request)
    )
    return submitted
