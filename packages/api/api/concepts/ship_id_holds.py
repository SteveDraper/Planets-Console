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

Holds come from sightings and from starting ships. Starting ships appear to take
the low ids when the game is created: every stored game with homeworlds puts one
starting freighter on each of ids 1..K, and the stored accelerated-start games
with fixed team positions put each on its slot id. Slots joined later appear to
inherit their creation starters. So starting-ship holds come in two levels, each
behind a gate that only admits games shaped like that evidence:

- **order-free:** ids 1..K_min are starting freighters, owners unknown, held from
  turn 1 until any roster slot's freighter count first falls;
- **owner-known:** id p is slot p's starting freighter, held until slot p's own
  freighter count falls.

Both read only net board counts, so a host in which an owner loses its starter
and gains another freighter keeps the hold open.
"""

from __future__ import annotations

from array import array
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from api.concepts.accelerated_scoreboard import (
    HOMEBASE_STARTING_FREIGHTER_HULL_ID,
    accelerated_ensure_floor,
    board_totals_readable_for_starting_holds,
    first_reliable_accelerated_scoreboard_turn,
    homeworld_starting_inventory_counts,
    is_unreliable_accelerated_scoreboard_turn,
)
from api.concepts.hulls import (
    GENERIC_FREIGHTER_SENTINEL_HULL_ID,
    UNKNOWN_MILITARY_SHIP_SENTINEL_HULL_ID,
    hull_is_freighter,
)
from api.concepts.races import is_horwasp, receives_creation_starting_ship
from api.concepts.scoreboard_rows import iter_current_turn_scores
from api.concepts.turn_component_catalog import hulls_by_id
from api.exceptions import CoreAPIError
from api.models.components import Hull
from api.models.game import GameSettings, TurnInfo
from api.models.player import Player
from api.models.ship import Ship

# Census array value for an id with no live sighting, or a field the turn does not show.
_CENSUS_NOT_SHOWN = 0
# Roster race id of a slot whose race the turn does not show.
_HIDDEN_RACE_ID = 0
# The first turn of every game; its document shows each player's starting ships.
OPENING_TURN = 1
# A starting ship first appears on the opening turn.
STARTING_SHIP_BUILT_TURN = OPENING_TURN


class InvalidHoldError(CoreAPIError):
    """A ship id hold starts before turn 1 or ends before it starts."""


class NotOpeningTurnError(CoreAPIError):
    """Opening starter evidence was asked of a turn other than turn 1."""


def observed_built_turn(ship: Ship) -> int | None:
    """The sighted ship's built turn, or None when the turn file does not show it (0)."""
    return ship.turn if ship.turn > 0 else None


def is_live_sighting(ship: Ship) -> bool:
    """Whether the sighting is a ship that exists at the end of the turn's host (not killed)."""
    return ship.turnkilled == 0


def live_sightings_by_id(turn: TurnInfo) -> Mapping[int, Ship]:
    """The turn's live sightings by ship id."""
    return MappingProxyType({ship.id: ship for ship in turn.ships if is_live_sighting(ship)})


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


# The starting freighter of a slot whose starting ids are known only as a range.
ORDER_FREE_STARTER_IDENTITY = HolderIdentity(
    hull_id=None, is_freighter=True, built_turn=STARTING_SHIP_BUILT_TURN
)
# The starting freighter of a slot whose starter id is its slot id; the data gate
# confirms the hull.
SLOT_STARTER_IDENTITY = HolderIdentity(
    hull_id=HOMEBASE_STARTING_FREIGHTER_HULL_ID,
    is_freighter=True,
    built_turn=STARTING_SHIP_BUILT_TURN,
)


@dataclass(frozen=True, slots=True)
class OpeningStarterEvidence:
    """The viewpoint's own live ships on turn 1: the data half of the slot starter id gate."""

    viewpoint: int
    viewpoint_turn_1_ships: tuple[Ship, ...]

    @classmethod
    def of(cls, turn: TurnInfo) -> OpeningStarterEvidence:
        """The evidence a stored turn 1 gives: its viewpoint and that player's live ships."""
        if turn.settings.turn != OPENING_TURN:
            raise NotOpeningTurnError(
                f"Opening starter evidence needs turn 1, not turn {turn.settings.turn}"
            )
        viewpoint = turn.player.id
        return cls(
            viewpoint=viewpoint,
            viewpoint_turn_1_ships=tuple(
                ship for ship in turn.ships if ship.ownerid == viewpoint and is_live_sighting(ship)
            ),
        )

    @property
    def shows_starter_on_slot_id(self) -> bool:
        """Whether the viewpoint's only turn-1 ship is the standard starter on its slot id."""
        match self.viewpoint_turn_1_ships:
            case (ship,):
                return (
                    ship.id == self.viewpoint
                    and ship.hullid == HOMEBASE_STARTING_FREIGHTER_HULL_ID
                    and observed_built_turn(ship) == STARTING_SHIP_BUILT_TURN
                )
            case _:
                return False


