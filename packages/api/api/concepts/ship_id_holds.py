"""Ship id holds: which ship held a host ship id on which turns.

A new ship takes a ship id that is free when it is built, and ids form one pool
shared by all players. Ids never change, captures and gifts included. So when
turn t's data shows a different ship holding id S, a ship holding S on a later
turn first appeared on turn t+1 or later. Only "held at the end of a host" (what
a turn's data shows) is an exclusion: an id freed during a host can be refilled
by that host's second build phase.

Turn numbers here are first appearance turns, the unit of a ship's built turn
(a ship built in host turn H first appears on turn H+1).

A **ship id census** is one stored turn's compact facts: the hull and shown built
turn of each live sighted ship id, and each owner's scoreboard class counts. A
**ship id hold** is an interval of turns on which a known identity held an id.
``ShipIdHolds`` answers, for a claimed id and identity, the latest earlier turn
on which a different ship held that id.
"""

from __future__ import annotations

from array import array
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from api.concepts.accelerated_scoreboard import (
    accelerated_ensure_floor,
    is_unreliable_accelerated_scoreboard_turn,
)
from api.concepts.hulls import (
    GENERIC_FREIGHTER_SENTINEL_HULL_ID,
    UNKNOWN_MILITARY_SHIP_SENTINEL_HULL_ID,
    hull_is_freighter,
)
from api.concepts.scoreboard_rows import iter_current_turn_scores
from api.concepts.turn_component_catalog import hulls_by_id
from api.exceptions import CoreAPIError
from api.models.components import Hull
from api.models.game import TurnInfo
from api.models.ship import Ship

# Census array value for an id with no live sighting, or a field the turn does not show.
_CENSUS_NOT_SHOWN = 0


class InvalidHoldError(CoreAPIError):
    """A ship id hold starts before turn 1 or ends before it starts."""


def observed_built_turn(ship: Ship) -> int | None:
    """The sighted ship's built turn, or None when the turn file does not show it (0)."""
    return ship.turn if ship.turn > 0 else None


def is_live_sighting(ship: Ship) -> bool:
    """Whether the sighting is a ship that exists at the end of the turn's host (not killed)."""
    return ship.turnkilled == 0


@dataclass(frozen=True, slots=True)
class HolderIdentity:
    """What is known about the ship holding an id: hull, class and built turn.

    ``hull_id`` is a host hull id or None when unknown. ``is_freighter`` is the
    hull class (no weapon slots) or None when unknown. ``built_turn`` is the first
    appearance turn or None when not shown.
    """

    hull_id: int | None
    is_freighter: bool | None
    built_turn: int | None

    @classmethod
    def of(
        cls,
        hull_id: int | None,
        built_turn: int | None,
        hulls_by_id: Mapping[int, Hull],
    ) -> HolderIdentity:
        """The identity of a holder with this fleet hull id, resolved against a hull catalog.

        The fleet sentinels (0 = some freighter, -1 = some military ship) give no
        hull but the class they imply. A host hull id takes its class from the
        catalog, or no class when the catalog lacks it. None is an unknown hull.
        """
        if hull_id is None:
            return cls(hull_id=None, is_freighter=None, built_turn=built_turn)
        if hull_id == GENERIC_FREIGHTER_SENTINEL_HULL_ID:
            return cls(hull_id=None, is_freighter=True, built_turn=built_turn)
        if hull_id == UNKNOWN_MILITARY_SHIP_SENTINEL_HULL_ID:
            return cls(hull_id=None, is_freighter=False, built_turn=built_turn)
        hull = hulls_by_id.get(hull_id)
        return cls(
            hull_id=hull_id,
            is_freighter=hull_is_freighter(hull) if hull is not None else None,
            built_turn=built_turn,
        )


@dataclass(frozen=True, slots=True)
class ShipIdClaim:
    """A claim that the ship with this identity holds ``ship_id``."""

    ship_id: int
    identity: HolderIdentity


def is_different_ship(first: HolderIdentity, second: HolderIdentity) -> bool:
    """Whether two holders of one id are provably different ships.

    They are when both hulls are known and differ, or (when either hull is unknown)
    both classes are known and differ, or both built turns are shown and differ.
    """
    if first.hull_id is not None and second.hull_id is not None:
        if first.hull_id != second.hull_id:
            return True
    elif (
        first.is_freighter is not None
        and second.is_freighter is not None
        and first.is_freighter != second.is_freighter
    ):
        return True
    return (
        first.built_turn is not None
        and second.built_turn is not None
        and first.built_turn != second.built_turn
    )


