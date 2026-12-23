"""Public scoreboard pairing fingerprints for ship transfer families.

Other players' public ``shipchange`` / ``freighterchange`` / ``militarychange``
are observations on this row's still-per-row solve. Idle-dock PP and the dock cap
(one build per starbase) supply the build count, which shows a transfer that mixed
build+transfer cancels in the raw count columns. Not a joint CP-SAT, not RST
pairing.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from api.analytics.military_score_inference.accelerated_start import (
    SCOREBOARD_MILITARY_PARTITION_SLACK_2X,
)
from api.analytics.military_score_inference.idle_dock_pp import (
    idle_dock_implied_ships_built,
    should_enforce_idle_dock_pp,
)
from api.analytics.military_score_inference.models import InferenceObservation
from api.analytics.military_score_inference.uncharacterized_roster_types import DepartureReceiver
from api.models.game import GameSettings

TransferFamily = Literal["gift", "acquired"]
PairingSource = Literal["raw_drop", "pp_gap"]
PinnedHullClass = Literal["warship", "freighter"]
HULL_CLASSES: tuple[PinnedHullClass, ...] = ("warship", "freighter")

# Each row's public military score is floored independently, so a single row's
# ``militarychange`` can be off by one 2x unit; a two-row comparison accumulates
# the fuzz from both rows.
_PER_ROW_MILITARY_SLACK_2X = SCOREBOARD_MILITARY_PARTITION_SLACK_2X
_TWO_ROW_MILITARY_SLACK_2X = 2 * SCOREBOARD_MILITARY_PARTITION_SLACK_2X


@dataclass(frozen=True)
class PublicScoreboardRow:
    player_id: int
    warship_delta: int
    freighter_delta: int
    military_delta_2x: int
    starbases: int = 0
    priority_point_delta: int = 0
    planet_delta: int = 0
    starbase_delta: int = 0

    @property
    def starbases_owned(self) -> int:
        """Same count as ``InferenceObservation.starbases_owned`` for idle-dock PP."""
        return self.starbases


@dataclass(frozen=True)
class TradeMatch:
    """Count-flat swap with a counterparty, as this row's signed column changes."""

    counterparty_player_id: int
    warship_delta: int
    freighter_delta: int

    @property
    def is_same_class_swap(self) -> bool:
        """True when one warship left for another, so neither class column moved."""
        return self.warship_delta == 0 and self.freighter_delta == 0


@dataclass(frozen=True)
class TransferLimits:
    """At most this many ships of each class, and at most ``total`` together."""

    warship_max: int
    freighter_max: int
    total: int

    def max_transfer(self, ship_class: PinnedHullClass) -> int:
        return self.warship_max if ship_class == "warship" else self.freighter_max

    def min_transfer(self, ship_class: PinnedHullClass) -> int:
        """Ships of one class there must be when ``total`` move: those the other cannot be."""
        other_max = self.freighter_max if ship_class == "warship" else self.warship_max
        return max(0, self.total - other_max)

    @property
    def is_total_shared(self) -> bool:
        """True when the classes compete for ``total``, so the class split is not known."""
        return self.total < self.warship_max + self.freighter_max


_NO_TRANSFER = TransferLimits(warship_max=0, freighter_max=0, total=0)


@dataclass(frozen=True)
class TransferMatch:
    """One-way ownership change: ``gift`` leaves this row, ``acquired`` joins it."""

    family: TransferFamily
    source: PairingSource
    counterparty_player_id: int
    counterparty_military_delta_2x: int
    limits: TransferLimits


PairingMatch = TradeMatch | TransferMatch


@dataclass(frozen=True)
class PublicScoreboardPairing:
    matches: tuple[PairingMatch, ...]

    @property
    def trades(self) -> tuple[TradeMatch, ...]:
        return tuple(match for match in self.matches if isinstance(match, TradeMatch))

    def transfers(self, family: TransferFamily) -> tuple[TransferMatch, ...]:
        return tuple(
            match
            for match in self.matches
            if isinstance(match, TransferMatch) and match.family == family
        )


@dataclass(frozen=True)
class TransferBudget:
    """Idle-dock / dock-cap transfer remainder on one public scoreboard row.

    ``excess_out`` is PP-only (dock cap cannot see a departure) and includes any
    departures the row's class columns already show as drops; the departures they
    do not show are ``RowLattice.hidden_departures``. Arrivals need the class columns
    as well as the build count, so they are ``RowLattice`` facts.
    """

    implied_ships_built: int | None
    starbases: int
    net: int
    excess_out: int

    @property
    def min_ships_built(self) -> int:
        """Fewest ships the row can have built: none when the build count is unknown."""
        return self.implied_ships_built or 0

    @property
    def max_ships_built(self) -> int:
        """Most ships the row can have built: one per starbase when the count is unknown."""
        return self.starbases if self.implied_ships_built is None else self.implied_ships_built