OpeningStarterEvidenceLookup = Callable[[], OpeningStarterEvidence | None]
"""The game's opening starter evidence for one perspective, or None when turn 1 is not stored."""


def ship_id_census_lookup(load_turn: Callable[[int], TurnInfo | None]) -> ShipIdCensusLookup:
    """A census lookup over a loader of visible turns; every call derives from a load.

    Uncached: the stored-turn reader caches what this derives from stored turns.
    """

    def census(turn_number: int) -> ShipIdCensus | None:
        turn = load_turn(turn_number)
        return None if turn is None else ShipIdCensus.of(turn)

    return census


def opening_starter_evidence_lookup(
    load_turn: Callable[[int], TurnInfo | None],
) -> OpeningStarterEvidenceLookup:
    """An opening starter evidence lookup over a loader of visible turns, like the census one."""

    def evidence() -> OpeningStarterEvidence | None:
        turn = load_turn(OPENING_TURN)
        return None if turn is None else OpeningStarterEvidence.of(turn)

    return evidence


@dataclass(frozen=True, slots=True)
class StarterGateFacts:
    """The slot starter id gate's inputs: shell turn T's settings and roster, turn 1's evidence."""

    settings: GameSettings
    roster: tuple[Player, ...]
    evidence: OpeningStarterEvidence | None


def starting_id_range_gate(settings: GameSettings) -> bool:
    """Whether the game's starting ships are one freighter per receiving slot on the lowest ids.

    Homeworlds are present with a starbase, each receiving slot gets exactly one
    starting freighter and no warship, and no extra starting ships are handed out.
    The ``pls*`` settings are ship-limit settings and do not change starting ships.
    """
    return (
        not settings.nohomeworld
        and homeworld_starting_inventory_counts(settings) == (1, 0)
        and settings.extraships == 0
        and settings.centerextraships == 0
    )


def _is_known_race(player: Player) -> bool:
    return player.raceid != _HIDDEN_RACE_ID


def starting_id_range(settings: GameSettings, roster: tuple[Player, ...]) -> range:
    """Ids certainly held by starting freighters on turn 1: 1..K_min, or none when the gate fails.

    K_min counts the roster slots whose race is known and receives a creation
    starting ship. A hidden race may be a Horwasp, and starting ids are a
    contiguous prefix, so 1..K_min stays within the starting ids.
    """
    if not starting_id_range_gate(settings):
        return range(0)
    k_min = sum(
        1
        for player in roster
        if _is_known_race(player) and receives_creation_starting_ship(player.raceid)
    )
    return range(1, k_min + 1)


def _settings_admit_slot_starter_ids(settings: GameSettings) -> bool:
    """The game-wide terms of the slot starter id gate."""
    return (
        first_reliable_accelerated_scoreboard_turn(settings) is not None
        and not settings.shuffleteampositions
        and settings.plsextraships == 0
        and starting_id_range_gate(settings)
    )


def starter_ship_id(slot_id: int, facts: StarterGateFacts) -> int | None:
    """The id of slot ``slot_id``'s starting freighter when the slot id gate passes, else None.

    The gate admits only games shaped like the stored games whose starters sit on
    their slot ids: an accelerated start, fixed team positions, no extra ships of
    any kind, homeworlds with one starting freighter each, every slot at or below
    this one on the roster with a known race that is not Horwasp (ids shift after
    a slot with no starter), and turn 1 showing the viewpoint's starter on its
    own slot id.
    """
    if not _settings_admit_slot_starter_ids(facts.settings):
        return None
    races_by_slot = {player.id: player.raceid for player in facts.roster}
    for lower_slot in range(1, slot_id + 1):
        race_id = races_by_slot.get(lower_slot, _HIDDEN_RACE_ID)
        if race_id == _HIDDEN_RACE_ID or is_horwasp(race_id):
            return None
    if facts.evidence is None or not facts.evidence.shows_starter_on_slot_id:
        return None
    return slot_id


