"""Fleet ledger semantic invariants, and their check at the start of put_ledger."""

from __future__ import annotations

import pytest
from api.analytics.fleet.constants import FLEET_MATERIALIZATION_VERSION
from api.analytics.fleet.ledger_invariants import validate_fleet_ledger
from api.analytics.fleet.ledger_write_notice import register_fleet_ledger_write_listener
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.fleet.serialization import (
    persisted_fleet_ledger_from_json,
    persisted_fleet_ledger_to_json,
)
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetFieldKnown,
    FleetRetiredLost,
    FleetRetiredTraded,
    FleetRetirement,
    FleetScoreboardDeparture,
    FleetShipClass,
    FleetShipDisposition,
    FleetShipRecord,
    FleetShipRecordFields,
    PersistedFleetLedger,
)
from api.exceptions import FleetLedgerInvariantError
from api.storage.memory_asset import MemoryAssetBackend

from tests.fleet_fixtures import retire_ledger_record

GAME_ID = 628580
PERSPECTIVE = 1
TURN = 6
PLAYER_ID = 8


def _with_ship_id(record_id: str, ship_id: int, disposition: FleetShipDisposition = "active"):
    return FleetShipRecord(
        record_id=record_id,
        disposition=disposition,
        fields=FleetShipRecordFields(ship_id=FleetFieldKnown(ship_id)),
    )


def _retirement(
    *,
    ship_class: FleetShipClass = "warship",
    charged_departure_turn: int | None = None,
) -> FleetRetirement:
    return FleetRetirement(
        outcome=FleetRetiredLost(),
        turn=TURN,
        source="scores.inference",
        ship_class=ship_class,
        charged_departure_turn=charged_departure_turn,
    )


def _lost(record_id: str, retirement: FleetRetirement | None) -> FleetShipRecord:
    return FleetShipRecord(record_id=record_id, disposition="lost", retirement=retirement)


def _departure(turn: int = TURN, *, warships: int = 1, freighters: int = 0):
    return FleetScoreboardDeparture(scoreboard_turn=turn, warships=warships, freighters=freighters)


def _ledger(*records: FleetShipRecord, departures=()) -> FleetAcquisitionLedger:
    return FleetAcquisitionLedger(
        player_id=PLAYER_ID, records=list(records), scoreboard_departures=list(departures)
    )


def _valid_ledger() -> FleetAcquisitionLedger:
    ledger = _ledger(
        _with_ship_id("a", 301),
        _with_ship_id("b", 302),
        FleetShipRecord(record_id="leaving"),
        departures=[_departure(5), _departure(TURN, warships=1, freighters=1)],
    )
    retire_ledger_record(ledger, "leaving", ship_class="warship", turn=TURN)
    retire_ledger_record(
        ledger,
        "b",
        FleetRetiredTraded(counterparty_player_id=3),
        ship_class="freighter",
        turn=TURN,
    )
    return ledger


# --- validate_fleet_ledger -----------------------------------------------------


def test_a_ledger_built_through_the_setter_is_valid() -> None:
    validate_fleet_ledger(_valid_ledger())


@pytest.mark.parametrize("disposition", ["merged", "lost"])
def test_a_non_active_row_may_share_a_known_id_with_an_active_row(disposition) -> None:
    ledger = _ledger(_with_ship_id("live", 301), _with_ship_id("old", 301))
    if disposition == "lost":
        retire_ledger_record(ledger, "old", turn=TURN)
    else:
        ledger.records[1].disposition = "merged"

    validate_fleet_ledger(ledger)


