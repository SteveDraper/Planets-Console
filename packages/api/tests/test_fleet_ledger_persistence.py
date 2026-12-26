"""Tests for per-player fleet ledger persistence (F7.1)."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest
from api.analytics.evidence_gap import EvidenceGapKind
from api.analytics.fleet.constants import FLEET_MATERIALIZATION_VERSION
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.fleet.storage_migration import (
    FLEET_LEDGERS_KEY,
    fleet_storage_migration,
    upgrade_legacy_fleet_turn_document,
)
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetFieldKnown,
    FleetLedgerWriteIntent,
    FleetMaterializationProvenance,
    FleetShipRecord,
    FleetShipRecordFields,
    FleetTurnSnapshot,
    PersistedFleetLedger,
    PersistedLedgerMetadata,
)
from api.errors import DiscardedWorkRefused, NotFoundError
from api.storage.breakpoint_backend import BreakpointDocumentBackend
from api.storage.memory_asset import MemoryAssetBackend, MemoryDocumentStore
from api.storage.migrations import DEFAULT_STORAGE_FORMAT, open_store

from tests.file_backend_io_accounting import CountingStorageBackend, FileIoCounts
from tests.file_storage_helpers import open_file_storage_backend
from tests.fleet_fixtures import legacy_fleet_ledgers_document, legacy_fleet_players_document

ASSETS_DIR = Path(__file__).resolve().parent.parent / "api" / "storage" / "assets"


@pytest.fixture
def memory_backend():
    backend = MemoryAssetBackend(initial={})
    with open(ASSETS_DIR / "game_info_sample.json") as f:
        backend.put("games/628580/info", json.load(f))
    with open(ASSETS_DIR / "turn_sample.json") as f:
        backend.put("games/628580/1/turns/111", json.load(f))
    return backend


@pytest.fixture
def persistence(memory_backend):
    return FleetSnapshotPersistenceService(memory_backend)


@pytest.fixture
def sample_ledger():
    return FleetAcquisitionLedger(
        player_id=8,
        player_name="koshling",
        records=[
            FleetShipRecord(
                record_id="rec-1",
                fields=FleetShipRecordFields(ship_id=FleetFieldKnown(value=301)),
            ),
        ],
    )


def test_put_ledger_does_not_mutate_caller_persisted_ledger(persistence, sample_ledger):
    persisted = PersistedFleetLedger(
        ledger=sample_ledger,
        provenance=FleetMaterializationProvenance(
            turn_evidence_at_n=True,
            prior_ledger_at_n_minus_1=False,
        ),
        materialization_version=0,
    )
    persistence.put_ledger(628580, 1, 111, 8, persisted)

    assert persisted.materialization_version == 0
    loaded = persistence.get_ledger(628580, 1, 111, 8)
    assert loaded is not None
    assert loaded.materialization_version == FLEET_MATERIALIZATION_VERSION


def test_put_ledger_round_trip(persistence, sample_ledger):
    persisted = PersistedFleetLedger(
        ledger=sample_ledger,
        provenance=FleetMaterializationProvenance(
            turn_evidence_at_n=True,
            prior_ledger_at_n_minus_1=False,
        ),
    )
    persistence.put_ledger(628580, 1, 111, 8, persisted)
    loaded = persistence.get_ledger(628580, 1, 111, 8)
    assert loaded is not None
    assert loaded.ledger == sample_ledger
    assert loaded.provenance.turn_evidence_at_n is True
    assert loaded.provenance.prior_ledger_at_n_minus_1 is False
    assert loaded.materialization_version == FLEET_MATERIALIZATION_VERSION


def test_put_ledger_loads_document_once(memory_backend, sample_ledger):
    counts = FileIoCounts()
    persistence = FleetSnapshotPersistenceService(CountingStorageBackend(memory_backend, counts))
    persisted = PersistedFleetLedger(ledger=sample_ledger)

    persistence.put_ledger(628580, 1, 111, 8, persisted)
    # Player file miss, evidence-mark miss, then one put.
    assert counts.get_calls == 2
    assert counts.put_calls == 1
    assert counts.list_calls == 0

    counts.reset()
    persistence.put_ledger(628580, 1, 111, 8, persisted)
    assert counts.get_calls == 1
    assert counts.put_calls == 1
    assert counts.list_calls == 0


def test_has_final_ledger_requires_both_provenance_flags(persistence, sample_ledger):
    partial = PersistedFleetLedger(
        ledger=sample_ledger,
        provenance=FleetMaterializationProvenance(
            turn_evidence_at_n=True,
            prior_ledger_at_n_minus_1=False,
        ),
    )
    final = PersistedFleetLedger(
        ledger=sample_ledger,
        provenance=FleetMaterializationProvenance(
            turn_evidence_at_n=True,
            prior_ledger_at_n_minus_1=True,
        ),
    )
    persistence.put_ledger(628580, 1, 111, 8, partial)
    assert persistence.has_ledger(628580, 1, 111, 8) is True
    assert persistence.has_final_ledger(628580, 1, 111, 8) is False

    persistence.put_ledger(628580, 1, 111, 8, final)
    assert persistence.has_final_ledger(628580, 1, 111, 8) is True


def test_presence_and_finality_checks_read_only_ledger_metadata(memory_backend, sample_ledger):
    counts = FileIoCounts()
    persistence = FleetSnapshotPersistenceService(CountingStorageBackend(memory_backend, counts))
    final = PersistedFleetLedger(ledger=sample_ledger, provenance=_final_provenance())
    persistence.put_ledger(628580, 1, 111, 8, final)
    ledger_key = persistence.ledger_key(628580, 1, 111, 8)
    counts.reset()

    assert persistence.has_ledger(628580, 1, 111, 8) is True
    assert persistence.has_final_ledger(628580, 1, 111, 8) is True
    assert persistence.peek_ledger_metadata(628580, 1, 111, 8) == PersistedLedgerMetadata(
        provenance=_final_provenance(),
        materialization_version=FLEET_MATERIALIZATION_VERSION,
    )

    ledger_reads = [key for key in counts.get_keys if key.startswith(ledger_key)]
    assert set(ledger_reads) == {
        f"{ledger_key}/materializationVersion",
        f"{ledger_key}/provenance",
        f"{ledger_key}/evidenceGeneration",
    }


def test_finality_check_does_not_mix_fields_of_two_writes(memory_backend, sample_ledger):
    """A write landing mid-check must not lend its generation to the older provenance."""

    class WriteDuringCheck(CountingStorageBackend):
        writer: threading.Thread | None = None

        def get(self, key):
            value = super().get(key)
            if key.endswith("/provenance") and self.writer is None:
                self.writer = threading.Thread(target=write_approximate)
                self.writer.start()
                # Long enough for an unguarded write to land before the next field read.
                self.writer.join(timeout=0.3)
            return value

    storage = WriteDuringCheck(memory_backend, FileIoCounts())
    persistence = FleetSnapshotPersistenceService(storage)
    final = PersistedFleetLedger(ledger=sample_ledger, provenance=_final_provenance())
    approximate = PersistedFleetLedger(ledger=sample_ledger)

    def write_approximate() -> None:
        persistence.put_ledger(628580, 1, 111, 8, approximate)

    persistence.put_ledger(628580, 1, 111, 8, final)
    persistence.invalidate_player_ledgers_from_turn(628580, 1, 111, 8, durable=True)

    # Old: final at generation 0. New: approximate at generation 1. The mark is 1.
    assert persistence.has_final_ledger(628580, 1, 111, 8) is False

    assert storage.writer is not None
    storage.writer.join(timeout=5)
    stored = persistence.get_ledger(628580, 1, 111, 8)
    assert stored is not None
    assert stored.evidence_generation == 1


def _legacy_players_document(sample_ledger: FleetAcquisitionLedger) -> dict:
    return legacy_fleet_players_document(
        FleetTurnSnapshot(
            game_id=628580,
            perspective=1,
            turn=111,
            materialization_version=FLEET_MATERIALIZATION_VERSION,
            players=[sample_ledger],
        ),
    )


def test_unversioned_players_document_is_split_on_open(sample_ledger):
    key = FleetSnapshotPersistenceService.ledger_prefix(628580, 1, 111)
    storage_format = replace(DEFAULT_STORAGE_FORMAT, migrations=(fleet_storage_migration(),))
    store = MemoryDocumentStore({key: _legacy_players_document(sample_ledger)})
    open_store(store, storage_format)
    backend = BreakpointDocumentBackend(store, storage_format)
    persistence = FleetSnapshotPersistenceService(backend)

    loaded = persistence.get_ledger(628580, 1, 111, 8)
    assert loaded is not None
    assert loaded.ledger == sample_ledger
    assert loaded.provenance.is_final is False
    stored = backend.get(persistence.ledger_key(628580, 1, 111, 8))
    assert isinstance(stored, dict)
    assert stored["ledger"]["playerId"] == 8
    with pytest.raises(NotFoundError):
        backend.get(key)


def test_fleet_does_not_rewrite_legacy_document_after_open(sample_ledger):
    backend = MemoryAssetBackend(
        initial={},
        storage_format=replace(DEFAULT_STORAGE_FORMAT, migrations=(fleet_storage_migration(),)),
    )
    persistence = FleetSnapshotPersistenceService(backend)
    legacy_document = _legacy_players_document(sample_ledger)
    backend.put(persistence.ledger_prefix(628580, 1, 111), legacy_document)

    assert persistence.get_ledger(628580, 1, 111, 8) is None

    assert backend.get(persistence.ledger_prefix(628580, 1, 111)) == legacy_document
    assert not backend._document_store.has_document(persistence.ledger_key(628580, 1, 111, 8))


def test_upgrade_legacy_fleet_turn_document_maps_players_to_ledgers(sample_ledger):
    legacy_document = _legacy_players_document(sample_ledger)
    upgraded = upgrade_legacy_fleet_turn_document(legacy_document)
    assert "players" not in upgraded
    assert upgraded[FLEET_LEDGERS_KEY]["8"]["provenance"] == {
        "turnEvidenceAtN": False,
        "priorLedgerAtNMinus1": False,
        "eliminatedAtTurn": False,
    }


@pytest.mark.parametrize(
    "reader", ["get_ledger", "get_ledger_metadata", "has_ledger", "has_final_ledger"]
)
def test_stale_per_ledger_materialization_version_is_deleted_on_read(
    persistence,
    memory_backend,
    sample_ledger,
    reader,
):
    document = legacy_fleet_ledgers_document(
        FleetTurnSnapshot(
            analytic_id="fleet",
            game_id=628580,
            perspective=1,
            turn=111,
            materialization_version=FLEET_MATERIALIZATION_VERSION,
            players=[sample_ledger],
        ),
    )
    ledger_wire = document[FLEET_LEDGERS_KEY]["8"]
    assert isinstance(ledger_wire, dict)
    ledger_wire["materializationVersion"] = FLEET_MATERIALIZATION_VERSION - 1
    memory_backend.put(persistence.ledger_key(628580, 1, 111, 8), ledger_wire)
    generation_before = persistence.player_invalidation_generation(628580, 1, 8)

    assert not getattr(persistence, reader)(628580, 1, 111, 8)
    assert persistence.peek_ledger(628580, 1, 111, 8) is None
    assert persistence.has_ledger(628580, 1, 111, 8) is False
    assert persistence.player_invalidation_generation(628580, 1, 8) == generation_before + 1
    assert persistence.turn_invalidation_generation(628580, 1, 8, 111) == 1
    assert persistence.player_invalidation_generation(628580, 1, 3) == 0


def test_peek_returns_a_stale_version_ledger_without_deleting_it(
    persistence,
    memory_backend,
    sample_ledger,
):
    persistence.put_ledger(
        628580,
        1,
        111,
        8,
        PersistedFleetLedger(ledger=sample_ledger, provenance=_final_provenance()),
    )
    key = persistence.ledger_key(628580, 1, 111, 8)
    document = memory_backend.get(key)
    document["materializationVersion"] = FLEET_MATERIALIZATION_VERSION - 1
    memory_backend.put(key, document)
    player_epoch = persistence.player_invalidation_generation(628580, 1, 8)
    turn_epoch = persistence.turn_invalidation_generation(628580, 1, 8, 111)

    peeked = persistence.peek_ledger(628580, 1, 111, 8)

    assert peeked is not None
    assert peeked.materialization_version == FLEET_MATERIALIZATION_VERSION - 1
    assert memory_backend.get(key) is not None
    assert persistence.player_invalidation_generation(628580, 1, 8) == player_epoch
    assert persistence.turn_invalidation_generation(628580, 1, 8, 111) == turn_epoch
    assert persistence.peek_ledger(628580, 1, 112, 8) is None


def test_list_ledger_player_ids_returns_sorted_ids(persistence, sample_ledger):
    other_ledger = FleetAcquisitionLedger(player_id=3, player_name="other")
    persistence.put_ledger(
        628580,
        1,
        111,
        8,
        PersistedFleetLedger(ledger=sample_ledger),
    )
    persistence.put_ledger(
        628580,
        1,
        111,
        3,
        PersistedFleetLedger(ledger=other_ledger),
    )
    assert persistence.list_ledger_player_ids(628580, 1, 111) == [3, 8]


def test_unlink_player_ledgers_removes_one_player_entry(persistence, sample_ledger):
    other_ledger = FleetAcquisitionLedger(player_id=3, player_name="other")
    persistence.put_ledger(628580, 1, 111, 8, PersistedFleetLedger(ledger=sample_ledger))
    persistence.put_ledger(628580, 1, 111, 3, PersistedFleetLedger(ledger=other_ledger))

    persistence.unlink_player_ledgers(628580, 1, 8, (111,))

    assert persistence.get_ledger(628580, 1, 111, 8) is None
    assert persistence.get_ledger(628580, 1, 111, 3) is not None
    assert persistence.list_ledger_player_ids(628580, 1, 111) == [3]


def test_delete_does_not_parse_ledgers_and_notifies_for_each_removed_file(memory_backend):
    counts = FileIoCounts()
    persistence = FleetSnapshotPersistenceService(CountingStorageBackend(memory_backend, counts))
    events: list[tuple[int, int]] = []
    persistence.on_fleet_age_identity_changed = lambda event: events.append(
        (event.turn, event.player_id)
    )
    empty_built_turns = PersistedFleetLedger(ledger=FleetAcquisitionLedger(player_id=8))
    known = PersistedFleetLedger(
        ledger=FleetAcquisitionLedger(
            player_id=3,
            records=[
                FleetShipRecord(
                    record_id="rec-known",
                    fields=FleetShipRecordFields(
                        ship_id=FleetFieldKnown(9),
                        built_turn=FleetFieldKnown(4),
                    ),
                )
            ],
        )
    )
    persistence.put_ledger(628580, 1, 111, 8, empty_built_turns)
    persistence.put_ledger(628580, 1, 111, 3, known)
    counts.reset()
    events.clear()

    with patch("api.analytics.fleet.persistence.persisted_fleet_ledger_from_json") as parse:
        for player_id in (3, 8):
            deleted = persistence.delete_player_ledgers(628580, 1, player_id, (111,))
            assert deleted.deferred_notification is not None
            deleted.deferred_notification()
        parse.assert_not_called()

    assert counts.get_calls == 0
    assert counts.delete_calls == 2
    assert events == [(111, 3), (111, 8)]
    assert persistence.get_ledger(628580, 1, 111, 3) is None
    assert persistence.get_ledger(628580, 1, 111, 8) is None
    deleted_again = persistence.delete_player_ledgers(628580, 1, 8, (111,))
    assert deleted_again.turns == frozenset()
    assert deleted_again.deferred_notification is None

    persistence.on_fleet_age_identity_changed = None
    persistence.put_ledger(628580, 1, 111, 8, empty_built_turns)
    counts.reset()
    with patch("api.analytics.fleet.persistence.persisted_fleet_ledger_from_json") as parse:
        deleted = persistence.delete_player_ledgers(628580, 1, 8, (111,))
        parse.assert_not_called()
    assert deleted.turns == frozenset({111})
    assert deleted.deferred_notification is None
    assert counts.get_calls == 0
    assert persistence.get_ledger(628580, 1, 111, 8) is None


def test_deleting_every_ledger_of_a_turn_leaves_no_snapshot(
    persistence, memory_backend, sample_ledger
):
    other_ledger = FleetAcquisitionLedger(player_id=3, player_name="other")
    persistence.put_ledger(628580, 1, 111, 8, PersistedFleetLedger(ledger=sample_ledger))
    persistence.put_ledger(628580, 1, 111, 3, PersistedFleetLedger(ledger=other_ledger))
    prefix = persistence.ledger_prefix(628580, 1, 111)

    persistence.unlink_player_ledgers(628580, 1, 8, (111,))
    persistence.unlink_player_ledgers(628580, 1, 3, (111,))

    assert persistence.list_ledger_player_ids(628580, 1, 111) == []
    assert persistence.get_snapshot(628580, 1, 111) is None
    assert persistence.get_ledger(628580, 1, 111, 8) is None
    assert persistence.get_ledger(628580, 1, 111, 3) is None
    assert not memory_backend._document_store.has_document(prefix)
    with pytest.raises(NotFoundError):
        memory_backend.list(prefix)


def test_delete_last_ledger_prunes_empty_dirs_on_file_backend(tmp_path, sample_ledger):
    storage_root = tmp_path / "data"
    backend = open_file_storage_backend(storage_root)
    persistence = FleetSnapshotPersistenceService(backend)
    other_ledger = FleetAcquisitionLedger(player_id=3, player_name="other")
    persistence.put_ledger(628580, 1, 111, 8, PersistedFleetLedger(ledger=sample_ledger))
    persistence.put_ledger(628580, 1, 111, 3, PersistedFleetLedger(ledger=other_ledger))
    prefix = persistence.ledger_prefix(628580, 1, 111)
    fleet_dir = storage_root / "games" / "628580" / "1" / "turns" / "111" / "analytics" / "fleet"
    assert (fleet_dir / "8.json").is_file()
    assert (fleet_dir / "3.json").is_file()

    persistence.unlink_player_ledgers(628580, 1, 8, (111,))
    assert persistence.list_ledger_player_ids(628580, 1, 111) == [3]
    assert (fleet_dir / "3.json").is_file()
    assert not (fleet_dir / "8.json").exists()

    persistence.unlink_player_ledgers(628580, 1, 3, (111,))

    assert persistence.list_ledger_player_ids(628580, 1, 111) == []
    assert persistence.get_snapshot(628580, 1, 111) is None
    assert not backend._document_store.has_document(prefix)
    assert not fleet_dir.exists()
    parent_document = (
        storage_root / "games" / "628580" / "1" / "turns" / "111" / "analytics" / "fleet.json"
    )
    assert not parent_document.exists()
    with pytest.raises(NotFoundError):
        backend.list(prefix)


def _final_provenance() -> FleetMaterializationProvenance:
    return FleetMaterializationProvenance(
        turn_evidence_at_n=True,
        prior_ledger_at_n_minus_1=True,
    )


def test_put_ledger_notifies_on_ensure_final_transition(persistence, sample_ledger):
    callbacks: list[tuple[int, int]] = []
    persistence.on_ledger_persisted = lambda event: callbacks.append(
        (event.fleet_turn, event.player_id)
    )

    partial = PersistedFleetLedger(
        ledger=sample_ledger,
        provenance=FleetMaterializationProvenance(turn_evidence_at_n=True),
    )
    persistence.put_ledger(628580, 1, 111, 8, partial)
    assert callbacks == []

    persistence.put_ledger(
        628580,
        1,
        111,
        8,
        PersistedFleetLedger(ledger=sample_ledger, provenance=_final_provenance()),
    )
    assert callbacks == [(111, 8)]


def test_put_ledger_can_defer_final_transition_notification(persistence, sample_ledger):
    callbacks: list[tuple[int, int]] = []
    persistence.on_ledger_persisted = lambda event: callbacks.append(
        (event.fleet_turn, event.player_id)
    )

    notification = persistence.put_ledger(
        628580,
        1,
        111,
        8,
        PersistedFleetLedger(ledger=sample_ledger, provenance=_final_provenance()),
        defer_ledger_persisted_notification=True,
    ).deferred_notification

    assert callbacks == []
    assert notification is not None
    notification()
    assert callbacks == [(111, 8)]


def test_put_ledger_notifies_on_final_ledger_version_bump(
    persistence,
    memory_backend,
    sample_ledger,
):
    callbacks: list[tuple[int, int]] = []
    persistence.on_ledger_persisted = lambda event: callbacks.append(
        (event.fleet_turn, event.player_id)
    )
    final = PersistedFleetLedger(ledger=sample_ledger, provenance=_final_provenance())

    persistence.put_ledger(628580, 1, 111, 8, final)
    assert callbacks == [(111, 8)]

    persistence.put_ledger(628580, 1, 111, 8, final)
    assert callbacks == [(111, 8)]

    player_key = persistence.ledger_key(628580, 1, 111, 8)
    document = memory_backend.get(player_key)
    assert isinstance(document, dict)
    document["materializationVersion"] = FLEET_MATERIALIZATION_VERSION - 1
    memory_backend.put(player_key, document)

    persistence.put_ledger(628580, 1, 111, 8, final)
    assert callbacks == [(111, 8), (111, 8)]


def test_a_ledger_materialized_before_scoreboard_normalization_is_rebuilt(
    persistence,
    memory_backend,
    sample_ledger,
):
    """Version 10 ledgers read zero change columns at face value; they are stale."""
    callbacks: list[tuple[int, int]] = []
    persistence.on_ledger_persisted = lambda event: callbacks.append(
        (event.fleet_turn, event.player_id)
    )
    final = PersistedFleetLedger(ledger=sample_ledger, provenance=_final_provenance())
    persistence.put_ledger(628580, 1, 111, 8, final)
    player_key = persistence.ledger_key(628580, 1, 111, 8)
    document = memory_backend.get(player_key)
    assert isinstance(document, dict)
    document["materializationVersion"] = 10
    memory_backend.put(player_key, document)
    callbacks.clear()

    assert persistence.get_ledger(628580, 1, 111, 8) is None

    persistence.put_ledger(628580, 1, 111, 8, final)
    assert callbacks == [(111, 8)]


def test_durable_invalidation_bumps_mark_without_ledger_io(memory_backend, sample_ledger):
    counts = FileIoCounts()
    persistence = FleetSnapshotPersistenceService(CountingStorageBackend(memory_backend, counts))
    final = PersistedFleetLedger(ledger=sample_ledger, provenance=_final_provenance())
    other = FleetAcquisitionLedger(player_id=3, player_name="other")
    persistence.put_ledger(628580, 1, 110, 8, final)
    persistence.put_ledger(628580, 1, 111, 8, final)
    persistence.put_ledger(
        628580,
        1,
        111,
        3,
        PersistedFleetLedger(ledger=other, provenance=_final_provenance()),
    )
    counts.reset()

    woken = persistence.invalidate_player_ledgers_from_turn(628580, 1, 111, 8, durable=True)

    assert woken == {111}
    assert counts.list_calls == 0
    assert counts.get_calls == 0
    assert counts.put_calls == 1
    assert counts.delete_calls == 0
    mark = memory_backend.get(persistence.evidence_mark_key(628580, 1, 8))
    assert mark == {"evidenceGeneration": 1, "appliesFromTurn": 111}
    assert persistence.get_ledger(628580, 1, 111, 8) is not None
    assert persistence.has_final_ledger(628580, 1, 111, 8) is False
    assert persistence.has_final_ledger(628580, 1, 110, 8) is True
    assert persistence.has_final_ledger(628580, 1, 111, 3) is True
    other_wire = memory_backend.get(persistence.ledger_key(628580, 1, 111, 3))
    assert other_wire["evidenceGeneration"] == 0


def test_held_invalidation_bumps_memory_epoch_without_storage_io(memory_backend, sample_ledger):
    counts = FileIoCounts()
    persistence = FleetSnapshotPersistenceService(CountingStorageBackend(memory_backend, counts))
    final = PersistedFleetLedger(ledger=sample_ledger, provenance=_final_provenance())
    persistence.put_ledger(628580, 1, 111, 8, final)
    counts.reset()

    woken = persistence.invalidate_player_ledgers_from_turn(628580, 1, 111, 8, durable=False)

    assert woken == {111}
    assert counts.get_calls == 0
    assert counts.put_calls == 0
    assert counts.list_calls == 0
    assert counts.delete_calls == 0
    assert persistence.player_invalidation_generation(628580, 1, 8) == 1
    assert persistence.has_final_ledger(628580, 1, 111, 8) is True


def test_refined_put_ledger_stamps_current_generation_only_for_that_player(
    memory_backend,
    sample_ledger,
):
    persistence = FleetSnapshotPersistenceService(memory_backend)
    final = PersistedFleetLedger(ledger=sample_ledger, provenance=_final_provenance())
    other = FleetAcquisitionLedger(player_id=3, player_name="other")
    persistence.put_ledger(628580, 1, 111, 8, final)
    persistence.put_ledger(
        628580,
        1,
        111,
        3,
        PersistedFleetLedger(ledger=other, provenance=_final_provenance()),
    )
    persistence.invalidate_player_ledgers_from_turn(628580, 1, 111, 8, durable=True)
    previous = memory_backend.get(persistence.ledger_key(628580, 1, 111, 8))

    put_result = persistence.put_ledger(628580, 1, 111, 8, final)

    rewritten = memory_backend.get(persistence.ledger_key(628580, 1, 111, 8))
    untouched = memory_backend.get(persistence.ledger_key(628580, 1, 111, 3))
    assert previous["evidenceGeneration"] == 0
    assert rewritten["evidenceGeneration"] == 1
    assert put_result.stored.evidence_generation == 1
    assert untouched["evidenceGeneration"] == 0
    assert persistence.has_final_ledger(628580, 1, 111, 8) is True
    assert persistence.get_ledger(628580, 1, 111, 3) is not None


def test_put_ledger_reports_the_written_ledger_gaps_under_the_mark_after_the_write(
    persistence,
    sample_ledger,
):
    persistence.put_ledger(
        628580,
        1,
        111,
        8,
        PersistedFleetLedger(ledger=sample_ledger, provenance=_final_provenance()),
    )
    persistence.invalidate_player_ledgers_from_turn(628580, 1, 111, 8, durable=True)

    behind = persistence.put_ledger(
        628580,
        1,
        111,
        8,
        PersistedFleetLedger(ledger=sample_ledger, provenance=_final_provenance()),
        evidence_generation=0,
    )
    approximate = persistence.put_ledger(
        628580,
        1,
        112,
        8,
        PersistedFleetLedger(
            ledger=sample_ledger,
            provenance=FleetMaterializationProvenance(prior_ledger_at_n_minus_1=True),
        ),
    )
    final = persistence.put_ledger(
        628580,
        1,
        111,
        8,
        PersistedFleetLedger(ledger=sample_ledger, provenance=_final_provenance()),
    )

    assert behind.evidence_gaps == frozenset({EvidenceGapKind.FLEET_HISTORY_BEHIND_MARK})
    assert approximate.evidence_gaps == frozenset({EvidenceGapKind.THIS_TURN_SCOREBOARD})
    assert final.evidence_gaps == frozenset()
    # The final write at appliesFromTurn moved the mark past 111 before the gaps were read.
    assert persistence.evidence_mark(628580, 1, 8).applies_from_turn == 112
    assert final.paint.stored is final.stored
    assert final.paint.evidence_gaps == final.evidence_gaps


def test_a_bump_waits_for_a_held_turn_generation(persistence):
    persistence.bump_player_and_turn_invalidations(628580, 1, 8, (110,))
    bumped = threading.Event()

    def bump() -> None:
        persistence.bump_player_and_turn_invalidations(628580, 1, 8, (110,))
        bumped.set()

    with persistence.held_turn_generation(628580, 1, 8, 110) as generation:
        worker = threading.Thread(target=bump)
        worker.start()
        assert not bumped.wait(timeout=0.2)
        assert generation == 1
        assert persistence.turn_invalidation_generation(628580, 1, 8, 110) == generation
    worker.join(timeout=5)
    assert bumped.is_set()
    assert persistence.turn_invalidation_generation(628580, 1, 8, 110) == 2


def test_a_superseding_final_write_bumps_only_its_turn_generation(persistence, sample_ledger):
    events = []
    persistence.on_ledger_persisted = events.append
    persistence.invalidate_player_ledgers_from_turn(628580, 1, 111, 8, durable=True)
    player_epoch = persistence.player_invalidation_generation(628580, 1, 8)
    turn_generation = persistence.turn_invalidation_generation(628580, 1, 8, 111)

    put_result = persistence.put_ledger(
        628580,
        1,
        111,
        8,
        PersistedFleetLedger(ledger=sample_ledger, provenance=_final_provenance()),
    )

    assert persistence.turn_invalidation_generation(628580, 1, 8, 111) == turn_generation + 1
    assert persistence.turn_invalidation_generation(628580, 1, 8, 110) == 0
    assert persistence.player_invalidation_generation(628580, 1, 8) == player_epoch
    assert [event.evidence_generation for event in events] == [
        put_result.stored.evidence_generation
    ]
    assert put_result.stored.evidence_generation == 1


def test_a_non_final_write_leaves_the_turn_generation_unchanged(persistence, sample_ledger):
    persistence.put_ledger(
        628580,
        1,
        111,
        8,
        PersistedFleetLedger(
            ledger=sample_ledger,
            provenance=FleetMaterializationProvenance(turn_evidence_at_n=True),
        ),
    )

    assert persistence.turn_invalidation_generation(628580, 1, 8, 111) == 0


def test_a_non_superseding_final_rewrite_leaves_the_turn_generation_unchanged(
    persistence, sample_ledger
):
    final = PersistedFleetLedger(ledger=sample_ledger, provenance=_final_provenance())
    persistence.put_ledger(628580, 1, 111, 8, final)
    turn_generation = persistence.turn_invalidation_generation(628580, 1, 8, 111)

    persistence.put_ledger(628580, 1, 111, 8, final)

    assert persistence.turn_invalidation_generation(628580, 1, 8, 111) == turn_generation


def test_no_reader_sees_a_superseding_final_ledger_with_the_old_turn_generation(
    persistence, sample_ledger
):
    persistence.put_ledger(
        628580,
        1,
        111,
        8,
        PersistedFleetLedger(
            ledger=sample_ledger,
            provenance=FleetMaterializationProvenance(turn_evidence_at_n=True),
        ),
    )
    old_generation = persistence.turn_invalidation_generation(628580, 1, 8, 111)
    ledger_written = threading.Event()
    reader_done = threading.Event()
    observed: list[tuple[int, bool]] = []
    write_player_ledger = persistence._write_player_ledger
    bump_turn_invalidations = persistence._bump_turn_invalidations

    def write_then_signal(*args) -> None:
        write_player_ledger(*args)
        ledger_written.set()

    def bump_once_the_reader_could_run(*args) -> None:
        # The reader can finish first only if this bump runs outside the hold.
        reader_done.wait(timeout=0.2)
        bump_turn_invalidations(*args)

    def read_generation_and_ledger() -> None:
        assert ledger_written.wait(timeout=5)
        with persistence.held_turn_generation(628580, 1, 8, 111) as generation:
            stored = persistence.get_ledger(628580, 1, 111, 8)
            observed.append((generation, stored is not None and stored.provenance.is_final))
        reader_done.set()

    reader = threading.Thread(target=read_generation_and_ledger)
    reader.start()
    with (
        patch.object(persistence, "_write_player_ledger", write_then_signal),
        patch.object(persistence, "_bump_turn_invalidations", bump_once_the_reader_could_run),
    ):
        persistence.put_ledger(
            628580,
            1,
            111,
            8,
            PersistedFleetLedger(ledger=sample_ledger, provenance=_final_provenance()),
        )
    reader.join(timeout=5)

    assert not reader.is_alive()
    assert observed == [(old_generation + 1, True)]


@pytest.mark.parametrize("has_non_final_prior", [False, True], ids=["missing", "non-final"])
def test_replace_non_final_put_writes_over_a_missing_or_non_final_ledger(
    persistence, sample_ledger, has_non_final_prior
):
    if has_non_final_prior:
        persistence.put_ledger(
            628580, 1, 111, 8, PersistedFleetLedger(ledger=replace(sample_ledger, records=[]))
        )

    persistence.put_ledger(
        628580,
        1,
        111,
        8,
        PersistedFleetLedger(ledger=sample_ledger),
        intent=FleetLedgerWriteIntent.REPLACE_NON_FINAL,
    )

    stored = persistence.get_ledger(628580, 1, 111, 8)
    assert stored is not None
    assert stored.ledger.records == sample_ledger.records


def test_replace_non_final_put_refuses_an_ensure_final_ledger(persistence, sample_ledger):
    final = PersistedFleetLedger(
        ledger=replace(sample_ledger, records=[]), provenance=_final_provenance()
    )
    persistence.put_ledger(628580, 1, 111, 8, final)
    before = persistence.get_ledger(628580, 1, 111, 8)
    turn_generation = persistence.turn_invalidation_generation(628580, 1, 8, 111)

    with pytest.raises(DiscardedWorkRefused):
        persistence.put_ledger(
            628580,
            1,
            111,
            8,
            PersistedFleetLedger(ledger=sample_ledger),
            intent=FleetLedgerWriteIntent.REPLACE_NON_FINAL,
        )

    assert persistence.get_ledger(628580, 1, 111, 8) == before
    assert persistence.turn_invalidation_generation(628580, 1, 8, 111) == turn_generation


def test_delete_player_ledgers_deletes_and_bumps_in_one_hold(persistence, sample_ledger):
    for turn in (110, 111):
        persistence.put_ledger(
            628580,
            1,
            turn,
            8,
            PersistedFleetLedger(ledger=sample_ledger, provenance=_final_provenance()),
        )
    old_generation = persistence.turn_invalidation_generation(628580, 1, 8, 111)
    old_player_epoch = persistence.player_invalidation_generation(628580, 1, 8)
    untouched_generation = persistence.turn_invalidation_generation(628580, 1, 8, 110)
    ledger_unlinked = threading.Event()
    reader_done = threading.Event()
    observed: list[tuple[int, bool]] = []
    unlink_player_ledger = persistence._unlink_player_ledger
    bump_player_and_turn_invalidations = persistence.bump_player_and_turn_invalidations

    def unlink_then_signal(*args) -> bool:
        removed = unlink_player_ledger(*args)
        ledger_unlinked.set()
        return removed

    def bump_once_the_reader_could_run(*args) -> None:
        # The reader can finish first only if this bump runs outside the hold.
        reader_done.wait(timeout=0.2)
        bump_player_and_turn_invalidations(*args)

    def read_generation_and_ledger() -> None:
        assert ledger_unlinked.wait(timeout=5)
        with persistence.held_turn_generation(628580, 1, 8, 111) as generation:
            observed.append((generation, persistence.has_ledger(628580, 1, 111, 8)))
        reader_done.set()

    reader = threading.Thread(target=read_generation_and_ledger)
    reader.start()
    with (
        patch.object(persistence, "_unlink_player_ledger", unlink_then_signal),
        patch.object(
            persistence,
            "bump_player_and_turn_invalidations",
            bump_once_the_reader_could_run,
        ),
    ):
        deleted = persistence.delete_player_ledgers(628580, 1, 8, (111, 112))
    reader.join(timeout=5)

    assert not reader.is_alive()
    assert observed == [(old_generation + 1, False)]
    assert deleted.turns == frozenset({111})
    assert persistence.has_ledger(628580, 1, 110, 8)
    assert persistence.player_invalidation_generation(628580, 1, 8) == old_player_epoch + 1
    assert persistence.turn_invalidation_generation(628580, 1, 8, 112) == 1
    assert persistence.turn_invalidation_generation(628580, 1, 8, 110) == untouched_generation


def test_delete_player_ledgers_defers_the_fleet_age_notification(persistence, sample_ledger):
    events: list[tuple[int, int]] = []
    persistence.on_fleet_age_identity_changed = lambda event: events.append(
        (event.turn, event.player_id)
    )
    for turn in (110, 111):
        persistence.put_ledger(628580, 1, turn, 8, PersistedFleetLedger(ledger=sample_ledger))
    events.clear()

    deleted = persistence.delete_player_ledgers(628580, 1, 8, (110, 111, 112))

    assert events == []
    assert deleted.deferred_notification is not None
    deleted.deferred_notification()
    assert events == [(110, 8), (111, 8)]


def test_delete_player_ledgers_has_no_notification_when_nothing_was_removed(persistence):
    persistence.on_fleet_age_identity_changed = lambda _event: None

    deleted = persistence.delete_player_ledgers(628580, 1, 8, (110,))

    assert deleted.turns == frozenset()
    assert deleted.deferred_notification is None
    assert persistence.player_invalidation_generation(628580, 1, 8) == 1
    assert persistence.turn_invalidation_generation(628580, 1, 8, 110) == 1


def test_unlink_player_ledgers_deletes_without_bumps_or_notification(persistence, sample_ledger):
    events = []
    persistence.on_fleet_age_identity_changed = events.append
    for turn in (110, 111):
        persistence.put_ledger(628580, 1, turn, 8, PersistedFleetLedger(ledger=sample_ledger))
    events.clear()

    removed = persistence.unlink_player_ledgers(628580, 1, 8, (110, 112))

    assert removed == frozenset({110})
    assert not persistence.has_ledger(628580, 1, 110, 8)
    assert persistence.has_ledger(628580, 1, 111, 8)
    assert events == []
    assert persistence.player_invalidation_generation(628580, 1, 8) == 0
    assert persistence.turn_invalidation_generation(628580, 1, 8, 110) == 0