def transfer_budget_for_row(
    row: PublicScoreboardRow,
    *,
    settings: GameSettings | None,
    is_after_ship_limit: bool,
) -> TransferBudget:
    """Compute transfer budgets from public scores + settings only."""
    net = row.warship_delta + row.freighter_delta
    implied_k: int | None = None
    if settings is not None and should_enforce_idle_dock_pp(
        row,
        settings,
        is_after_ship_limit=is_after_ship_limit,
    ):
        implied_k = idle_dock_implied_ships_built(row)
    return TransferBudget(
        implied_ships_built=implied_k,
        starbases=row.starbases,
        net=net,
        excess_out=0 if implied_k is None else max(0, implied_k - net),
    )


def column_drop(
    warship_delta: int,
    freighter_delta: int,
    ship_class: PinnedHullClass,
) -> int:
    """Ships of one class the public count column shows as lost, trade or not."""
    class_delta = warship_delta if ship_class == "warship" else freighter_delta
    return max(0, -class_delta)


@dataclass(frozen=True)
class RowLattice:
    """Minimal-lattice count facts of one public scoreboard row.

    Reads the row's class columns together with its trades and its idle-dock /
    dock-cap budget, and assumes no departure beyond the trade and
    ``budget.excess_out``.

    Arrivals have two counts. *Forced* arrivals are the ships that must have
    arrived, because even the most builds leave them unexplained: they set the
    build reserve, the solver caps and the SAT refusal. *Possible* arrivals are
    the ships that can have arrived beside the fewest builds: they limit which
    donors pairing names. The two are equal when the build count is known.
    """

    warship_delta: int
    freighter_delta: int
    trades: tuple[TradeMatch, ...]
    budget: TransferBudget

    @property
    def has_trade(self) -> bool:
        """True when the row traded (class-flip or count-flat).

        The raw class columns then hide an arrival, so none of the visible drops
        counts against the idle-dock departure excess.
        """
        return bool(self.trades)

    def _class_delta(self, ship_class: PinnedHullClass) -> int:
        return self.warship_delta if ship_class == "warship" else self.freighter_delta

    def column_drop(self, ship_class: PinnedHullClass) -> int:
        return column_drop(self.warship_delta, self.freighter_delta, ship_class)

    def required_departures(self, ship_class: PinnedHullClass) -> int:
        """Ships of one class that must have left.

        The column drop, or the one warship of a same-class swap, which no column
        shows. Hidden departures are not included, because their class is not known.
        """
        if ship_class == "warship" and any(trade.is_same_class_swap for trade in self.trades):
            return 1
        return self.column_drop(ship_class)

    def can_depart(self, ship_class: PinnedHullClass) -> bool:
        """True when a departure of this class can be priced beside the row's builds.

        A flat or falling column qualifies, because a build can replace a departed
        ship. A trade row departs ships only through its trade action.
        """
        return self._class_delta(ship_class) <= 0 and not self.has_trade

    def untraded_departures(self, ship_class: PinnedHullClass) -> int:
        """Departures the class column shows. A trade hides an arrival in the raw
        columns, so under a trade no drop counts as visible."""
        return 0 if self.has_trade else self.column_drop(ship_class)

    @property
    def hidden_departures(self) -> int:
        """Idle-dock departures the class columns do not show as a drop.

        Their class is never known: the builds can split between the classes in
        more than one way, and each split hides a different mix of departures.
        """
        return max(0, self.budget.excess_out - self._visible_departures)

    @property
    def _visible_departures(self) -> int:
        return sum(self.untraded_departures(ship_class) for ship_class in HULL_CLASSES)

    @property
    def total_departures(self) -> int:
        return self._visible_departures + self.hidden_departures

    def max_departures(self, ship_class: PinnedHullClass) -> int:
        """Most ships of one class that can have left: each hidden one can be either class."""
        return self.untraded_departures(ship_class) + self.hidden_departures

    @property
    def possible_arrivals(self) -> TransferLimits:
        """Most ships that can have arrived, also beside a falling column."""
        return self._arrivals_beside(self.budget.min_ships_built)

    @property
    def forced_arrivals(self) -> TransferLimits:
        """Ships that must have arrived: ``total`` of them, at most each class maximum."""
        return self._arrivals_beside(self.budget.max_ships_built)

    def _arrivals_beside(self, ships_built: int) -> TransferLimits:
        """Ships of the rising columns that ``ships_built`` builds do not explain.

        None under a trade, whose rise is the traded ship.
        """
        if self.has_trade:
            return _NO_TRANSFER
        warship_rise = max(0, self.warship_delta)
        freighter_rise = max(0, self.freighter_delta)
        total = max(0, warship_rise + freighter_rise - ships_built)
        return TransferLimits(
            warship_max=min(warship_rise, total),
            freighter_max=min(freighter_rise, total),
            total=total,
        )

    @property
    def has_unknown_class_departure(self) -> bool:
        return self.hidden_departures > 0

    @property
    def has_unknown_class_arrival(self) -> bool:
        """True when the forced arrivals can split between the classes in more than one way.

        Known when one column rises, or when both do and every rise is an arrival.
        """
        return self.forced_arrivals.is_total_shared