@pytest.mark.parametrize(
    "ledger",
    [
        pytest.param(
            _ledger(_with_ship_id("a", 301), _with_ship_id("b", 301)),
            id="two-active-rows-one-known-id",
        ),
        pytest.param(_ledger(_lost("lost", None)), id="lost-without-retirement"),
        pytest.param(
            _ledger(FleetShipRecord(record_id="traded", disposition="traded", retirement=None)),
            id="traded-without-retirement",
        ),
        pytest.param(
            _ledger(FleetShipRecord(record_id="active", retirement=_retirement())),
            id="active-with-retirement",
        ),
        pytest.param(
            _ledger(
                FleetShipRecord(
                    record_id="unknown", disposition="unknown", retirement=_retirement()
                )
            ),
            id="unknown-with-retirement",
        ),
        pytest.param(
            _ledger(
                FleetShipRecord(record_id="tag", disposition="traded", retirement=_retirement())
            ),
            id="disposition-differs-from-outcome",
        ),
        pytest.param(
            _ledger(_lost("x", _retirement(charged_departure_turn=TURN))),
            id="charge-names-a-missing-entry",
        ),
        pytest.param(
            _ledger(
                _lost("x", _retirement(ship_class="freighter", charged_departure_turn=TURN)),
                departures=[_departure()],
            ),
            id="charge-names-an-entry-without-that-class",
        ),
        pytest.param(
            _ledger(
                _lost("x", _retirement(charged_departure_turn=TURN)),
                _lost("y", _retirement(charged_departure_turn=TURN)),
                departures=[_departure()],
            ),
            id="entry-over-charged",
        ),
        pytest.param(
            _ledger(departures=[_departure(), _departure(freighters=1)]),
            id="duplicate-departure-turn",
        ),
    ],
)
def test_invariant_violations_raise(ledger) -> None:
    with pytest.raises(FleetLedgerInvariantError):
        validate_fleet_ledger(ledger)


# --- put_ledger ----------------------------------------------------------------


@pytest.fixture
def backend():
    return MemoryAssetBackend(initial={})


@pytest.fixture
def persistence(backend):
    return FleetSnapshotPersistenceService(backend)


def _invalid_ledger() -> FleetAcquisitionLedger:
    return _ledger(_lost("lost", None))


def _store_raw(backend, persistence, persisted: PersistedFleetLedger) -> dict:
    body = persisted_fleet_ledger_to_json(persisted)
    backend.put(persistence.ledger_key(GAME_ID, PERSPECTIVE, TURN, PLAYER_ID), body)
    return body


def test_put_ledger_refuses_an_invalid_ledger_before_the_write_notice(persistence) -> None:
    notices = []

    def listener(notice):
        notices.append(notice)
        return lambda: None

    unregister = register_fleet_ledger_write_listener(listener)
    try:
        with pytest.raises(FleetLedgerInvariantError):
            persistence.put_ledger(
                GAME_ID,
                PERSPECTIVE,
                TURN,
                PLAYER_ID,
                PersistedFleetLedger(ledger=_invalid_ledger()),
            )
    finally:
        unregister()

    assert notices == []
    assert persistence.peek_ledger(GAME_ID, PERSPECTIVE, TURN, PLAYER_ID) is None


def test_structural_decodes_of_an_invalid_body_do_not_raise(backend, persistence) -> None:
    body = _store_raw(
        backend,
        persistence,
        PersistedFleetLedger(
            ledger=_invalid_ledger(), materialization_version=FLEET_MATERIALIZATION_VERSION
        ),
    )

    peeked = persistence.peek_ledger(GAME_ID, PERSPECTIVE, TURN, PLAYER_ID)
    assert peeked is not None
    assert peeked.ledger == _invalid_ledger()
    assert persisted_fleet_ledger_from_json(body).ledger == _invalid_ledger()


def test_a_stored_invalid_current_body_does_not_block_a_later_put(backend, persistence) -> None:
    _store_raw(
        backend,
        persistence,
        PersistedFleetLedger(
            ledger=_invalid_ledger(), materialization_version=FLEET_MATERIALIZATION_VERSION
        ),
    )

    ledger = _valid_ledger()

    persistence.put_ledger(
        GAME_ID, PERSPECTIVE, TURN, PLAYER_ID, PersistedFleetLedger(ledger=ledger)
    )

    stored = persistence.get_ledger(GAME_ID, PERSPECTIVE, TURN, PLAYER_ID)
    assert stored is not None
    assert stored.ledger == ledger


def test_a_previous_version_body_with_a_lost_row_reads_stale_without_raising(
    backend, persistence
) -> None:
    _store_raw(
        backend,
        persistence,
        PersistedFleetLedger(
            ledger=_invalid_ledger(), materialization_version=FLEET_MATERIALIZATION_VERSION - 1
        ),
    )

    peeked = persistence.peek_ledger(GAME_ID, PERSPECTIVE, TURN, PLAYER_ID)
    assert peeked is not None
    assert peeked.ledger.scoreboard_departures == []
    assert persistence.get_ledger(GAME_ID, PERSPECTIVE, TURN, PLAYER_ID) is None
