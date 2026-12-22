"""Fleet retirement: which records may retire, and the one setter that retires them.

A **fleet retirement** takes an active record out of the fleet as lost or traded.
``retirable_record`` is the single retirability rule; ``retire_record`` sets the
disposition, the typed ``FleetRetirement`` (with its departure charge) and the
``disposition_change`` event together on one record.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import ClassVar, get_args

from api.analytics.fleet.scoreboard_departures import charge_departure
from api.analytics.fleet.serialization import append_fleet_evidence_event
from api.analytics.fleet.ship_class import record_ship_class
from api.analytics.fleet.types import (
    DONOR_TRIM_EVENT_SOURCE,
    SCORES_INFERENCE_EVENT_SOURCE,
    FleetAcquisitionLedger,
    FleetEvidenceEvent,
    FleetRetiredTraded,
    FleetRetirement,
    FleetRetirementOutcome,
    FleetRetirementSource,
    FleetShipClass,
    RetirableRecord,
    TransferBuiltTurnAgreement,
)
from api.analytics.military_score_inference.uncharacterized_roster_types import DepartureReceiver
from api.exceptions import FleetLedgerInvariantError
from api.models.components import Hull
from api.serialization.uncharacterized_roster import departure_receivers_to_json


@dataclass(frozen=True)
class ExactSetPinEvidence:
    """A held scores exact-set pin named the record as departed on its scoreboard turn.

    ``candidate_receivers`` are the scores row's possible receivers of the pin's
    class: empty when none were found, None when the row did not record them. They
    are a hint, not exhaustive. ``sighting`` is the same turn's sighting of the
    record's ship under another owner, when there is one.
    """

    source: ClassVar[FleetRetirementSource] = SCORES_INFERENCE_EVENT_SOURCE
    candidate_receivers: tuple[DepartureReceiver, ...] | None
    sighting: FleetTradeSighting | None

    def payload_fields(self) -> dict[str, object]:
        payload: dict[str, object] = {}
        if self.candidate_receivers is not None:
            payload["candidateReceivers"] = departure_receivers_to_json(self.candidate_receivers)
        if self.sighting is not None:
            payload.update(self.sighting.payload_fields())
        return payload


@dataclass(frozen=True)
class FleetTradeSighting:
    """This turn's sighting of the record's known ship id under another owner.

    The counterparty is the retirement outcome's; this names the sighted ship.
    ``source`` applies when the sighting itself retired the record, not when it is
    part of ``ExactSetPinEvidence``.
    Raises ``FleetLedgerInvariantError`` when ``built_turn_agreement`` is not
    a ``TransferBuiltTurnAgreement``.
    """

    source: ClassVar[FleetRetirementSource] = DONOR_TRIM_EVENT_SOURCE
    ship_id: int
    hull_id: int
    built_turn_agreement: TransferBuiltTurnAgreement

    def __post_init__(self) -> None:
        if self.built_turn_agreement not in get_args(TransferBuiltTurnAgreement):
            raise FleetLedgerInvariantError(
                f"trade sighting of ship {self.ship_id} has built-turn agreement "
                f"{self.built_turn_agreement!r}; a transfer needs one of "
                f"{get_args(TransferBuiltTurnAgreement)}"
            )

    def payload_fields(self) -> dict[str, object]:
        return {
            "shipId": self.ship_id,
            "hullId": self.hull_id,
            "builtTurnAgreement": self.built_turn_agreement,
        }


# What justified a retirement; each member declares its retirement source.
FleetRetirementEvidence = ExactSetPinEvidence | FleetTradeSighting


def retirable_record(
    ledger: FleetAcquisitionLedger,
    record_id: str,
    ship_class: FleetShipClass,
    hulls_by_id: dict[int, Hull],
) -> RetirableRecord | None:
    """The active record ``record_id`` resolved for retirement from ``ship_class``.

    None when the ledger has no such record, the record is not active, or its
    known class differs from ``ship_class`` (a charge must land in the pool the
    row leaves). A record of unknown class leaves ``ship_class``.
    """
    record = next((record for record in ledger.records if record.record_id == record_id), None)
    if record is None or record.disposition != "active":
        return None
    known_class = record_ship_class(record, hulls_by_id)
    if known_class is not None and known_class != ship_class:
        return None
    return RetirableRecord(record=record, ship_class=ship_class)


def retire_record(
    ledger: FleetAcquisitionLedger,
    retirable: RetirableRecord,
    outcome: FleetRetirementOutcome,
    *,
    turn: int,
    evidence: FleetRetirementEvidence,
) -> None:
    """Retire ``retirable`` at ``turn``. Mutates its record.

    The charge is chosen here, once, by the evidence source's charge mode.
    Raises ``FleetLedgerInvariantError`` when the record stopped being active
    after it was resolved.
    """
    record = retirable.record
    if record.disposition != "active":
        raise FleetLedgerInvariantError(
            f"fleet record {record.record_id} of player {ledger.player_id} is "
            f"{record.disposition}, not active, and cannot be retired"
        )
    retirement = FleetRetirement(
        outcome=outcome,
        turn=turn,
        source=evidence.source,
        ship_class=retirable.ship_class,
        charged_departure_turn=charge_departure(
            ledger, retirable, turn=turn, source=evidence.source
        ),
    )
    event = FleetEvidenceEvent(
        event_id=str(uuid.uuid4()),
        kind="disposition_change",
        turn=retirement.turn,
        source=retirement.source,
        payload=_disposition_change_payload(retirement, evidence),
    )
    record.disposition = outcome.disposition
    record.retirement = retirement
    append_fleet_evidence_event(record, event)


def _disposition_change_payload(
    retirement: FleetRetirement,
    evidence: FleetRetirementEvidence,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "disposition": retirement.outcome.disposition,
        "shipClass": retirement.ship_class,
    }
    if isinstance(retirement.outcome, FleetRetiredTraded):
        payload["counterpartyPlayerId"] = retirement.outcome.counterparty_player_id
    payload["chargedDepartureTurn"] = retirement.charged_departure_turn
    payload.update(evidence.payload_fields())
    return payload
