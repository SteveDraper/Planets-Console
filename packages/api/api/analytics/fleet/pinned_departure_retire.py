"""Retire exact-set pinned departures from scores persist onto fleet@T.

Spec-only pins omit record ids and do not change disposition. Placeholder
departures are not ingested here -- they are skipped by fleet explode.
Contract: design-military-score-build-inference.md §3.12.
"""

from __future__ import annotations

from api.analytics.fleet.disposition import ExactSetPinEvidence, retirable_record, retire_record
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetRetiredLost,
    FleetRetiredTraded,
    FleetRetirementOutcome,
)
from api.analytics.military_score_inference.uncharacterized_roster_types import (
    ExactSetDeparturePin,
    ExactSetPinRecord,
)
from api.exceptions import FleetLedgerInvariantError
from api.models.components import Hull


def retire_exact_set_pinned_departures(
    ledger: FleetAcquisitionLedger,
    *,
    turn_number: int,
    pins: tuple[ExactSetDeparturePin, ...],
    hulls_by_id: dict[int, Hull],
) -> None:
    """Retire each record an exact-set pin names as lost or traded. Mutates ledger.

    A pin naming a record that is missing, no longer active, or of a known class
    other than the pin's is stale evidence: it is skipped and charges nothing.
    Spec-only persist supplies an empty pin list and is a no-op.
    """
    for pin in pins:
        for entry in pin.records:
            retirable = retirable_record(ledger, entry.record_id, pin.ship_class, hulls_by_id)
            if retirable is None:
                continue
            retire_record(
                ledger,
                retirable,
                _pin_outcome(entry),
                turn=turn_number,
                evidence=ExactSetPinEvidence(),
            )


def _pin_outcome(entry: ExactSetPinRecord) -> FleetRetirementOutcome:
    if entry.disposition == "lost":
        return FleetRetiredLost()
    if entry.counterparty_player_id is None:
        raise FleetLedgerInvariantError(
            f"exact-set pin trades record {entry.record_id} with no counterparty"
        )
    return FleetRetiredTraded(counterparty_player_id=entry.counterparty_player_id)
