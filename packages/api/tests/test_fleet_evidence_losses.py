"""Which fleet changes are evidence losses: marks that ask for more, and deleted ledgers."""

from __future__ import annotations

import threading
from dataclasses import replace

import pytest
from api.analytics.fleet.constants import FLEET_MATERIALIZATION_VERSION
from api.analytics.fleet.evidence_mark_store import FleetEvidenceMarkStore
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.fleet.serialization import (
    fleet_evidence_mark_from_json,
    persisted_fleet_ledger_to_json,
)
from api.analytics.fleet.types import FleetEvidenceMark

from tests.fleet_fixtures import final_fleet_ledger
from tests.off_mode_catch_up_helpers import write_evidence_mark
from tests.storage_failure_helpers import FailingDeleteBackend

GAME_ID = 628580
PERSPECTIVE = 1
PLAYER_ID = 8
OTHER_PLAYER_ID = 9

ABSENT = FleetEvidenceMark()


@pytest.fixture
def backend() -> FailingDeleteBackend:
    return FailingDeleteBackend()


@pytest.fixture
def fleet(backend) -> FleetSnapshotPersistenceService:
    return FleetSnapshotPersistenceService(backend)


def _losses(fleet: FleetSnapshotPersistenceService, player_id: int = PLAYER_ID) -> int:
    return fleet.evidence_losses.counts(((GAME_ID, PERSPECTIVE, player_id),))[0]


def _store_mark(fleet: FleetSnapshotPersistenceService, mark: FleetEvidenceMark) -> None:
    write_evidence_mark(
        fleet,
        GAME_ID,
        PERSPECTIVE,
        PLAYER_ID,
        generation=mark.evidence_generation,
        applies_from=mark.applies_from_turn,
    )


def _put_final_ledgers(fleet: FleetSnapshotPersistenceService, *turns: int) -> None:
    for turn in turns:
        fleet.put_ledger(GAME_ID, PERSPECTIVE, turn, PLAYER_ID, final_fleet_ledger(PLAYER_ID))


@pytest.mark.parametrize(
    ("earlier", "mark", "asks_for_more"),
    [
        pytest.param(ABSENT, ABSENT, False, id="absent-unchanged"),
        pytest.param(ABSENT, FleetEvidenceMark.first_at(5), True, id="first-mark"),
        pytest.param(FleetEvidenceMark(2, 5), FleetEvidenceMark(3, 5), True, id="raised"),
        pytest.param(FleetEvidenceMark(2, 5), FleetEvidenceMark(3, 9), True, id="raised-later"),
        pytest.param(FleetEvidenceMark(2, 5), FleetEvidenceMark(2, 4), True, id="widened"),
        pytest.param(FleetEvidenceMark(2, 5), FleetEvidenceMark(2, 5), False, id="unchanged"),
        pytest.param(FleetEvidenceMark(2, 5), FleetEvidenceMark(2, 6), False, id="moved-forward"),
        pytest.param(FleetEvidenceMark(2, 5), FleetEvidenceMark(2, None), True, id="bound-unset"),
        pytest.param(FleetEvidenceMark(2, None), FleetEvidenceMark(2, 5), False, id="bound-set"),
    ],
)
def test_asks_for_more_than(earlier, mark, asks_for_more):
    assert mark.asks_for_more_than(earlier) is asks_for_more


def test_a_mark_asks_for_more_exactly_when_it_puts_some_fleet_behind():
    bounds = (None, 3, 5)
    fleets = [(turn, generation) for turn in range(1, 8) for generation in range(4)]
    for earlier_generation in range(3):
        for raise_by in range(2):
            for earlier_bound in bounds:
                for bound in bounds:
                    earlier = FleetEvidenceMark(earlier_generation, earlier_bound)
                    mark = FleetEvidenceMark(earlier_generation + raise_by, bound)
                    puts_some_behind = any(
                        earlier.is_on_mark(*fleet) and not mark.is_on_mark(*fleet)
                        for fleet in fleets
                    )
                    assert mark.asks_for_more_than(earlier) is puts_some_behind, (earlier, mark)


def test_every_mark_change_that_asks_for_more_is_a_loss(fleet):
    _store_mark(fleet, FleetEvidenceMark.first_at(10))
    assert _losses(fleet) == 1

    _store_mark(fleet, FleetEvidenceMark(1, 6))
    assert _losses(fleet) == 2

    fleet.invalidate_player_ledgers_from_turn(GAME_ID, PERSPECTIVE, 9, PLAYER_ID, durable=True)
    assert fleet.evidence_mark(GAME_ID, PERSPECTIVE, PLAYER_ID) == FleetEvidenceMark(2, 6)
    assert _losses(fleet) == 3
    assert _losses(fleet, OTHER_PLAYER_ID) == 0


def test_a_first_durable_bump_is_a_loss(fleet):
    fleet.invalidate_player_ledgers_from_turn(GAME_ID, PERSPECTIVE, 9, PLAYER_ID, durable=True)

    assert _losses(fleet) == 1


