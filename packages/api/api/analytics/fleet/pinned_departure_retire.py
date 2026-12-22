"""Retire exact-set pinned departures from scores persist onto fleet@T.

Spec-only pins omit record ids and do not change disposition. Placeholder
departures are not ingested here -- they are skipped by fleet explode.
Contract: design-military-score-build-inference.md §3.12.
"""

from __future__ import annotations

from collections.abc import Mapping

from api.analytics.fleet.disposition import (
    ExactSetPinEvidence,
    FleetTradeSighting,
    retirable_record,
    retire_record,
)
from api.analytics.fleet.field_constraints import known_ship_id_value
from api.analytics.fleet.known_ship_identity import foreign_transfer_agreement
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetRetiredLost,
    FleetRetiredTraded,
    FleetRetirementOutcome,
    FleetShipClass,
    FleetShipRecord,
)
from api.analytics.military_score_inference.uncharacterized_roster_types import (
    DepartureReceiver,
    ExactSetDeparturePin,
    ExactSetPinRecord,
)
from api.concepts.ship_id_holds import live_sightings_by_id
from api.concepts.turn_component_catalog import hulls_by_id
from api.exceptions import FleetLedgerInvariantError
from api.models.game import TurnInfo
from api.models.ship import Ship


def retire_exact_set_pinned_departures(
    ledger: FleetAcquisitionLedger,
    turn: TurnInfo,
    *,
    pins: tuple[ExactSetDeparturePin, ...],
    departure_receivers: tuple[DepartureReceiver, ...] | None,
) -> None:
    """Retire each record an exact-set pin names as lost or traded. Mutates ledger.

    When ``turn`` shows the record's known ship id under another owner, the record
    is traded to that owner whatever the pin says. ``departure_receivers`` are the
    scores row's; each event records those of its pin's class.

    A pin naming a record that is missing, no longer active, or of a known class
    other than the pin's is stale evidence: it is skipped and charges nothing.
    Spec-only persist supplies an empty pin list and is a no-op.
    """
    catalog_hulls = hulls_by_id(turn)
    live_sightings = live_sightings_by_id(turn)
    for pin in pins:
        candidate_receivers = _receivers_of_class(departure_receivers, pin.ship_class)
        for entry in pin.records:
            retirable = retirable_record(ledger, entry.record_id, pin.ship_class, catalog_hulls)
            if retirable is None:
                continue
            transfer = _sighted_transfer(retirable.record, live_sightings, ledger.player_id)
            outcome, sighting = transfer if transfer is not None else (_pin_outcome(entry), None)
            retire_record(
                ledger,
                retirable,
                outcome,
                turn=turn.settings.turn,
                evidence=ExactSetPinEvidence(
                    candidate_receivers=candidate_receivers,
                    sighting=sighting,
                ),
            )


def _receivers_of_class(
    departure_receivers: tuple[DepartureReceiver, ...] | None,
    ship_class: FleetShipClass,
) -> tuple[DepartureReceiver, ...] | None:
    """The row's receivers of one class; None when the row did not record receivers."""
    if departure_receivers is None:
        return None
    return tuple(receiver for receiver in departure_receivers if receiver.ship_class == ship_class)


def _sighted_transfer(
    record: FleetShipRecord,
    live_sightings: Mapping[int, Ship],
    player_id: int,
) -> tuple[FleetRetiredTraded, FleetTradeSighting] | None:
    """The trade to the owner a live sighting shows for the record's ship, with that sighting.

    None when no sighting shows the record's ship under an owner other than ``player_id``.
    """
    ship_id = known_ship_id_value(record)
    ship = live_sightings.get(ship_id) if ship_id is not None else None
    if ship is None:
        return None
    agreement = foreign_transfer_agreement(record, ship, player_id)
    if agreement is None:
        return None
    return (
        FleetRetiredTraded(counterparty_player_id=ship.ownerid),
        FleetTradeSighting(ship_id=ship.id, hull_id=ship.hullid, built_turn_agreement=agreement),
    )


def _pin_outcome(entry: ExactSetPinRecord) -> FleetRetirementOutcome:
    """The outcome the pin itself names."""
    if entry.disposition == "lost":
        return FleetRetiredLost()
    if entry.counterparty_player_id is None:
        raise FleetLedgerInvariantError(
            f"exact-set pin trades record {entry.record_id} with no counterparty"
        )
    return FleetRetiredTraded(counterparty_player_id=entry.counterparty_player_id)
