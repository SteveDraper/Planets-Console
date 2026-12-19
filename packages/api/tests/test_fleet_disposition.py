"""Fleet retirement: the retirability predicate, the one setter, and the pin caller."""

from __future__ import annotations

from typing import get_args

import pytest
from api.analytics.fleet.disposition import (
    ExactSetPinEvidence,
    FleetRetirementEvidence,
    FleetTradeSighting,
    retirable_record,
    retire_record,
)
from api.analytics.fleet.pinned_departure_retire import retire_exact_set_pinned_departures
from api.analytics.fleet.serialization import fleet_ship_record_from_json, fleet_ship_record_to_json
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetEvidenceEvent,
    FleetLastSeen,
    FleetRetiredLost,
    FleetRetiredTraded,
    FleetRetirement,
    FleetRetirementSource,
    FleetScoreboardDeparture,
    FleetShipClass,
    FleetShipRecord,
)
from api.analytics.military_score_inference.uncharacterized_roster_types import (
    ExactSetDeparturePin,
    ExactSetPinRecord,
)
from api.exceptions import FleetLedgerInvariantError

from tests.fleet_fixtures import retire_ledger_record, unobserved_placeholder

PLAYER_ID = 7
TURN = 6


BUILT_TURN = TURN - 1


def _ledger(*records: FleetShipRecord, warships: int = 0, freighters: int = 0):
    departures = (
        [FleetScoreboardDeparture(scoreboard_turn=TURN, warships=warships, freighters=freighters)]
        if warships or freighters
        else []
    )
    return FleetAcquisitionLedger(
        player_id=PLAYER_ID, records=list(records), scoreboard_departures=departures
    )


def _disposition_changes(record: FleetShipRecord) -> list[FleetEvidenceEvent]:
    return [event for event in record.events if event.kind == "disposition_change"]


# --- retirable_record ----------------------------------------------------------


def test_retirable_record_resolves_an_active_record_of_the_requested_class() -> None:
    record = unobserved_placeholder("w", "warship", built_scoreboard_turn=BUILT_TURN)

    retirable = retirable_record(_ledger(record), "w", "warship", {})

    assert retirable is not None
    assert retirable.record is record
    assert retirable.ship_class == "warship"


def test_retirable_record_gives_an_unclassified_record_the_requested_class() -> None:
    retirable = retirable_record(_ledger(FleetShipRecord(record_id="u")), "u", "freighter", {})

    assert retirable is not None
    assert retirable.ship_class == "freighter"


def test_retirable_record_is_none_for_an_unknown_id() -> None:
    assert (
        retirable_record(
            _ledger(unobserved_placeholder("w", "warship", built_scoreboard_turn=BUILT_TURN)),
            "other",
            "warship",
            {},
        )
        is None
    )


def test_retirable_record_is_none_for_a_non_active_record() -> None:
    merged = FleetShipRecord(record_id="m", disposition="merged")

    assert retirable_record(_ledger(merged), "m", "warship", {}) is None


def test_retirable_record_is_none_for_a_known_class_mismatch() -> None:
    assert (
        retirable_record(
            _ledger(unobserved_placeholder("f", "freighter", built_scoreboard_turn=BUILT_TURN)),
            "f",
            "warship",
            {},
        )
        is None
    )


# --- retire_record -------------------------------------------------------------


def test_retire_record_sets_disposition_retirement_and_one_matching_event() -> None:
    record = unobserved_placeholder("w", "warship", built_scoreboard_turn=BUILT_TURN)
    ledger = _ledger(record, warships=1)
    retirable = retirable_record(ledger, "w", "warship", {})
    assert retirable is not None

    retire_record(
        ledger,
        retirable,
        FleetRetiredTraded(counterparty_player_id=4),
        turn=TURN,
        evidence=ExactSetPinEvidence(),
    )

    assert record.disposition == "traded"
    assert record.retirement == FleetRetirement(
        outcome=FleetRetiredTraded(counterparty_player_id=4),
        turn=TURN,
        source="scores.inference",
        ship_class="warship",
        charged_departure_turn=TURN,
    )
    (event,) = _disposition_changes(record)
    assert event.turn == record.retirement.turn
    assert event.source == record.retirement.source
    assert event.payload == {
        "disposition": record.retirement.outcome.disposition,
        "shipClass": record.retirement.ship_class,
        "counterpartyPlayerId": 4,
        "chargedDepartureTurn": record.retirement.charged_departure_turn,
    }


def test_retire_record_with_no_room_is_unbacked() -> None:
    record = FleetShipRecord(record_id="u")
    ledger = _ledger(record, freighters=1)

    retire_ledger_record(ledger, "u", ship_class="warship", turn=TURN)

    assert record.disposition == "lost"
    assert record.retirement is not None
    assert record.retirement.charged_departure_turn is None
    (event,) = _disposition_changes(record)
    assert event.payload == {
        "disposition": "lost",
        "shipClass": "warship",
        "chargedDepartureTurn": None,
    }


def test_unclassified_record_is_charged_in_the_requested_class() -> None:
    record = FleetShipRecord(record_id="u")
    ledger = _ledger(record, freighters=1)

    retire_ledger_record(ledger, "u", ship_class="freighter", turn=TURN)

    assert record.retirement is not None
    assert record.retirement.ship_class == "freighter"
    assert record.retirement.charged_departure_turn == TURN