def test_a_held_bump_is_not_a_loss(fleet):
    fleet.invalidate_player_ledgers_from_turn(GAME_ID, PERSPECTIVE, 9, PLAYER_ID)

    assert fleet.player_invalidation_generation(GAME_ID, PERSPECTIVE, PLAYER_ID) == 1
    assert _losses(fleet) == 0


def test_a_forward_move_and_an_unchanged_mark_are_not_losses(fleet):
    _store_mark(fleet, FleetEvidenceMark.first_at(4))
    losses_after_first_mark = _losses(fleet)

    _store_mark(fleet, FleetEvidenceMark.first_at(4))
    _put_final_ledgers(fleet, 4)

    assert fleet.evidence_mark(GAME_ID, PERSPECTIVE, PLAYER_ID) == FleetEvidenceMark(1, 5)
    assert _losses(fleet) == losses_after_first_mark


def test_a_mark_replace_that_finds_another_mark_changes_nothing(fleet):
    stored = FleetEvidenceMark(2, 5)
    _store_mark(fleet, stored)
    losses_before = _losses(fleet)

    is_replaced = fleet.replace_evidence_mark_if_unchanged(
        GAME_ID,
        PERSPECTIVE,
        PLAYER_ID,
        expected=FleetEvidenceMark(2, 4),
        updated=FleetEvidenceMark(3, 3),
    )

    assert not is_replaced
    assert fleet.stored_evidence_mark(GAME_ID, PERSPECTIVE, PLAYER_ID) == stored
    assert _losses(fleet) == losses_before


def test_a_forward_move_cannot_land_between_a_mark_replace_and_its_compare(
    fleet, backend, monkeypatch
):
    """A final ledger at the bound moves it forward; the replace must not write over that move."""
    _store_mark(fleet, FleetEvidenceMark(1, 5))
    mark_key = FleetEvidenceMarkStore.key(GAME_ID, PERSPECTIVE, PLAYER_ID)
    store = backend.put
    stored_marks: list[FleetEvidenceMark] = []
    finish_turn_five = threading.Thread(target=_put_final_ledgers, args=(fleet, 5), daemon=True)

    def finish_turn_five_before_the_first_mark_write(key, value) -> None:
        if key != mark_key:
            store(key, value)
            return
        if finish_turn_five.ident is None:
            finish_turn_five.start()
            # Ends here only if nothing keeps the forward move out of the replace.
            finish_turn_five.join(timeout=0.2)
        store(key, value)
        stored_marks.append(fleet_evidence_mark_from_json(value))

    monkeypatch.setattr(backend, "put", finish_turn_five_before_the_first_mark_write)

    is_replaced = fleet.replace_evidence_mark_if_unchanged(
        GAME_ID,
        PERSPECTIVE,
        PLAYER_ID,
        expected=FleetEvidenceMark(1, 5),
        updated=FleetEvidenceMark(1, 3),
    )
    finish_turn_five.join(timeout=10)

    assert is_replaced
    assert not finish_turn_five.is_alive()
    assert stored_marks == [FleetEvidenceMark(1, 3)]


def test_a_mark_that_fails_to_store_is_not_a_loss(fleet, backend, monkeypatch):
    def failing_put(_key, _value):
        raise OSError("disk failure")

    monkeypatch.setattr(backend, "put", failing_put)
    with pytest.raises(OSError):
        _store_mark(fleet, FleetEvidenceMark.first_at(4))

    assert _losses(fleet) == 0


def test_deleting_ledgers_is_one_loss_per_file_removed(fleet):
    _put_final_ledgers(fleet, 4, 5)

    fleet.delete_player_ledgers(GAME_ID, PERSPECTIVE, PLAYER_ID, (4, 5, 6))
    assert _losses(fleet) == 2

    fleet.delete_player_ledgers(GAME_ID, PERSPECTIVE, PLAYER_ID, (4, 5, 6))
    assert _losses(fleet) == 2
    assert _losses(fleet, OTHER_PLAYER_ID) == 0


def test_a_ledger_delete_failing_partway_counts_the_files_already_removed(fleet, backend):
    _put_final_ledgers(fleet, 4, 5)
    backend.failing_key = fleet.ledger_key(GAME_ID, PERSPECTIVE, 5, PLAYER_ID)

    with pytest.raises(OSError):
        fleet.unlink_player_ledgers(GAME_ID, PERSPECTIVE, PLAYER_ID, (4, 5))

    assert _losses(fleet) == 1


def test_dropping_a_stale_version_ledger_on_read_is_not_a_loss(fleet, backend):
    stale = replace(
        final_fleet_ledger(PLAYER_ID), materialization_version=FLEET_MATERIALIZATION_VERSION - 1
    )
    backend.put(
        fleet.ledger_key(GAME_ID, PERSPECTIVE, 4, PLAYER_ID), persisted_fleet_ledger_to_json(stale)
    )

    assert not fleet.has_final_ledger(GAME_ID, PERSPECTIVE, 4, PLAYER_ID)
    assert fleet.list_ledger_player_ids(GAME_ID, PERSPECTIVE, 4) == []
    assert _losses(fleet) == 0
