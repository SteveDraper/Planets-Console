"""Reopening one player's fleet ledgers over the turns a changed re-run affects."""

from __future__ import annotations

import threading

import pytest
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.fleet.types import FleetEvidenceMark, RerunAffectedTurns
from api.exceptions import DiscardedWorkRefused
from api.storage.memory_asset import MemoryAssetBackend

from tests.fleet_fixtures import final_fleet_ledger
from tests.off_mode_catch_up_helpers import write_evidence_mark

GAME_ID = 628580
PERSPECTIVE = 1
PLAYER_ID = 8
OTHER_PLAYER_ID = 9

ABSENT = FleetEvidenceMark()
FROM_FIVE = RerunAffectedTurns(first=5, last=None, mark_reopens_from=5)
# Row 6 of a game whose first reliable turn is 6: the backfill turns go too.
FROM_FIRST_RELIABLE = RerunAffectedTurns(first=2, last=None, mark_reopens_from=6)
BACKFILL_ONLY = RerunAffectedTurns(first=4, last=5, mark_reopens_from=None)


class _RecordingBackend(MemoryAssetBackend):
    """Memory backend that lists its writes and deletes in order."""

    def __init__(self) -> None:
        super().__init__(initial={})
        self.changes: list[tuple[str, str]] = []

    def put(self, key, value) -> None:
        self.changes.append(("put", key))
        super().put(key, value)

    def delete(self, key) -> None:
        self.changes.append(("delete", key))
        super().delete(key)


@pytest.fixture
def backend() -> _RecordingBackend:
    return _RecordingBackend()


@pytest.fixture
def fleet(backend) -> FleetSnapshotPersistenceService:
    """Final ledgers at turns 3 to 8 for two players, and no mark."""
    fleet = FleetSnapshotPersistenceService(backend)
    for player_id in (PLAYER_ID, OTHER_PLAYER_ID):
        for turn in range(3, 9):
            _put_final_ledger(fleet, turn, player_id)
    backend.changes.clear()
    return fleet


def _put_final_ledger(
    fleet: FleetSnapshotPersistenceService,
    turn: int,
    player_id: int = PLAYER_ID,
    *,
    expected_player_epoch: int | None = None,
) -> None:
    fleet.put_ledger(
        GAME_ID,
        PERSPECTIVE,
        turn,
        player_id,
        final_fleet_ledger(player_id),
        expected_player_epoch=expected_player_epoch,
    )


def _store_mark(fleet: FleetSnapshotPersistenceService, mark: FleetEvidenceMark) -> None:
    write_evidence_mark(
        fleet,
        GAME_ID,
        PERSPECTIVE,
        PLAYER_ID,
        generation=mark.evidence_generation,
        applies_from=mark.applies_from_turn,
    )


def _reopen(fleet: FleetSnapshotPersistenceService, affected: RerunAffectedTurns):
    return fleet.reopen_player_ledgers(GAME_ID, PERSPECTIVE, PLAYER_ID, affected)


def _mark(fleet: FleetSnapshotPersistenceService) -> FleetEvidenceMark:
    return fleet.stored_evidence_mark(GAME_ID, PERSPECTIVE, PLAYER_ID)


def _ledger_turns(fleet: FleetSnapshotPersistenceService, player_id: int = PLAYER_ID) -> set[int]:
    by_player = fleet.stored_ledger_turns_from(GAME_ID, PERSPECTIVE, 1)
    return set(by_player.get(player_id, frozenset()))


# --- The mark ---


@pytest.mark.parametrize(
    ("mark", "reopened"),
    [
        pytest.param(ABSENT, FleetEvidenceMark.first_at(5), id="absent"),
        pytest.param(FleetEvidenceMark(3, None), FleetEvidenceMark(3, None), id="no-start-turn"),
        pytest.param(FleetEvidenceMark(3, 9), FleetEvidenceMark(3, 5), id="starts-later"),
        pytest.param(FleetEvidenceMark(3, 5), FleetEvidenceMark(3, 5), id="starts-there"),
        pytest.param(FleetEvidenceMark(3, 2), FleetEvidenceMark(3, 2), id="starts-earlier"),
    ],
)
def test_a_reopened_mark_covers_the_turn_and_keeps_its_generation(fleet, mark, reopened) -> None:
    assert mark.reopened_from(5) == reopened

    if not mark.is_absent:
        _store_mark(fleet, mark)
    _reopen(fleet, FROM_FIVE)

    assert _mark(fleet) == reopened