def test_retire_record_raises_on_a_token_retired_after_resolution() -> None:
    record = unobserved_placeholder("w", "warship", built_scoreboard_turn=BUILT_TURN)
    ledger = _ledger(record, warships=2)
    retirable = retirable_record(ledger, "w", "warship", {})
    assert retirable is not None
    retire_record(ledger, retirable, FleetRetiredLost(), turn=TURN, evidence=ExactSetPinEvidence())

    with pytest.raises(FleetLedgerInvariantError):
        retire_record(
            ledger, retirable, FleetRetiredLost(), turn=TURN, evidence=ExactSetPinEvidence()
        )
    assert len(_disposition_changes(record)) == 1


def test_every_evidence_member_declares_a_retirement_source() -> None:
    sources = [member.source for member in get_args(FleetRetirementEvidence)]

    assert sorted(sources) == sorted(get_args(FleetRetirementSource))


def test_exact_set_pin_evidence_adds_no_payload_fields() -> None:
    assert ExactSetPinEvidence.source == "scores.inference"
    assert ExactSetPinEvidence().payload_fields() == {}


def test_trade_sighting_declares_the_donor_trim_source_and_its_payload() -> None:
    sighting = FleetTradeSighting(ship_id=8, hull_id=16, built_turn_agreement="unknown")

    assert FleetTradeSighting.source == "fleet.donor_trim"
    assert sighting.payload_fields() == {
        "shipId": 8,
        "hullId": 16,
        "builtTurnAgreement": "unknown",
    }


@pytest.mark.parametrize("agreement", ["disagrees", "maybe"])
def test_trade_sighting_rejects_an_agreement_other_than_agrees_or_unknown(agreement) -> None:
    with pytest.raises(FleetLedgerInvariantError):
        FleetTradeSighting(ship_id=8, hull_id=16, built_turn_agreement=agreement)


def test_traded_retirement_from_a_trade_sighting_round_trips_through_serialization() -> None:
    record = unobserved_placeholder("w", "warship", built_scoreboard_turn=BUILT_TURN)
    record.last_seen = FleetLastSeen(turn=BUILT_TURN, x=100, y=100)
    ledger = _ledger(record, warships=1)
    retirable = retirable_record(ledger, "w", "warship", {})
    assert retirable is not None

    retire_record(
        ledger,
        retirable,
        FleetRetiredTraded(counterparty_player_id=4),
        turn=TURN,
        evidence=FleetTradeSighting(ship_id=8, hull_id=16, built_turn_agreement="agrees"),
    )

    assert record.retirement is not None
    assert record.retirement.source == "fleet.donor_trim"
    assert record.retirement.charged_departure_turn == TURN
    (event,) = _disposition_changes(record)
    assert event.source == "fleet.donor_trim"
    assert event.payload == {
        "disposition": "traded",
        "shipClass": "warship",
        "counterpartyPlayerId": 4,
        "chargedDepartureTurn": TURN,
        "shipId": 8,
        "hullId": 16,
        "builtTurnAgreement": "agrees",
    }
    wire = fleet_ship_record_to_json(record)
    restored = fleet_ship_record_from_json(wire)
    assert restored == record
    assert fleet_ship_record_to_json(restored) == wire


# --- pin caller ----------------------------------------------------------------


def _pin(ship_class: FleetShipClass, *entries: ExactSetPinRecord) -> ExactSetDeparturePin:
    return ExactSetDeparturePin(ship_class=ship_class, records=entries)


def _retire_pins(ledger: FleetAcquisitionLedger, *pins: ExactSetDeparturePin) -> None:
    retire_exact_set_pinned_departures(ledger, turn_number=TURN, pins=pins, hulls_by_id={})


def test_pin_retires_and_charges_its_own_turn() -> None:
    record = unobserved_placeholder("w", "warship", built_scoreboard_turn=BUILT_TURN)
    ledger = _ledger(record, warships=1)

    _retire_pins(ledger, _pin("warship", ExactSetPinRecord(record_id="w", disposition="lost")))

    assert record.disposition == "lost"
    assert record.retirement is not None
    assert record.retirement.charged_departure_turn == TURN


def test_pin_caller_skips_missing_non_active_and_mismatched_records() -> None:
    merged = FleetShipRecord(record_id="m", disposition="merged")
    freighter = unobserved_placeholder("f", "freighter", built_scoreboard_turn=BUILT_TURN)
    ledger = _ledger(merged, freighter, warships=3)

    _retire_pins(
        ledger,
        _pin(
            "warship",
            ExactSetPinRecord(record_id="missing", disposition="lost"),
            ExactSetPinRecord(record_id="m", disposition="lost"),
            ExactSetPinRecord(record_id="f", disposition="lost"),
        ),
    )

    assert merged.disposition == "merged"
    assert freighter.disposition == "active"
    assert all(record.retirement is None for record in ledger.records)
    assert not any(_disposition_changes(record) for record in ledger.records)


def test_traded_pin_without_counterparty_raises() -> None:
    record = unobserved_placeholder("w", "warship", built_scoreboard_turn=BUILT_TURN)
    ledger = _ledger(record, warships=1)

    with pytest.raises(FleetLedgerInvariantError):
        _retire_pins(
            ledger, _pin("warship", ExactSetPinRecord(record_id="w", disposition="traded"))
        )
    assert record.disposition == "active"