@dataclass(frozen=True, slots=True)
class ReadableBoard:
    """One stored turn's board totals that starting-ship holds may read."""

    turn: int
    class_counts: Mapping[int, ClassCounts]


def readable_boards(
    settings: GameSettings, shell_turn: int, ship_id_census: ShipIdCensusLookup
) -> tuple[ReadableBoard, ...]:
    """The readable stored boards before ``shell_turn``, oldest first."""
    boards = []
    for turn_number in range(1, shell_turn):
        if not board_totals_readable_for_starting_holds(settings, turn_number):
            continue
        census = ship_id_census(turn_number)
        if census is not None:
            boards.append(ReadableBoard(turn=turn_number, class_counts=census.class_counts))
    return tuple(boards)


@dataclass(frozen=True, slots=True)
class StartingShipHold:
    """What one slot's readable board rows show of its starting freighter.

    ``close_turn`` is the slot's Close: the last turn its rows let a starter still
    be held. ``owned_from_turn`` is where the slot's own starter hold starts
    (turn 1, or a joiner's first row), or None when a joiner's first row already
    shows fewer freighters than it started with.
    """

    close_turn: int
    owned_from_turn: int | None


def creation_starting_freighters(player: Player, settings: GameSettings) -> int:
    """Freighters slot ``player`` starts with: none for a known race that receives no starter."""
    if _is_known_race(player) and not receives_creation_starting_ship(player.raceid):
        return 0
    freighters, _ = homeworld_starting_inventory_counts(settings)
    return freighters


def starting_ship_hold(
    owner_id: int, starting_freighters: int, boards: tuple[ReadableBoard, ...]
) -> StartingShipHold:
    """Follow one slot's freighter count across readable boards to its starter hold's Close.

    The slot is a joiner when its first row comes after a board with other owners'
    rows; its hold starts there, and that row is compared with the starting count.
    Each row is compared with the slot's previous row, across any gap. The Close
    is the last turn before the first fall (turn 1 when the first row already
    falls), or the last row when rows stop, or turn 1 when the slot has no row.
    """
    last_turn = STARTING_SHIP_BUILT_TURN
    previous_count = starting_freighters
    owned_from_turn: int | None = None
    last_board_without_row: int | None = None
    for board in boards:
        counts = board.class_counts.get(owner_id)
        if counts is None:
            if board.class_counts and owned_from_turn is None:
                last_board_without_row = board.turn
            continue
        is_first_row = owned_from_turn is None
        if is_first_row:
            owned_from_turn = (
                board.turn if last_board_without_row is not None else STARTING_SHIP_BUILT_TURN
            )
        if counts.freighters < previous_count:
            if is_first_row and last_board_without_row is not None:
                return StartingShipHold(close_turn=last_board_without_row, owned_from_turn=None)
            break
        previous_count = counts.freighters
        last_turn = board.turn
    return StartingShipHold(
        close_turn=last_turn, owned_from_turn=owned_from_turn or STARTING_SHIP_BUILT_TURN
    )


@dataclass(slots=True)
class _SightingScan:
    """How far one claim's sightings have been scanned, and the latest different holder found.

    ``scanned_down_to`` is the lowest turn scanned (the shell turn before any scan).
    Once ``hold`` is found, lower turns cannot change the latest one.
    """

    scanned_down_to: int
    hold: Hold | None = None