@pytest.mark.parametrize("mark", [FleetEvidenceMark(3, 5), FleetEvidenceMark(3, None)])
def test_a_mark_that_already_covers_the_turn_is_not_written(fleet, backend, mark) -> None:
    _store_mark(fleet, mark)
    backend.changes.clear()

    _reopen(fleet, FROM_FIVE)

    assert backend.changes
    assert not [key for change, key in backend.changes if change == "put"]


def test_moving_the_mark_back_is_an_evidence_loss_even_with_no_ledger_to_delete(backend) -> None:
    fleet = FleetSnapshotPersistenceService(backend)
    _store_mark(fleet, FleetEvidenceMark(3, 9))
    watch = fleet.evidence_losses.watch((GAME_ID, PERSPECTIVE, PLAYER_ID))

    _reopen(fleet, FROM_FIVE)

    assert watch.has_losses


@pytest.mark.parametrize("mark", [ABSENT, FleetEvidenceMark(3, 9)])
def test_backfill_turns_reopen_without_touching_the_mark(fleet, mark) -> None:
    if not mark.is_absent:
        _store_mark(fleet, mark)

    _reopen(fleet, BACKFILL_ONLY)

    assert _mark(fleet) == mark
    assert _ledger_turns(fleet) == {3, 6, 7, 8}


# --- The ledgers ---


def test_only_the_players_ledgers_in_the_range_go(fleet) -> None:
    deleted = _reopen(fleet, FROM_FIVE)

    assert deleted.turns == {5, 6, 7, 8}
    assert _ledger_turns(fleet) == {3, 4}
    assert _ledger_turns(fleet, OTHER_PLAYER_ID) == set(range(3, 9))
    assert all(fleet.has_final_ledger(GAME_ID, PERSPECTIVE, turn, PLAYER_ID) for turn in (3, 4))


def test_the_first_reliable_row_reopens_the_backfill_ledgers_but_not_the_mark_there(fleet) -> None:
    _reopen(fleet, FROM_FIRST_RELIABLE)

    assert _ledger_turns(fleet) == set()
    assert _mark(fleet) == FleetEvidenceMark.first_at(6)


def test_the_mark_is_stored_before_any_ledger_goes(fleet, backend) -> None:
    _reopen(fleet, FROM_FIVE)

    mark_write, *ledger_deletes = backend.changes
    assert mark_write == ("put", fleet.evidence_mark_key(GAME_ID, PERSPECTIVE, PLAYER_ID))
    assert set(ledger_deletes) == {
        ("delete", fleet.ledger_key(GAME_ID, PERSPECTIVE, turn, PLAYER_ID)) for turn in (5, 6, 7, 8)
    }


def test_a_ledger_saved_just_before_the_hold_goes_too(fleet) -> None:
    reopening = threading.Thread(target=_reopen, args=(fleet, FROM_FIVE), daemon=True)

    with fleet.held_turn_generation(GAME_ID, PERSPECTIVE, PLAYER_ID, 9):
        reopening.start()
        # Long enough to list the turns first, if the listing were outside the hold.
        reopening.join(timeout=0.2)
        _put_final_ledger(fleet, 9)
    reopening.join(timeout=10)

    assert not reopening.is_alive()
    assert _ledger_turns(fleet) == {3, 4}


def test_a_write_built_before_the_reopening_is_refused(fleet) -> None:
    epoch = fleet.player_invalidation_generation(GAME_ID, PERSPECTIVE, PLAYER_ID)

    _reopen(fleet, FROM_FIVE)

    with pytest.raises(DiscardedWorkRefused):
        _put_final_ledger(fleet, 6, expected_player_epoch=epoch)
    assert _ledger_turns(fleet) == {3, 4}


def test_the_fleet_age_removals_are_left_to_the_caller(fleet) -> None:
    removed_turns: list[int] = []
    fleet.on_fleet_age_identity_changed = lambda event: removed_turns.append(event.turn)

    deleted = _reopen(fleet, BACKFILL_ONLY)

    assert removed_turns == []
    assert deleted.deferred_notification is not None
    deleted.deferred_notification()
    assert removed_turns == [4, 5]
