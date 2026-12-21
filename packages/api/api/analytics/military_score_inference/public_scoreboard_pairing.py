"""Public scoreboard pairing fingerprints for ship transfer families.

Other players' public ``shipchange`` / ``freighterchange`` / ``militarychange``
are observations on this row's still-per-row solve. Idle-dock PP vs net and
dock-cap ``net > starbases`` supply transfer budgets when mixed build+transfer
cancels in the raw count columns. Not a joint CP-SAT, not RST pairing.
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
from api.models.game import GameSettings

TransferFamily = Literal["gift", "trade", "acquired"]
PairingSource = Literal["raw_drop", "pp_gap"]
PinnedHullClass = Literal["warship", "freighter"]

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
class PairingMatch:
    family: TransferFamily
    counterparty_player_id: int
    warship_delta: int
    freighter_delta: int
    counterparty_military_delta_2x: int
    source: PairingSource = "raw_drop"
    transfer_count: int = 0
    pinned_class: PinnedHullClass | None = None

    def is_unpinned_class_choice(self) -> bool:
        """True when hull class is unknown: one transfer, exclusive class alternatives."""
        return (
            self.family in ("gift", "acquired")
            and self.pinned_class is None
            and self.transfer_count > 0
            and self.warship_delta == 0
            and self.freighter_delta == 0
        )


@dataclass(frozen=True)
class PublicScoreboardPairing:
    matches: tuple[PairingMatch, ...]
    unmatched_warship_drop: int
    unmatched_freighter_drop: int

    @property
    def has_trade(self) -> bool:
        """True when any match is a trade (class-flip or count-flat).

        The raw class columns then hide an arrival, so no drop is unmatched and
        none of the visible drops counts against the idle-dock departure excess.
        """
        return _has_trade(self.matches)


def _has_trade(matches: Iterable[PairingMatch]) -> bool:
    return any(match.family == "trade" for match in matches)


@dataclass(frozen=True)
class TransferBudget:
    """Idle-dock / dock-cap transfer remainder on one public scoreboard row.

    ``excess_out`` is PP-only (dock cap cannot see a departure) and includes any
    departures the row's class columns already show as drops; the departures they
    do not show are ``RowLattice.hidden_departures``. ``excess_in`` always includes the
    dock-cap floor ``max(0, net - starbases)``.
    """

    implied_ships_built: int | None
    net: int
    excess_in: int
    excess_out: int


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
    excess_in = max(0, net - row.starbases)
    excess_out = 0
    if implied_k is not None:
        excess_out = max(0, implied_k - net)
        excess_in = max(excess_in, max(0, net - implied_k))
    return TransferBudget(
        implied_ships_built=implied_k,
        net=net,
        excess_in=excess_in,
        excess_out=excess_out,
    )


def column_drop(
    warship_delta: int,
    freighter_delta: int,
    ship_class: PinnedHullClass,
) -> int:
    """Ships of one class the public count column shows as lost, trade or not."""
    class_delta = warship_delta if ship_class == "warship" else freighter_delta
    return max(0, -class_delta)


def sole_rising_class(warship_delta: int, freighter_delta: int) -> PinnedHullClass | None:
    """The one class whose column rises, or None when both rise or either falls."""
    if warship_delta > 0 and freighter_delta == 0:
        return "warship"
    if freighter_delta > 0 and warship_delta == 0:
        return "freighter"
    return None


@dataclass(frozen=True)
class RowLattice:
    """Minimal-lattice count facts of one public scoreboard row.

    Reads the row's class columns together with its idle-dock / dock-cap budget
    and assumes no departure beyond ``budget.excess_out``.
    """

    warship_delta: int
    freighter_delta: int
    has_trade: bool
    budget: TransferBudget

    def column_drop(self, ship_class: PinnedHullClass) -> int:
        return column_drop(self.warship_delta, self.freighter_delta, ship_class)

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
        visible = self.untraded_departures("warship") + self.untraded_departures("freighter")
        return max(0, self.budget.excess_out - visible)

    def arrival_class(self) -> PinnedHullClass | None:
        """Class of the row's ``excess_in`` arrivals, or None when not known.

        A falling column gives None even when the other column alone rises:
        ``excess_in`` then undercounts the arrivals by the size of the drop.
        """
        return sole_rising_class(self.warship_delta, self.freighter_delta)

    @property
    def has_unknown_class_departure(self) -> bool:
        return self.hidden_departures > 0

    @property
    def has_unknown_class_arrival(self) -> bool:
        """True when the budget needs an arrival and ``arrival_class`` is None.

        Includes rows where both columns rise and every rise is an arrival,
        although both classes are then determined.
        """
        return self.budget.excess_in > 0 and self.arrival_class() is None


def row_lattice(
    row: PublicScoreboardRow,
    budget: TransferBudget,
    *,
    has_trade: bool,
) -> RowLattice:
    return RowLattice(
        warship_delta=row.warship_delta,
        freighter_delta=row.freighter_delta,
        has_trade=has_trade,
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
    """Classify gift / trade / acquired matches and unmatched count drops."""
    this_budget = transfer_budget_for_row(
        this_row,
        settings=settings,
        is_after_ship_limit=is_after_ship_limit,
    )
    matches: list[PairingMatch] = []
    for other in other_rows:
        if other.player_id == this_row.player_id:
            continue
        other_budget = transfer_budget_for_row(
            other,
            settings=settings,
            is_after_ship_limit=is_after_ship_limit,
        )
        trade = _trade_match(this_row, other)
        if trade is not None:
            matches.append(trade)
            continue
        gift = _gift_match(this_row, other)
        if gift is None:
            gift = _pp_gap_family_match("gift", this_row, other, this_budget, other_budget)
        if gift is not None:
            matches.append(gift)
            continue
        acquired = _acquired_match(this_row, other)
        if acquired is None:
            acquired = _pp_gap_family_match("acquired", this_row, other, this_budget, other_budget)
        if acquired is not None:
            matches.append(acquired)

    gifted_warships = sum(
        -match.warship_delta
        for match in matches
        if match.family == "gift" and match.warship_delta < 0
    )
    gifted_freighters = sum(
        -match.freighter_delta
        for match in matches
        if match.family == "gift" and match.freighter_delta < 0
    )
    unmatched_warship_drop = max(0, -this_row.warship_delta - gifted_warships)
    unmatched_freighter_drop = max(0, -this_row.freighter_delta - gifted_freighters)
    if _has_trade(matches):
        unmatched_warship_drop = 0
        unmatched_freighter_drop = 0
    return PublicScoreboardPairing(
        matches=tuple(matches),
        unmatched_warship_drop=unmatched_warship_drop,
        unmatched_freighter_drop=unmatched_freighter_drop,
    )


def _net_ship_delta(row: PublicScoreboardRow) -> int:
    return row.warship_delta + row.freighter_delta


def _trade_match(this_row: PublicScoreboardRow, other: PublicScoreboardRow) -> PairingMatch | None:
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
    return PairingMatch(
        family="trade",
        counterparty_player_id=other.player_id,
        warship_delta=this_row.warship_delta,
        freighter_delta=this_row.freighter_delta,
        counterparty_military_delta_2x=other.military_delta_2x,
    )


def _gift_match(
    this_row: PublicScoreboardRow,
    other: PublicScoreboardRow,
) -> PairingMatch | None:
    """Outgoing count drop with a compatible +count / +military on another row."""
    if _net_ship_delta(this_row) >= 0:
        return None
    warship_out = this_row.warship_delta < 0 and other.warship_delta > 0
    freighter_out = this_row.freighter_delta < 0 and other.freighter_delta > 0
    if not warship_out and not freighter_out:
        return None
    if not _military_compatible_transfer(this_row, other, outgoing=True):
        return None
    return PairingMatch(
        family="gift",
        counterparty_player_id=other.player_id,
        warship_delta=(-min(-this_row.warship_delta, other.warship_delta) if warship_out else 0),
        freighter_delta=(
            -min(-this_row.freighter_delta, other.freighter_delta) if freighter_out else 0
        ),
        counterparty_military_delta_2x=other.military_delta_2x,
    )


def _acquired_match(
    this_row: PublicScoreboardRow,
    other: PublicScoreboardRow,
) -> PairingMatch | None:
    """Incoming count with a compatible drop on another row -- not a ship build combo."""
    if _net_ship_delta(this_row) <= 0:
        return None
    warship_in = this_row.warship_delta > 0 and other.warship_delta < 0
    freighter_in = this_row.freighter_delta > 0 and other.freighter_delta < 0
    if not warship_in and not freighter_in:
        return None
    if not _military_compatible_transfer(this_row, other, outgoing=False):
        return None
    return PairingMatch(
        family="acquired",
        counterparty_player_id=other.player_id,
        warship_delta=(min(this_row.warship_delta, -other.warship_delta) if warship_in else 0),
        freighter_delta=(
            min(this_row.freighter_delta, -other.freighter_delta) if freighter_in else 0
        ),
        counterparty_military_delta_2x=other.military_delta_2x,
    )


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


def _pp_gap_pairing_match(
    *,
    family: Literal["gift", "acquired"],
    this_row: PublicScoreboardRow,
    other: PublicScoreboardRow,
    cap: int,
) -> PairingMatch:
    """One PP-gap transfer: count plus optional pinned class, never two additive columns.

    Pin class from the receiver residual when unique (acquired: this row; gift: the peer).
    Unknown class still pairs; class columns stay 0 and ``transfer_count`` carries the cap.
    """
    receiver, sign = (this_row, 1) if family == "acquired" else (other, -1)
    pinned = sole_rising_class(receiver.warship_delta, receiver.freighter_delta)
    if pinned == "warship":
        warship_delta, freighter_delta = sign * cap, 0
    elif pinned == "freighter":
        warship_delta, freighter_delta = 0, sign * cap
    else:
        warship_delta, freighter_delta = 0, 0
    return PairingMatch(
        family=family,
        counterparty_player_id=other.player_id,
        warship_delta=warship_delta,
        freighter_delta=freighter_delta,
        counterparty_military_delta_2x=other.military_delta_2x,
        source="pp_gap",
        transfer_count=cap,
        pinned_class=pinned,
    )


def _pp_gap_family_match(
    family: Literal["gift", "acquired"],
    this_row: PublicScoreboardRow,
    other: PublicScoreboardRow,
    this_budget: TransferBudget,
    other_budget: TransferBudget,
) -> PairingMatch | None:
    """PP-gap / dock-cap budget pair: one transfer, gift or acquired."""
    if family == "gift":
        this_excess, peer_excess = this_budget.excess_out, other_budget.excess_in
    else:
        this_excess, peer_excess = this_budget.excess_in, other_budget.excess_out
    if this_excess <= 0 or peer_excess <= 0:
        return None
    return _pp_gap_pairing_match(
        family=family,
        this_row=this_row,
        other=other,
        cap=min(this_excess, peer_excess),
    )