class ShipIdHolds:
    """Ship id holds on the turns before shell turn T, for one shell-turn materialization.

    Built from shell turn T's ``TurnInfo`` (settings, roster and hull catalog), a
    census lookup and an opening starter evidence lookup. The holds on an id are
    the union of its sightings (each a one-turn hold) and both starting-ship
    levels. Starting-ship holds are computed once per instance, on first need, and
    each claim's sightings are scanned at most once per turn. An instance is used
    on one thread.
    """

    def __init__(
        self,
        turn: TurnInfo,
        ship_id_census: ShipIdCensusLookup,
        opening_starter_evidence: OpeningStarterEvidenceLookup,
    ) -> None:
        self._settings = turn.settings
        self._roster = tuple(turn.players)
        self._hulls_by_id = hulls_by_id(turn)
        self._ship_id_census = ship_id_census
        self._opening_starter_evidence = opening_starter_evidence
        self._starting_id_range = starting_id_range(self._settings, self._roster)
        self._starting_holds: Mapping[int, tuple[Hold, ...]] | None = None
        self._sighting_scans: dict[ShipIdClaim, _SightingScan] = {}

    @property
    def first_reliable_accelerated_turn(self) -> int | None:
        """The first reliable accelerated scoreboard turn N; None without an accelerated start."""
        return first_reliable_accelerated_scoreboard_turn(self._settings)

    def other_holder_turn_since(self, claim: ShipIdClaim, since: int) -> int | None:
        """The latest turn in ``since..T-1`` on which a different ship held the claimed id.

        Sightings: censuses from T-1 down to ``since``, never below the accelerated
        ensure floor, skipping unreliable accelerated turns (micro-host snapshots,
        whose sightings other players' hosts have not caught up with). Starting
        ships: the latest turn in range covered by either level's hold. None when
        no hold on the id in range is a different ship.
        """
        sighting = self._latest_sighting_hold(claim, since)
        covered_turns = [
            last_covered
            for hold in (*self._starting_holds_on(claim.ship_id), sighting)
            if hold is not None
            and is_different_ship(hold.identity, claim.identity)
            and (last_covered := self._last_covered_turn(hold, since)) is not None
        ]
        return max(covered_turns, default=None)

    def _last_covered_turn(self, hold: Hold, since: int) -> int | None:
        last_covered = min(hold.last_turn, self._settings.turn - 1)
        if last_covered < max(since, hold.first_turn):
            return None
        return last_covered

    def _latest_sighting_hold(self, claim: ShipIdClaim, since: int) -> Hold | None:
        """The claim's latest different-holder sighting, scanning down to ``since`` at least.

        The scan resumes below the turns already scanned for the claim, and stops for
        good at the first sighting found. The sighting may lie below ``since``; the
        caller clips it to the asked range.
        """
        floor = max(since, accelerated_ensure_floor(self._settings, self._settings.turn))
        scan = self._sighting_scans.setdefault(
            claim, _SightingScan(scanned_down_to=self._settings.turn)
        )
        if scan.hold is None and floor < scan.scanned_down_to:
            scan.hold = self._scan_sightings(claim, scan.scanned_down_to - 1, floor)
            scan.scanned_down_to = floor
        return scan.hold

    def _scan_sightings(self, claim: ShipIdClaim, top: int, floor: int) -> Hold | None:
        """The latest sighting of a different ship on the claimed id in ``floor..top``."""
        for turn_number in range(top, floor - 1, -1):
            if is_unreliable_accelerated_scoreboard_turn(turn_number, self._settings):
                continue
            census = self._ship_id_census(turn_number)
            if census is None:
                continue
            holder = census.holder(claim.ship_id, self._hulls_by_id)
            if holder is not None and is_different_ship(holder, claim.identity):
                return Hold(first_turn=turn_number, last_turn=turn_number, identity=holder)
        return None

    def _starting_holds_on(self, ship_id: int) -> tuple[Hold, ...]:
        if ship_id not in self._starting_id_range:
            return ()
        if self._starting_holds is None:
            self._starting_holds = self._build_starting_holds()
        return self._starting_holds.get(ship_id, ())

    def _build_starting_holds(self) -> Mapping[int, tuple[Hold, ...]]:
        boards = readable_boards(self._settings, self._settings.turn, self._ship_id_census)
        slot_holds = {
            player.id: starting_ship_hold(
                player.id, creation_starting_freighters(player, self._settings), boards
            )
            for player in self._roster
        }
        order_free_close = min(slot_hold.close_turn for slot_hold in slot_holds.values())
        holds_by_id: dict[int, list[Hold]] = {
            ship_id: [
                Hold(
                    first_turn=STARTING_SHIP_BUILT_TURN,
                    last_turn=order_free_close,
                    identity=ORDER_FREE_STARTER_IDENTITY,
                )
            ]
            for ship_id in self._starting_id_range
        }
        facts = StarterGateFacts(
            settings=self._settings,
            roster=self._roster,
            evidence=(
                self._opening_starter_evidence()
                if _settings_admit_slot_starter_ids(self._settings)
                else None
            ),
        )
        for slot_id, slot_hold in slot_holds.items():
            ship_id = starter_ship_id(slot_id, facts)
            if ship_id is None or slot_hold.owned_from_turn is None:
                continue
            holds_by_id.setdefault(ship_id, []).append(
                Hold(
                    first_turn=slot_hold.owned_from_turn,
                    last_turn=slot_hold.close_turn,
                    identity=SLOT_STARTER_IDENTITY,
                )
            )
        return MappingProxyType({ship_id: tuple(holds) for ship_id, holds in holds_by_id.items()})
