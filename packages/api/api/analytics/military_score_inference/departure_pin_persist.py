"""Exact-set departure pin persist records for fleet@T retirement.

Spec-only pins omit a record-id list. Unique-fill is not a pin.
Contract: design-military-score-build-inference.md §3.12.
"""

from __future__ import annotations

from api.analytics.fleet.types import FleetShipClass
from api.analytics.military_score_inference.count_lattice import DeparturePin
from api.analytics.military_score_inference.public_scoreboard_pairing import (
    PublicScoreboardPairing,
    column_drop,
)
from api.analytics.military_score_inference.uncharacterized_roster_types import (
    ExactSetDeparturePin,
    ExactSetPinRecord,
)


def persistable_departure_pins(
    pins: tuple[DeparturePin, ...],
    pairing: PublicScoreboardPairing,
) -> tuple[ExactSetDeparturePin, ...]:
    """Named exact-set record ids plus lost vs traded for scores persist.

    Spec-only and fail pins omit the retirement list. Only a trade marks a record
    traded: a gift explains a departure no better than a loss does, so its
    players stay in the row's ``departure_receivers`` and the record is lost.

    Trade counterparties for a class come from ``pairing.trades`` in match order,
    repeated by that class's outgoing count. They are assigned in that order to
    ``pin.record_ids``, which is remainder-set order after alibi cull (prior-ledger
    records still in the class, in ledger order). The first N named ids are traded;
    any remaining named ids are lost. Assignment is FIFO on those two sequences, not
    hull matching.
    """
    exact_set_pins: list[ExactSetDeparturePin] = []
    for pin in pins:
        if pin.kind != "exact_set" or not pin.record_ids:
            continue
        exact_set_pins.append(
            ExactSetDeparturePin(
                ship_class=pin.ship_class,
                records=_retirements_for_class(pin.ship_class, pin.record_ids, pairing),
            )
        )
    return tuple(exact_set_pins)


def _retirements_for_class(
    ship_class: FleetShipClass,
    record_ids: tuple[str, ...],
    pairing: PublicScoreboardPairing,
) -> tuple[ExactSetPinRecord, ...]:
    remaining_traded = _traded_counterparties(ship_class, pairing)
    records: list[ExactSetPinRecord] = []
    for record_id in record_ids:
        if remaining_traded:
            counterparty = remaining_traded.pop(0)
            records.append(
                ExactSetPinRecord(
                    record_id=record_id,
                    disposition="traded",
                    counterparty_player_id=counterparty,
                )
            )
            continue
        records.append(ExactSetPinRecord(record_id=record_id, disposition="lost"))
    return tuple(records)


def _traded_counterparties(
    ship_class: FleetShipClass,
    pairing: PublicScoreboardPairing,
) -> list[int]:
    counterparties: list[int] = []
    for trade in pairing.trades:
        outgoing_count = column_drop(trade.warship_delta, trade.freighter_delta, ship_class)
        counterparties.extend([trade.counterparty_player_id] * outgoing_count)
    return counterparties