def row_lattice(
    row: PublicScoreboardRow,
    budget: TransferBudget,
    *,
    trades: tuple[TradeMatch, ...],
) -> RowLattice:
    return RowLattice(
        warship_delta=row.warship_delta,
        freighter_delta=row.freighter_delta,
        trades=trades,
        budget=budget,
    )


def public_scoreboard_row_from_observation(
    observation: InferenceObservation,
) -> PublicScoreboardRow:
    return PublicScoreboardRow(
        player_id=observation.player_id,
        warship_delta=observation.warship_delta,
        freighter_delta=observation.freighter_delta,
        military_delta_2x=observation.military_delta_2x,
        starbases=observation.starbases_owned,
        priority_point_delta=observation.priority_point_delta,
        planet_delta=observation.planet_delta,
        starbase_delta=observation.starbase_delta,
    )


def classify_public_scoreboard_pairing(
    this_row: PublicScoreboardRow,
    other_rows: tuple[PublicScoreboardRow, ...],
    *,
    settings: GameSettings | None = None,
    is_after_ship_limit: bool = False,
) -> PublicScoreboardPairing:
    """Classify gift / trade / acquired matches, at most one per peer.

    Trades are matched first on every row, because a row's lattice depends on
    whether it traded, and a transfer is limited by both rows' lattices.
    """
    rows = (this_row, *(row for row in other_rows if row.player_id != this_row.player_id))
    lattices = {
        row.player_id: row_lattice(
            row,
            transfer_budget_for_row(
                row, settings=settings, is_after_ship_limit=is_after_ship_limit
            ),
            trades=row_trade_matches(row, rows),
        )
        for row in rows
    }
    this_lattice = lattices[this_row.player_id]
    trades = {trade.counterparty_player_id: trade for trade in row_trade_matches(this_row, rows)}
    matches: list[PairingMatch] = []
    for other in rows[1:]:
        match = trades.get(other.player_id) or _peer_transfer_match(
            this_row, other, this_lattice, lattices[other.player_id]
        )
        if match is not None:
            matches.append(match)
    return PublicScoreboardPairing(matches=tuple(matches))


def departure_receivers(pairing: PublicScoreboardPairing) -> tuple[DepartureReceiver, ...]:
    """Players that may have received this row's departures, per class, in match order."""
    return tuple(
        DepartureReceiver(
            ship_class=ship_class,
            player_id=gift.counterparty_player_id,
            max_count=gift.limits.max_transfer(ship_class),
            shared_total=gift.limits.total if gift.limits.is_total_shared else None,
        )
        for gift in pairing.transfers("gift")
        for ship_class in HULL_CLASSES
        if gift.limits.max_transfer(ship_class) > 0
    )


def row_trade_matches(
    row: PublicScoreboardRow,
    rows: Iterable[PublicScoreboardRow],
) -> tuple[TradeMatch, ...]:
    """``row``'s trades with every other row in ``rows``, in their order."""
    trades = (_trade_match(row, other) for other in rows if other.player_id != row.player_id)
    return tuple(trade for trade in trades if trade is not None)


def _peer_transfer_match(
    this_row: PublicScoreboardRow,
    other: PublicScoreboardRow,
    this_lattice: RowLattice,
    other_lattice: RowLattice,
) -> TransferMatch | None:
    """First proposal both rows' classes allow: gift before acquired, raw before PP-gap."""
    proposals: tuple[tuple[TransferFamily, PairingSource, TransferLimits], ...] = (
        ("gift", "raw_drop", _raw_gift_limits(this_row, other)),
        ("gift", "pp_gap", _pp_gap_limits(donor=this_lattice, receiver=other_lattice)),
        ("acquired", "raw_drop", _raw_acquired_limits(this_row, other)),
        ("acquired", "pp_gap", _pp_gap_limits(donor=other_lattice, receiver=this_lattice)),
    )
    for family, source, proposed in proposals:
        donor, receiver = (
            (this_lattice, other_lattice) if family == "gift" else (other_lattice, this_lattice)
        )
        limits = _transfer_class_limits(proposed, donor=donor, receiver=receiver)
        if limits.total > 0:
            return TransferMatch(
                family=family,
                source=source,
                counterparty_player_id=other.player_id,
                counterparty_military_delta_2x=other.military_delta_2x,
                limits=limits,
            )
    return None


