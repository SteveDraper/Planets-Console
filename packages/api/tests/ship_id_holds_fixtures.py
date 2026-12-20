"""Ship id hold test fixtures: board censuses, rosters and opening starter evidence.

Game 691384's freighter counts on turns 3..12 come from its stored boards (the
trimmed documents in ``scoreboard_691384_fixtures`` keep turns 3, 4, 8 and 12).
Its accelerated start has N = 3, so turns 1 and 2 are unreliable. Player 4 joined
an open slot and has its first row on turn 4; player 1 shows its freighter fall
on turn 8, and player 4 on turn 11.
"""

from __future__ import annotations

from array import array
from collections.abc import Mapping
from dataclasses import replace
from types import MappingProxyType

from api.concepts.accelerated_scoreboard import HOMEBASE_STARTING_FREIGHTER_HULL_ID
from api.concepts.ship_id_holds import (
    ClassCounts,
    OpeningStarterEvidence,
    ShipIdCensus,
    ShipIdHolds,
)
from api.models.game import TurnInfo
from api.models.ship import Ship

from tests import scoreboard_691384_fixtures as game_691384

# Freighters per player 1..11 by turn; None where the player has no row.
FREIGHTERS_691384: Mapping[int, tuple[int | None, ...]] = MappingProxyType(
    {
        3: (3, 1, 3, None, 3, 1, 1, 3, 2, 3, 3),
        4: (3, 1, 3, 1, 3, 1, 1, 3, 2, 3, 3),
        5: (3, 2, 3, 1, 3, 1, 1, 4, 2, 3, 4),
        6: (3, 2, 4, 1, 3, 1, 1, 4, 2, 3, 4),
        7: (3, 3, 5, 1, 4, 1, 1, 4, 2, 3, 4),
        8: (2, 3, 5, 1, 4, 1, 1, 4, 3, 3, 5),
        9: (3, 3, 6, 1, 6, 0, 1, 4, 4, 4, 5),
        10: (3, 3, 6, 1, 6, 0, 2, 5, 4, 4, 5),
        11: (3, 3, 7, 0, 6, 0, 2, 5, 4, 4, 5),
        12: (3, 3, 8, 0, 6, 0, 2, 4, 5, 5, 6),
    }
)
SHELL_TURN_691384 = 12
VIEWPOINT_691384 = game_691384.PERSPECTIVE


def board_census(freighters_by_owner: Mapping[int, int]) -> ShipIdCensus:
    """A census with no sightings whose board shows these freighter counts (no warships)."""
    return ShipIdCensus(
        hull_by_id=array("H"),
        built_turn_by_id=array("H"),
        class_counts=MappingProxyType(
            {
                owner_id: ClassCounts(freighters=freighters, capital_ships=0)
                for owner_id, freighters in freighters_by_owner.items()
            }
        ),
    )


def sighting_census(*holders: tuple[int, int, int]) -> ShipIdCensus:
    """A census with no board rows whose live ships are (ship id, hull id, built turn) triples.

    A built turn of 0 is one the turn does not show.
    """
    size = max((ship_id for ship_id, _, _ in holders), default=-1) + 1
    hull_by_id = array("H", bytes(2 * size))
    built_turn_by_id = array("H", bytes(2 * size))
    for ship_id, hull_id, built_turn in holders:
        hull_by_id[ship_id] = hull_id
        built_turn_by_id[ship_id] = built_turn
    return ShipIdCensus(
        hull_by_id=hull_by_id,
        built_turn_by_id=built_turn_by_id,
        class_counts=MappingProxyType({}),
    )


def board_census_by_slot(freighters_by_slot: tuple[int | None, ...]) -> ShipIdCensus:
    """A board census from per-slot counts, slot 1 first; None is a slot with no row."""
    return board_census(
        {
            slot_id: freighters
            for slot_id, freighters in enumerate(freighters_by_slot, start=1)
            if freighters is not None
        }
    )


def censuses_691384() -> dict[int, ShipIdCensus]:
    """Game 691384's board censuses on turns 3..12."""
    return {turn: board_census_by_slot(counts) for turn, counts in FREIGHTERS_691384.items()}


class CensusLookup:
    """A census lookup over prepared censuses that records the turns it is asked for."""

    def __init__(self, censuses: Mapping[int, ShipIdCensus]) -> None:
        self._censuses = dict(censuses)
        self.requested: list[int] = []

    def __call__(self, turn_number: int) -> ShipIdCensus | None:
        self.requested.append(turn_number)
        return self._censuses.get(turn_number)


class EvidenceLookup:
    """An opening starter evidence lookup that counts its calls."""

    def __init__(self, evidence: OpeningStarterEvidence | None) -> None:
        self._evidence = evidence
        self.calls = 0

    def __call__(self) -> OpeningStarterEvidence | None:
        self.calls += 1
        return self._evidence


def shell_turn_691384() -> TurnInfo:
    """Game 691384's turn 12: the accelerated-start settings and the 11-slot roster."""
    return game_691384.raw_turn_691384(SHELL_TURN_691384)


def opening_ship(
    template: TurnInfo,
    ship_id: int,
    owner_id: int,
    *,
    hull_id: int = HOMEBASE_STARTING_FREIGHTER_HULL_ID,
    built_turn: int = 1,
) -> Ship:
    """A live turn-1 ship copied from the template turn's first ship."""
    return replace(
        template.ships[0],
        id=ship_id,
        ownerid=owner_id,
        hullid=hull_id,
        turn=built_turn,
        turnkilled=0,
    )


def opening_evidence(viewpoint: int, *ships: Ship) -> OpeningStarterEvidence:
    return OpeningStarterEvidence(viewpoint=viewpoint, viewpoint_turn_1_ships=ships)


def slot_starter_evidence(template: TurnInfo, viewpoint: int) -> OpeningStarterEvidence:
    """Turn 1 evidence showing the viewpoint's starter on its own slot id."""
    return opening_evidence(viewpoint, opening_ship(template, viewpoint, viewpoint))


def with_races(turn: TurnInfo, race_ids: tuple[int, ...]) -> TurnInfo:
    """The turn with a roster of slots 1..len(race_ids) carrying these race ids."""
    template = turn.players[0]
    return replace(
        turn,
        players=[
            replace(template, id=slot_id, raceid=race_id)
            for slot_id, race_id in enumerate(race_ids, start=1)
        ],
    )


def holds_691384(
    censuses: Mapping[int, ShipIdCensus] | None = None,
    evidence: OpeningStarterEvidence | None = None,
) -> ShipIdHolds:
    """Holds at game 691384's shell turn 12 over its board censuses."""
    shell = shell_turn_691384()
    return ShipIdHolds(
        shell,
        CensusLookup(censuses_691384() if censuses is None else censuses),
        EvidenceLookup(evidence),
    )
