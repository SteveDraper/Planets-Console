"""Tests for :mod:`clear_analytic_persistence`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from api.analytics.fleet.constants import FLEET_MATERIALIZATION_VERSION
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetFieldKnown,
    FleetMaterializationProvenance,
    FleetShipRecord,
    FleetShipRecordFields,
    PersistedFleetLedger,
)
from api.config import ApiConfig
from api.errors import NotFoundError
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.services.player_scores_row_sweep import RowsSupersededPartially
from api.services.stored_turn_info_reader import turn_store_key
from api.storage.base import StorageBackend
from api.storage.file import FileStorageBackend
from api.storage.memory_asset import MemoryAssetBackend
from api.storage.operations import list_segments
from api.storage_factory import document_cache_caps_from_config
from clear_analytic_persistence import (
    clear_analytic_persistence,
    parse_analytics_ids,
    parse_selector,
)

_TURN_SAMPLE = (
    Path(__file__).resolve().parents[2] / "packages" / "api" / "api" / "storage" / "assets"
) / "turn_sample.json"


def _put_stored_turn(
    storage: StorageBackend,
    *,
    game_id: int,
    perspective: int,
    turn: int,
    accelerated_turns: int,
) -> None:
    turn_json = json.loads(_TURN_SAMPLE.read_text())
    turn_json["settings"]["turn"] = turn
    turn_json["settings"]["acceleratedturns"] = accelerated_turns
    storage.put(turn_store_key(game_id, perspective, turn), turn_json)


def _put_fleet_ledger(
    storage: StorageBackend,
    *,
    game_id: int,
    perspective: int,
    turn: int,
    player_id: int,
) -> None:
    fleet = FleetSnapshotPersistenceService(storage)
    ledger = FleetAcquisitionLedger(
        player_id=player_id,
        player_name=f"player-{player_id}",
        records=[
            FleetShipRecord(
                record_id=f"rec-{player_id}",
                fields=FleetShipRecordFields(ship_id=FleetFieldKnown(value=player_id)),
            ),
        ],
    )
    fleet.put_ledger(
        game_id,
        perspective,
        turn,
        player_id,
        PersistedFleetLedger(
            ledger=ledger,
            provenance=FleetMaterializationProvenance(
                turn_evidence_at_n=True,
                prior_ledger_at_n_minus_1=False,
            ),
            materialization_version=FLEET_MATERIALIZATION_VERSION,
        ),
    )


def _put_scores_row(
    storage: MemoryAssetBackend,
    *,
    game_id: int,
    perspective: int,
    turn: int,
    player_id: int,
) -> None:
    key = InferenceRowPersistenceService.row_store_key(game_id, perspective, turn, player_id)
    storage.put(
        key,
        {
            "playerId": player_id,
            "status": "exact",
            "summary": {},
            "solutions": [],
        },
    )


def _put_hull_mask(storage: MemoryAssetBackend, *, game_id: int, player_id: int) -> None:
    storage.put(
        f"games/{game_id}/analytics/scores/inference_hull_catalog_masks/{player_id}",
        {"enabledHullIds": [1, 2]},
    )


@pytest.fixture
def storage() -> MemoryAssetBackend:
    backend = MemoryAssetBackend(initial={})
    backend.put("games/628580/info", {"name": "test"})
    return backend


def test_parse_selector_wildcard_and_int() -> None:
    assert parse_selector("*", label="perspective") is None
    assert parse_selector("11", label="perspective") == 11
    with pytest.raises(ValueError, match="perspective"):
        parse_selector("x", label="perspective")


def test_parse_analytics_ids_default_and_lists() -> None:
    assert parse_analytics_ids(None) is None
    assert parse_analytics_ids([]) is None
    assert parse_analytics_ids(["", "  "]) is None
    assert parse_analytics_ids(["homeworld-locator"]) == frozenset({"homeworld-locator"})
    assert parse_analytics_ids(["fleet,scores", " homeworld-locator "]) == frozenset(
        {"fleet", "scores", "homeworld-locator"}
    )


def test_clear_perspective_all_players_removes_turn_docs(storage: MemoryAssetBackend) -> None:
    _put_fleet_ledger(storage, game_id=628580, perspective=11, turn=3, player_id=8)
    _put_fleet_ledger(storage, game_id=628580, perspective=11, turn=3, player_id=9)
    _put_scores_row(storage, game_id=628580, perspective=11, turn=3, player_id=8)
    _put_fleet_ledger(storage, game_id=628580, perspective=1, turn=3, player_id=8)

    result = clear_analytic_persistence(
        storage,
        game_id=628580,
        perspective=11,
        player_id=None,
    )

    assert "games/628580/11/turns/3/analytics/fleet/8" in result.deleted_documents
    assert "games/628580/11/turns/3/analytics/fleet/9" in result.deleted_documents
    assert "games/628580/11/turns/3/analytics/scores/inference_rows/8" in result.deleted_documents
    with pytest.raises(NotFoundError):
        storage.get("games/628580/11/turns/3/analytics/fleet/8")
    with pytest.raises(NotFoundError):
        storage.get("games/628580/11/turns/3/analytics/scores/inference_rows/8")
    # Other perspective untouched.
    assert storage.get("games/628580/1/turns/3/analytics/fleet/8")["ledger"]["playerId"] == 8


def test_clear_one_player_keeps_other_player_entries(storage: MemoryAssetBackend) -> None:
    _put_fleet_ledger(storage, game_id=628580, perspective=11, turn=4, player_id=8)
    _put_fleet_ledger(storage, game_id=628580, perspective=11, turn=4, player_id=9)
    _put_scores_row(storage, game_id=628580, perspective=11, turn=4, player_id=8)
    _put_scores_row(storage, game_id=628580, perspective=11, turn=4, player_id=9)
    _put_hull_mask(storage, game_id=628580, player_id=8)
    _put_hull_mask(storage, game_id=628580, player_id=9)

    result = clear_analytic_persistence(
        storage,
        game_id=628580,
        perspective=11,
        player_id=8,
    )

    assert any(key.endswith("/fleet/8") for key in result.deleted_player_entries)
    assert any(key.endswith("/inference_rows/8") for key in result.deleted_player_entries)
    fleet = FleetSnapshotPersistenceService(storage)
    assert fleet.get_ledger(628580, 11, 4, 8) is None
    assert fleet.get_ledger(628580, 11, 4, 9) is not None
    scores = InferenceRowPersistenceService(storage)
    assert scores.get_row(628580, 11, 4, 8) is None
    # Raw get still works for remaining row even if schema is minimal.
    assert storage.get(scores.row_store_key(628580, 11, 4, 9))["playerId"] == 9
    with pytest.raises(NotFoundError):
        storage.get("games/628580/analytics/scores/inference_hull_catalog_masks/8")
    assert storage.get("games/628580/analytics/scores/inference_hull_catalog_masks/9")


@pytest.mark.parametrize("dry_run", [False, True], ids=["clear", "dry-run"])
@pytest.mark.parametrize(
    ("field_name", "stored_value"),
    [
        ("ledger", "not a ledger"),
        ("provenance", "not provenance"),
        ("materializationVersion", FLEET_MATERIALIZATION_VERSION - 1),
    ],
    ids=["corrupt ledger", "corrupt provenance", "stale version"],
)
def test_clear_one_player_covers_ledgers_the_fleet_analytic_cannot_use(
    storage: MemoryAssetBackend, field_name: str, stored_value: object, dry_run: bool
) -> None:
    _put_fleet_ledger(storage, game_id=628580, perspective=11, turn=5, player_id=8)
    ledger_key = FleetSnapshotPersistenceService.ledger_key(628580, 11, 5, 8)
    storage.put(f"{ledger_key}/{field_name}", stored_value)

    result = clear_analytic_persistence(
        storage,
        game_id=628580,
        perspective=11,
        player_id=8,
        analytic_ids=frozenset({"fleet"}),
        dry_run=dry_run,
    )

    assert ledger_key in result.deleted_player_entries
    fleet_prefix = FleetSnapshotPersistenceService.ledger_prefix(628580, 11, 5)
    assert ("8" in list_segments(storage, fleet_prefix)) is dry_run


def test_clear_all_perspectives_one_player(storage: MemoryAssetBackend) -> None:
    _put_fleet_ledger(storage, game_id=628580, perspective=1, turn=2, player_id=7)
    _put_fleet_ledger(storage, game_id=628580, perspective=11, turn=2, player_id=7)
    _put_fleet_ledger(storage, game_id=628580, perspective=11, turn=2, player_id=8)

    clear_analytic_persistence(
        storage,
        game_id=628580,
        perspective=None,
        player_id=7,
    )

    fleet = FleetSnapshotPersistenceService(storage)
    assert fleet.get_ledger(628580, 1, 2, 7) is None
    assert fleet.get_ledger(628580, 11, 2, 7) is None
    assert fleet.get_ledger(628580, 11, 2, 8) is not None


def test_full_wildcard_clears_game_global_non_player(storage: MemoryAssetBackend) -> None:
    storage.put("games/628580/analytics/homeworld-locator", {"candidates": []})
    storage.put("games/628580/11/analytics/homeworld-locator", {"evidence": {}})
    _put_fleet_ledger(storage, game_id=628580, perspective=11, turn=1, player_id=8)

    result = clear_analytic_persistence(
        storage,
        game_id=628580,
        perspective=None,
        player_id=None,
    )

    assert "games/628580/analytics/homeworld-locator" in result.deleted_documents
    assert "games/628580/11/analytics/homeworld-locator" in result.deleted_documents
    with pytest.raises(NotFoundError):
        storage.get("games/628580/11/turns/1/analytics/fleet/8")


def test_dry_run_does_not_mutate(storage: MemoryAssetBackend) -> None:
    _put_fleet_ledger(storage, game_id=628580, perspective=11, turn=5, player_id=8)
    result = clear_analytic_persistence(
        storage,
        game_id=628580,
        perspective=11,
        player_id=None,
        dry_run=True,
    )
    assert "games/628580/11/turns/5/analytics/fleet/8" in result.deleted_documents
    assert storage.get("games/628580/11/turns/5/analytics/fleet/8")["ledger"]["playerId"] == 8


def test_analytics_filter_clears_only_listed_ids(storage: MemoryAssetBackend) -> None:
    storage.put("games/628580/analytics/homeworld-locator", {"candidates": []})
    storage.put("games/628580/11/analytics/homeworld-locator", {"evidence": {}})
    storage.put(
        "games/628580/11/turns/1/analytics/homeworld-locator",
        {"turn": 1, "baselineTurn": 1},
    )
    _put_fleet_ledger(storage, game_id=628580, perspective=11, turn=1, player_id=8)
    _put_scores_row(storage, game_id=628580, perspective=11, turn=1, player_id=8)
    _put_hull_mask(storage, game_id=628580, player_id=8)

    result = clear_analytic_persistence(
        storage,
        game_id=628580,
        perspective=None,
        player_id=None,
        analytic_ids=frozenset({"homeworld-locator"}),
    )

    assert "games/628580/analytics/homeworld-locator" in result.deleted_documents
    assert "games/628580/11/analytics/homeworld-locator" in result.deleted_documents
    assert "games/628580/11/turns/1/analytics/homeworld-locator" in result.deleted_documents
    assert "games/628580/11/turns/1/analytics/fleet/8" not in result.deleted_documents
    assert storage.get("games/628580/11/turns/1/analytics/fleet/8")["ledger"]["playerId"] == 8
    assert (
        storage.get(InferenceRowPersistenceService.row_store_key(628580, 11, 1, 8))["playerId"] == 8
    )
    assert storage.get("games/628580/analytics/scores/inference_hull_catalog_masks/8")


def test_analytics_filter_homeworld_turn_docs(storage: MemoryAssetBackend) -> None:
    storage.put(
        "games/628580/11/turns/2/analytics/homeworld-locator",
        {"turn": 2, "baselineTurn": 1},
    )
    _put_fleet_ledger(storage, game_id=628580, perspective=11, turn=2, player_id=8)

    result = clear_analytic_persistence(
        storage,
        game_id=628580,
        perspective=11,
        player_id=None,
        analytic_ids=frozenset({"homeworld-locator"}),
    )

    assert "games/628580/11/turns/2/analytics/homeworld-locator" in result.deleted_documents
    assert "games/628580/11/turns/2/analytics/fleet/8" not in result.deleted_documents
    assert storage.get("games/628580/11/turns/2/analytics/fleet/8")["ledger"]["playerId"] == 8
    with pytest.raises(NotFoundError):
        storage.get("games/628580/11/turns/2/analytics/homeworld-locator")


def test_file_backend_clear_removes_per_player_fleet_files(tmp_path) -> None:
    storage = FileStorageBackend(
        tmp_path,
        cache_caps=document_cache_caps_from_config(ApiConfig()),
    )
    storage.put("games/628580/info", {"name": "test"})
    _put_fleet_ledger(storage, game_id=628580, perspective=1, turn=27, player_id=8)
    _put_fleet_ledger(storage, game_id=628580, perspective=1, turn=27, player_id=9)
    storage.put("games/628580/1/analytics/fleet-evidence/8", {"generation": 1})
    storage.put("games/628580/1/turns/27/analytics/scores", {"inference_rows": {}})

    result = clear_analytic_persistence(
        storage,
        game_id=628580,
        perspective=1,
        player_id=None,
        analytic_ids=frozenset({"fleet", "scores"}),
    )

    assert "games/628580/1/turns/27/analytics/fleet/8" in result.deleted_documents
    assert "games/628580/1/turns/27/analytics/fleet/9" in result.deleted_documents
    assert "games/628580/1/analytics/fleet-evidence/8" in result.deleted_documents
    assert "games/628580/1/turns/27/analytics/scores" in result.deleted_documents
    with pytest.raises(NotFoundError):
        storage.get("games/628580/1/turns/27/analytics/fleet/8")
    with pytest.raises(NotFoundError):
        storage.get("games/628580/1/analytics/fleet-evidence/8")


def test_clear_one_player_rows_on_one_perspective_only(storage: MemoryAssetBackend) -> None:
    for perspective, turn in ((11, 5), (1, 3)):
        _put_stored_turn(
            storage, game_id=628580, perspective=perspective, turn=turn, accelerated_turns=0
        )
    for perspective, turn, player_id in ((11, 3, 8), (11, 5, 8), (11, 5, 9), (1, 3, 8)):
        _put_scores_row(
            storage, game_id=628580, perspective=perspective, turn=turn, player_id=player_id
        )
    scores = InferenceRowPersistenceService(storage)

    result = clear_analytic_persistence(
        storage,
        game_id=628580,
        perspective=11,
        player_id=8,
        analytic_ids=frozenset({"scores"}),
    )

    assert [key for key in result.deleted_player_entries if "/inference_rows/" in key] == [
        scores.row_store_key(628580, 11, 3, 8),
        scores.row_store_key(628580, 11, 5, 8),
    ]
    assert scores.host_turn_document_key(628580, 11, 3) not in result.deleted_documents
    assert scores.player_row_keys(628580, 11, 8) == {}
    assert storage.get(scores.row_store_key(628580, 11, 5, 9))["playerId"] == 9
    assert storage.get(scores.row_store_key(628580, 1, 3, 8))["playerId"] == 8


def test_dry_run_one_player_reports_rows_without_deleting(storage: MemoryAssetBackend) -> None:
    for perspective, turn in ((11, 3), (1, 4)):
        _put_stored_turn(
            storage, game_id=628580, perspective=perspective, turn=turn, accelerated_turns=0
        )
        _put_scores_row(storage, game_id=628580, perspective=perspective, turn=turn, player_id=8)
    scores = InferenceRowPersistenceService(storage)

    result = clear_analytic_persistence(
        storage,
        game_id=628580,
        perspective=None,
        player_id=8,
        analytic_ids=frozenset({"scores"}),
        dry_run=True,
    )

    assert scores.row_store_key(628580, 1, 4, 8) in result.deleted_player_entries
    assert scores.row_store_key(628580, 11, 3, 8) in result.deleted_player_entries
    assert storage.get(scores.row_store_key(628580, 1, 4, 8))["playerId"] == 8
    assert storage.get(scores.row_store_key(628580, 11, 3, 8))["playerId"] == 8


def _put_row_n_and_pre_n_ledgers(storage: MemoryAssetBackend) -> FleetSnapshotPersistenceService:
    """An accelerated game with N = 5 on perspective 11: rows at 3 and 5 for player 8.

    Player 8 has ledgers at every turn 2..5; player 9, whose row N is not
    cleared, has one at turn 3.
    """
    _put_stored_turn(storage, game_id=628580, perspective=11, turn=5, accelerated_turns=5)
    for turn in (3, 5):
        _put_scores_row(storage, game_id=628580, perspective=11, turn=turn, player_id=8)
    for turn in (2, 3, 4, 5):
        _put_fleet_ledger(storage, game_id=628580, perspective=11, turn=turn, player_id=8)
    _put_fleet_ledger(storage, game_id=628580, perspective=11, turn=3, player_id=9)
    return FleetSnapshotPersistenceService(storage)


@pytest.mark.parametrize("player_id", [None, 8], ids=["all-players", "one-player"])
def test_clearing_row_n_with_scores_only_deletes_pre_n_and_later_fleet_ledgers(
    storage: MemoryAssetBackend, player_id: int | None
) -> None:
    fleet = _put_row_n_and_pre_n_ledgers(storage)

    result = clear_analytic_persistence(
        storage,
        game_id=628580,
        perspective=11,
        player_id=player_id,
        analytic_ids=frozenset({"scores"}),
    )

    stale_keys = [fleet.ledger_key(628580, 11, turn, 8) for turn in (2, 3, 4, 5)]
    assert [key for key in result.deleted_player_entries if "/fleet/" in key] == stale_keys
    for turn in (2, 3, 4, 5):
        assert fleet.get_ledger(628580, 11, turn, 8) is None
    assert fleet.get_ledger(628580, 11, 3, 9) is not None
    assert InferenceRowPersistenceService(storage).player_row_keys(628580, 11, 8) == {}


@pytest.mark.parametrize("player_id", [None, 8], ids=["all-players", "one-player"])
def test_dry_run_lists_stale_fleet_ledgers_without_deleting(
    storage: MemoryAssetBackend, player_id: int | None
) -> None:
    fleet = _put_row_n_and_pre_n_ledgers(storage)

    result = clear_analytic_persistence(
        storage,
        game_id=628580,
        perspective=11,
        player_id=player_id,
        analytic_ids=frozenset({"scores"}),
        dry_run=True,
    )

    stale_keys = [fleet.ledger_key(628580, 11, turn, 8) for turn in (2, 3, 4, 5)]
    assert [key for key in result.deleted_player_entries if "/fleet/" in key] == stale_keys
    for turn in (2, 3, 4, 5):
        assert fleet.get_ledger(628580, 11, turn, 8) is not None
    scores = InferenceRowPersistenceService(storage)
    assert sorted(scores.player_row_keys(628580, 11, 8)) == [3, 5]


@pytest.mark.parametrize("dry_run", [False, True], ids=["clear", "dry-run"])
def test_clearing_scores_only_deletes_the_players_ledgers_from_its_earliest_cleared_turn(
    storage: MemoryAssetBackend, dry_run: bool
) -> None:
    _put_stored_turn(storage, game_id=628580, perspective=11, turn=6, accelerated_turns=0)
    for turn in (3, 6):
        _put_scores_row(storage, game_id=628580, perspective=11, turn=turn, player_id=8)
    for turn in range(1, 8):
        for player_id in (8, 9):
            _put_fleet_ledger(
                storage, game_id=628580, perspective=11, turn=turn, player_id=player_id
            )
    fleet = FleetSnapshotPersistenceService(storage)

    result = clear_analytic_persistence(
        storage,
        game_id=628580,
        perspective=11,
        player_id=8,
        analytic_ids=frozenset({"scores"}),
        dry_run=dry_run,
    )

    stale_keys = [fleet.ledger_key(628580, 11, turn, 8) for turn in range(3, 8)]
    assert [key for key in result.deleted_player_entries if "/fleet/" in key] == stale_keys
    for turn in range(1, 8):
        assert fleet.get_ledger(628580, 11, turn, 9) is not None
        is_cleared = not dry_run and turn >= 3
        assert (fleet.get_ledger(628580, 11, turn, 8) is None) == is_cleared


class _InjectedStorageFailure(Exception):
    """The storage failure a test injects into one delete."""


@pytest.mark.parametrize(
    ("player_id", "expected_error"),
    [(None, RowsSupersededPartially), (8, _InjectedStorageFailure)],
    ids=["all-players", "one-player"],
)
def test_clear_failing_after_row_n_still_deletes_stale_fleet_ledgers(
    storage: MemoryAssetBackend,
    monkeypatch: pytest.MonkeyPatch,
    player_id: int | None,
    expected_error: type[Exception],
) -> None:
    fleet = _put_row_n_and_pre_n_ledgers(storage)
    scores = InferenceRowPersistenceService(storage)
    failing_key = scores.host_turn_document_key(628580, 11, 5)
    delete = storage.delete

    def delete_failing_after_row_n(key: str) -> None:
        if key == failing_key:
            raise _InjectedStorageFailure(key)
        delete(key)

    monkeypatch.setattr(storage, "delete", delete_failing_after_row_n)

    with pytest.raises(expected_error):
        clear_analytic_persistence(
            storage,
            game_id=628580,
            perspective=11,
            player_id=player_id,
            analytic_ids=frozenset({"scores"}),
        )

    assert scores.player_row_keys(628580, 11, 8) == {}
    for turn in (2, 3, 4, 5):
        assert fleet.get_ledger(628580, 11, turn, 8) is None
    assert fleet.get_ledger(628580, 11, 3, 9) is not None
