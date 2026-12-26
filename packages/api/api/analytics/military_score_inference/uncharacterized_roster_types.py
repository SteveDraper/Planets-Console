"""Domain types a row reports beside or instead of its solutions.

Leftover, departures and receivers, donor ledgers, lattice signatures and exact-set pins.

Codecs live in ``api.serialization.uncharacterized_roster``. This module must
not import serialization, case-2 emit, or pin persist conversion.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from api.analytics.fleet.types import FleetShipClass

DeparturePinDisposition = Literal["lost", "traded"]


@dataclass(frozen=True)
class PointLeftover:
    """Today's point leftover (not the refused-SAT warship path)."""

    unexplained_military_delta_2x: int
    kind: Literal["point"] = "point"


@dataclass(frozen=True)
class UnknownLossBoundLeftover:
    """Lower bound on unexplained military when lost construction is unknown."""

    lower_bound_2x: int
    kind: Literal["unknown_loss_bound"] = "unknown_loss_bound"


UnknownLossLeftover = PointLeftover | UnknownLossBoundLeftover


@dataclass(frozen=True)
class PlaceholderDeparture:
    """Class-tagged unexplained departure. Sign lives in the type, not hull -1."""

    ship_class: FleetShipClass
    count: int


@dataclass(frozen=True)
class PlaceholderBuild:
    """Unknown-military or generic-freighter build on a lattice signature."""

    id: str
    hull_id: int
    count: int
    build_slot_usage: int
    military_score_delta_2x_min: int | None = None
    military_score_delta_2x_max: int | None = None


@dataclass(frozen=True)
class LatticeSignature:
    """One idle-dock class alternative: hidden build plus placeholder departure."""

    ship_class: FleetShipClass
    build: PlaceholderBuild
    departure: PlaceholderDeparture


@dataclass(frozen=True)
class DepartureReceiver:
    """A player that may have received some of a row's departures of one class.

    Being lost is always the other explanation. ``max_count`` limits this class.
    ``shared_total`` is set when the player's classes compete for fewer arrivals
    than their ``max_count`` values add up to, and limits them together.
    """

    ship_class: FleetShipClass
    player_id: int
    max_count: int
    shared_total: int | None


DonorLedgerStatus = Literal[
    "recorded", "partial", "unpriced", "no_warships", "missing", "not_final"
]


@dataclass(frozen=True, slots=True)
class DonorLedgerCoverage:
    """How much of one donor's prior-turn ledger could be priced for an arrival.

    ``missing`` and ``not_final`` describe a ledger that was not used; a row that has no
    way to read ledgers is ``missing`` too. A usable ledger is ``recorded`` when every
    candidate ship has a price, ``partial`` when some have one, ``unpriced`` when none
    does and ``no_warships`` when it leaves no candidate. The status does not say
    whether the row offers the donor's recorded values: a row that cannot afford them, or
    takes too many warships, offers none.

    ``unpriced_warships`` counts candidate warships without a price and candidate ships
    of unknown class. ``inferred_warships`` counts ships priced from inferred option
    sets, which can lack the true build.
    """

    player_id: int
    status: DonorLedgerStatus
    unpriced_warships: int
    inferred_warships: int


@dataclass(frozen=True)
class ExactSetPinRecord:
    """One named exact-set retirement for fleet@T."""

    record_id: str
    disposition: DeparturePinDisposition
    counterparty_player_id: int | None = None


@dataclass(frozen=True)
class ExactSetDeparturePin:
    """Exact-set persist pin: named record ids plus lost vs traded."""

    ship_class: FleetShipClass
    records: tuple[ExactSetPinRecord, ...]
    kind: Literal["exact_set"] = "exact_set"