def _transfer_class_limits(
    proposed: TransferLimits,
    *,
    donor: RowLattice,
    receiver: RowLattice,
) -> TransferLimits:
    """Proposed limits narrowed to classes that can leave the donor and join the receiver.

    A transfer keeps its class, so a pair with no such class has a zero total.
    """
    class_max = {
        ship_class: min(
            proposed.max_transfer(ship_class),
            donor.max_departures(ship_class),
            receiver.possible_arrivals.max_transfer(ship_class),
        )
        for ship_class in HULL_CLASSES
    }
    return TransferLimits(
        warship_max=class_max["warship"],
        freighter_max=class_max["freighter"],
        total=min(
            proposed.total,
            sum(class_max.values()),
            donor.total_departures,
            receiver.possible_arrivals.total,
        ),
    )


def _net_ship_delta(row: PublicScoreboardRow) -> int:
    return row.warship_delta + row.freighter_delta


def _trade_match(this_row: PublicScoreboardRow, other: PublicScoreboardRow) -> TradeMatch | None:
    """Count-flat swap: military swap and/or warship↔freighter column flip."""
    this_net = _net_ship_delta(this_row)
    other_net = _net_ship_delta(other)
    if this_net != 0 or other_net != 0:
        return None
    class_flip = (
        this_row.warship_delta != 0
        and this_row.freighter_delta == -this_row.warship_delta
        and other.warship_delta == -this_row.warship_delta
        and other.freighter_delta == -this_row.freighter_delta
    )
    # Requiring movement beyond the two-row slack keeps zero-noise rows (both
    # within rounding fuzz of 0) from spuriously matching each other as trades.
    military_swap = (
        this_row.warship_delta == 0
        and this_row.freighter_delta == 0
        and abs(this_row.military_delta_2x) > _TWO_ROW_MILITARY_SLACK_2X
        and abs(this_row.military_delta_2x + other.military_delta_2x) <= _TWO_ROW_MILITARY_SLACK_2X
        and other.warship_delta == 0
        and other.freighter_delta == 0
    )
    if not class_flip and not military_swap:
        return None
    return TradeMatch(
        counterparty_player_id=other.player_id,
        warship_delta=this_row.warship_delta,
        freighter_delta=this_row.freighter_delta,
    )


def _raw_gift_limits(
    this_row: PublicScoreboardRow,
    other: PublicScoreboardRow,
) -> TransferLimits:
    """Outgoing count drop with a compatible +count / +military on another row."""
    if _net_ship_delta(this_row) >= 0 or not _military_compatible_transfer(
        this_row, other, outgoing=True
    ):
        return _NO_TRANSFER
    return _complementary_drop_limits(donor=this_row, receiver=other)


def _raw_acquired_limits(
    this_row: PublicScoreboardRow,
    other: PublicScoreboardRow,
) -> TransferLimits:
    """Incoming count with a compatible drop on another row -- not a ship build combo."""
    if _net_ship_delta(this_row) <= 0 or not _military_compatible_transfer(
        this_row, other, outgoing=False
    ):
        return _NO_TRANSFER
    return _complementary_drop_limits(donor=other, receiver=this_row)


def _complementary_drop_limits(
    *,
    donor: PublicScoreboardRow,
    receiver: PublicScoreboardRow,
) -> TransferLimits:
    """Ships of each class that fall on the donor and rise on the receiver."""
    warships = max(0, min(-donor.warship_delta, receiver.warship_delta))
    freighters = max(0, min(-donor.freighter_delta, receiver.freighter_delta))
    return TransferLimits(
        warship_max=warships, freighter_max=freighters, total=warships + freighters
    )


def _pp_gap_limits(*, donor: RowLattice, receiver: RowLattice) -> TransferLimits:
    """Ships the donor's PP gap and the receiver's forced arrivals share, of either class."""
    count = min(donor.budget.excess_out, receiver.forced_arrivals.total)
    return TransferLimits(warship_max=count, freighter_max=count, total=count)


def _military_compatible_transfer(
    this_row: PublicScoreboardRow,
    other: PublicScoreboardRow,
    *,
    outgoing: bool,
) -> bool:
    """Public militarychange signs match an ownership transfer, not two independent builds.

    Sign tests tolerate per-row floor rounding: a row within the per-row slack of 0
    counts as flat. Freighter-only transfers may be flat on both rows. Warship
    transfers require opposite-sign military beyond the slack (or a flat counterparty
    only when this row is also flat, e.g. the freighter side of a mixed drop).
    """
    this_m = this_row.military_delta_2x
    other_m = other.military_delta_2x
    slack = _PER_ROW_MILITARY_SLACK_2X
    if outgoing:
        return (
            this_m <= slack
            and other_m >= -slack
            and not (this_m < -slack and abs(other_m) <= slack)
        )
    return this_m >= -slack and other_m <= slack and not (this_m > slack and abs(other_m) <= slack)