@dataclass(frozen=True, slots=True)
class Hold:
    """A ship id held by a ship of ``identity`` on every turn ``first_turn..last_turn``."""

    first_turn: int
    last_turn: int
    identity: HolderIdentity

    def __post_init__(self) -> None:
        if self.first_turn < 1 or self.first_turn > self.last_turn:
            raise InvalidHoldError(
                f"Hold turns {self.first_turn}..{self.last_turn} must start at or after "
                "turn 1 and not end before they start"
            )


@dataclass(frozen=True, slots=True)
class ClassCounts:
    """One owner's scoreboard ship totals by class on one turn."""

    freighters: int
    capital_ships: int


@dataclass(frozen=True, slots=True, eq=False)
class ShipIdCensus:
    """One stored turn's ship id facts, stored compactly.

    ``hull_by_id`` and ``built_turn_by_id`` are indexed by ship id, sized to the
    turn's highest live id plus one, with 0 for an id with no live sighting or a
    field the turn does not show. ``class_counts`` holds each owner's totals from
    the scoreboard rows that belong to the turn.
    """

    hull_by_id: array[int]
    built_turn_by_id: array[int]
    class_counts: Mapping[int, ClassCounts]

    @classmethod
    def of(cls, turn: TurnInfo) -> ShipIdCensus:
        """The census of a visible turn: its live sightings and its own scoreboard rows."""
        live_ships = [ship for ship in turn.ships if is_live_sighting(ship)]
        size = max((ship.id for ship in live_ships), default=-1) + 1
        hull_by_id = array("H", bytes(2 * size))
        built_turn_by_id = array("H", bytes(2 * size))
        for ship in live_ships:
            hull_by_id[ship.id] = ship.hullid
            built_turn_by_id[ship.id] = observed_built_turn(ship) or _CENSUS_NOT_SHOWN
        class_counts = {
            score.ownerid: ClassCounts(
                freighters=score.freighters, capital_ships=score.capitalships
            )
            for score in iter_current_turn_scores(turn)
        }
        return cls(
            hull_by_id=hull_by_id,
            built_turn_by_id=built_turn_by_id,
            class_counts=MappingProxyType(class_counts),
        )

    def holder(self, ship_id: int, hulls_by_id: Mapping[int, Hull]) -> HolderIdentity | None:
        """The identity of the live ship holding ``ship_id`` on this turn, or None when none."""
        if not 0 <= ship_id < len(self.hull_by_id):
            return None
        hull_id = self.hull_by_id[ship_id]
        built_turn = self.built_turn_by_id[ship_id]
        if hull_id == _CENSUS_NOT_SHOWN and built_turn == _CENSUS_NOT_SHOWN:
            return None
        return HolderIdentity.of(
            hull_id if hull_id != _CENSUS_NOT_SHOWN else None,
            built_turn if built_turn != _CENSUS_NOT_SHOWN else None,
            hulls_by_id,
        )


ShipIdCensusLookup = Callable[[int], ShipIdCensus | None]
"""The census of a stored turn by turn number, or None when the turn is not visible."""


class ShipIdHolds:
    """Ship id holds on the turns before shell turn T, for one shell-turn materialization.

    Built from shell turn T's ``TurnInfo`` (settings and hull catalog) and a census
    lookup. Holds come from census sightings: a live sighting is a one-turn hold.
    """

    def __init__(self, turn: TurnInfo, ship_id_census: ShipIdCensusLookup) -> None:
        self._settings = turn.settings
        self._hulls_by_id = hulls_by_id(turn)
        self._ship_id_census = ship_id_census

    def other_holder_turn_since(self, claim: ShipIdClaim, since: int) -> int | None:
        """The latest turn in ``since..T-1`` on which a different ship held the claimed id.

        Scans censuses from T-1 down to ``since``, never below the accelerated ensure
        floor, and skips unreliable accelerated turns (micro-host snapshots, whose
        sightings other players' hosts have not caught up with). None when no
        scanned turn shows a different holder.
        """
        hold = self._latest_sighting_hold(claim, since)
        return hold.last_turn if hold is not None else None

    def _latest_sighting_hold(self, claim: ShipIdClaim, since: int) -> Hold | None:
        shell_turn = self._settings.turn
        floor = max(since, accelerated_ensure_floor(self._settings, shell_turn))
        for turn_number in range(shell_turn - 1, floor - 1, -1):
            if is_unreliable_accelerated_scoreboard_turn(turn_number, self._settings):
                continue
            census = self._ship_id_census(turn_number)
            if census is None:
                continue
            holder = census.holder(claim.ship_id, self._hulls_by_id)
            if holder is not None and is_different_ship(holder, claim.identity):
                return Hold(first_turn=turn_number, last_turn=turn_number, identity=holder)
        return None
