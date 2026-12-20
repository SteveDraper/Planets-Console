"""Tests for ship id hold primitives: identities, censuses and the sighting scan."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.concepts.accelerated_scoreboard import board_totals_readable_for_starting_holds
from api.concepts.hulls import (
    GENERIC_FREIGHTER_SENTINEL_HULL_ID,
    UNKNOWN_MILITARY_SHIP_SENTINEL_HULL_ID,
)
from api.concepts.ship_id_holds import (
    ClassCounts,
    Hold,
    HolderIdentity,
    InvalidHoldError,
    ShipIdCensus,
    ShipIdClaim,
    ShipIdHolds,
    is_different_ship,
    is_live_sighting,
    observed_built_turn,
)
from api.concepts.turn_component_catalog import hulls_by_id
from api.models.game import TurnInfo
from api.models.ship import Ship

from tests.fleet_fixtures import single_ship_turn
from tests.ship_id_holds_fixtures import CensusLookup, EvidenceLookup

WARSHIP_HULL_ID = 1
FREIGHTER_HULL_ID = 15
UNCATALOGUED_HULL_ID = 1064
ACCELERATED_TURNS = 3


def _turn(turn_number: int, *, accelerated_turns: int = ACCELERATED_TURNS) -> TurnInfo:
    turn = single_ship_turn(turn_number=turn_number, ship_id=1, owner_id=1, x=1000, y=1000)
    settings = replace(turn.settings, acceleratedturns=accelerated_turns)
    return replace(turn, settings=settings, ships=[])


def _ship(
    template: TurnInfo,
    ship_id: int,
    *,
    hull_id: int = WARSHIP_HULL_ID,
    built_turn: int = 0,
    turnkilled: int = 0,
) -> Ship:
    ship = single_ship_turn(
        turn_number=template.settings.turn, ship_id=ship_id, owner_id=2, x=1000, y=1000
    ).ships[0]
    return replace(ship, hullid=hull_id, turn=built_turn, turnkilled=turnkilled)


def _census_turn(turn_number: int, *ships: tuple[int, int, int]) -> TurnInfo:
    """A turn whose live ships are (ship id, hull id, built turn) triples."""
    turn = _turn(turn_number)
    return replace(
        turn,
        ships=[
            _ship(turn, ship_id, hull_id=hull_id, built_turn=built_turn)
            for ship_id, hull_id, built_turn in ships
        ],
    )


HULLS = hulls_by_id(_turn(10))


def _identity(hull_id: int | None = None, built_turn: int | None = None) -> HolderIdentity:
    return HolderIdentity.of(hull_id, built_turn, HULLS)


@pytest.mark.parametrize(("turn", "expected"), [(0, None), (7, 7)])
def test_observed_built_turn(turn: int, expected: int | None) -> None:
    template = _turn(10)
    assert observed_built_turn(_ship(template, 4, built_turn=turn)) == expected


@pytest.mark.parametrize(("turnkilled", "expected"), [(0, True), (9, False)])
def test_is_live_sighting(turnkilled: int, expected: bool) -> None:
    assert is_live_sighting(_ship(_turn(10), 4, turnkilled=turnkilled)) is expected


@pytest.mark.parametrize(
    ("hull_id", "expected"),
    [
        (None, HolderIdentity(hull_id=None, is_freighter=None, built_turn=5)),
        (
            GENERIC_FREIGHTER_SENTINEL_HULL_ID,
            HolderIdentity(hull_id=None, is_freighter=True, built_turn=5),
        ),
        (
            UNKNOWN_MILITARY_SHIP_SENTINEL_HULL_ID,
            HolderIdentity(hull_id=None, is_freighter=False, built_turn=5),
        ),
        (
            WARSHIP_HULL_ID,
            HolderIdentity(hull_id=WARSHIP_HULL_ID, is_freighter=False, built_turn=5),
        ),
        (
            FREIGHTER_HULL_ID,
            HolderIdentity(hull_id=FREIGHTER_HULL_ID, is_freighter=True, built_turn=5),
        ),
        (
            UNCATALOGUED_HULL_ID,
            HolderIdentity(hull_id=UNCATALOGUED_HULL_ID, is_freighter=None, built_turn=5),
        ),
    ],
)
def test_holder_identity_resolves_hull_class(hull_id: int | None, expected: HolderIdentity) -> None:
    assert _identity(hull_id, 5) == expected


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        # Both hulls known: they decide, whatever the class says.
        ((WARSHIP_HULL_ID, None), (FREIGHTER_HULL_ID, None), True),
        ((WARSHIP_HULL_ID, None), (WARSHIP_HULL_ID, None), False),
        ((UNCATALOGUED_HULL_ID, None), (WARSHIP_HULL_ID, None), True),
        # One hull unknown: classes decide when both are known.
        ((WARSHIP_HULL_ID, None), (GENERIC_FREIGHTER_SENTINEL_HULL_ID, None), True),
        ((FREIGHTER_HULL_ID, None), (GENERIC_FREIGHTER_SENTINEL_HULL_ID, None), False),
        ((FREIGHTER_HULL_ID, None), (UNKNOWN_MILITARY_SHIP_SENTINEL_HULL_ID, None), True),
        ((UNCATALOGUED_HULL_ID, None), (GENERIC_FREIGHTER_SENTINEL_HULL_ID, None), False),
        (
            (GENERIC_FREIGHTER_SENTINEL_HULL_ID, None),
            (UNKNOWN_MILITARY_SHIP_SENTINEL_HULL_ID, None),
            True,
        ),
        ((None, None), (WARSHIP_HULL_ID, None), False),
        # Shown built turns that differ always tell ships apart.
        ((WARSHIP_HULL_ID, 4), (WARSHIP_HULL_ID, 6), True),
        ((None, 4), (None, 6), True),
        ((WARSHIP_HULL_ID, 4), (WARSHIP_HULL_ID, 4), False),
        ((WARSHIP_HULL_ID, 4), (WARSHIP_HULL_ID, None), False),
    ],
)
def test_is_different_ship(
    first: tuple[int | None, int | None],
    second: tuple[int | None, int | None],
    expected: bool,
) -> None:
    assert is_different_ship(_identity(*first), _identity(*second)) is expected
    assert is_different_ship(_identity(*second), _identity(*first)) is expected


def test_hold_rejects_empty_and_pre_game_intervals() -> None:
    identity = _identity(WARSHIP_HULL_ID)
    assert Hold(first_turn=3, last_turn=3, identity=identity).last_turn == 3
    with pytest.raises(InvalidHoldError):
        Hold(first_turn=5, last_turn=4, identity=identity)
    with pytest.raises(InvalidHoldError):
        Hold(first_turn=0, last_turn=4, identity=identity)


def test_census_records_live_sightings_and_skips_killed_ships() -> None:
    turn = _turn(10)
    turn = replace(
        turn,
        ships=[
            _ship(turn, 4, hull_id=WARSHIP_HULL_ID, built_turn=6),
            _ship(turn, 7, hull_id=FREIGHTER_HULL_ID),
            _ship(turn, 9, hull_id=WARSHIP_HULL_ID, built_turn=2, turnkilled=10),
        ],
    )
    census = ShipIdCensus.of(turn)

    assert len(census.hull_by_id) == 8
    assert census.holder(4, HULLS) == _identity(WARSHIP_HULL_ID, 6)
    assert census.holder(7, HULLS) == _identity(FREIGHTER_HULL_ID, None)
    assert census.holder(5, HULLS) is None
    assert census.holder(9, HULLS) is None


def test_census_holds_ship_and_hull_ids_above_999() -> None:
    census = ShipIdCensus.of(_census_turn(10, (1235, UNCATALOGUED_HULL_ID, 9)))

    assert len(census.hull_by_id) == 1236
    assert census.holder(1235, HULLS) == _identity(UNCATALOGUED_HULL_ID, 9)
    assert census.holder(5000, HULLS) is None


def test_census_of_a_turn_with_no_ships_is_empty() -> None:
    census = ShipIdCensus.of(_turn(10))
    assert len(census.hull_by_id) == 0
    assert census.holder(0, HULLS) is None


def test_census_class_counts_read_only_rows_that_belong_to_the_turn() -> None:
    turn = _turn(10)
    own_row, stale_row, *_ = turn.scores
    turn = replace(
        turn,
        scores=[
            replace(own_row, turn=10, ownerid=3, freighters=2, capitalships=5),
            replace(stale_row, turn=9, ownerid=4, freighters=1, capitalships=1),
        ],
    )

    assert dict(ShipIdCensus.of(turn).class_counts) == {
        3: ClassCounts(freighters=2, capital_ships=5)
    }


def _census_lookup(turns: list[TurnInfo]) -> CensusLookup:
    return CensusLookup({turn.settings.turn: ShipIdCensus.of(turn) for turn in turns})


def _sighting_holds(turn: TurnInfo, lookup: CensusLookup) -> ShipIdHolds:
    """Holds on the sample turn; its roster's starting ids are 1..3, so id 4 has only sightings."""
    return ShipIdHolds(turn, lookup, EvidenceLookup(None))


WARSHIP_CLAIM = ShipIdClaim(ship_id=4, identity=_identity(WARSHIP_HULL_ID))


def test_sighting_scan_reports_latest_different_holder_in_window() -> None:
    lookup = _census_lookup(
        [
            _census_turn(5, (4, FREIGHTER_HULL_ID, 0)),
            _census_turn(6, (4, FREIGHTER_HULL_ID, 0)),
            _census_turn(8, (4, WARSHIP_HULL_ID, 0)),
        ]
    )
    holds = _sighting_holds(_turn(10), lookup)

    assert holds.other_holder_turn_since(WARSHIP_CLAIM, 4) == 6
    assert lookup.requested == [9, 8, 7, 6]


def test_sighting_scan_window_stops_at_since() -> None:
    lookup = _census_lookup([_census_turn(5, (4, FREIGHTER_HULL_ID, 0))])
    holds = _sighting_holds(_turn(10), lookup)

    assert holds.other_holder_turn_since(WARSHIP_CLAIM, 6) is None
    assert lookup.requested == [9, 8, 7, 6]


def test_sighting_scan_reads_each_turn_once_per_claim_across_since_values() -> None:
    lookup = _census_lookup([_census_turn(5, (4, FREIGHTER_HULL_ID, 0))])
    holds = _sighting_holds(_turn(10), lookup)

    assert holds.other_holder_turn_since(WARSHIP_CLAIM, 8) is None
    assert holds.other_holder_turn_since(WARSHIP_CLAIM, 9) is None
    assert holds.other_holder_turn_since(WARSHIP_CLAIM, 4) == 5
    assert holds.other_holder_turn_since(WARSHIP_CLAIM, 2) == 5
    assert holds.other_holder_turn_since(WARSHIP_CLAIM, 6) is None
    assert lookup.requested == [9, 8, 7, 6, 5]


def test_sighting_scan_is_kept_per_claim() -> None:
    lookup = _census_lookup([_census_turn(7, (4, FREIGHTER_HULL_ID, 0))])
    holds = _sighting_holds(_turn(10), lookup)
    freighter_claim = ShipIdClaim(ship_id=4, identity=_identity(FREIGHTER_HULL_ID))

    assert holds.other_holder_turn_since(WARSHIP_CLAIM, 4) == 7
    assert holds.other_holder_turn_since(freighter_claim, 4) is None
    assert lookup.requested == [9, 8, 7, 9, 8, 7, 6, 5, 4]


def test_sighting_scan_ignores_the_same_ship_and_other_ids() -> None:
    lookup = _census_lookup(
        [
            _census_turn(7, (4, WARSHIP_HULL_ID, 0), (5, FREIGHTER_HULL_ID, 0)),
            _census_turn(8),
        ]
    )
    holds = _sighting_holds(_turn(10), lookup)

    assert holds.other_holder_turn_since(WARSHIP_CLAIM, 4) is None


def test_sighting_scan_tells_ships_apart_by_shown_built_turn() -> None:
    lookup = _census_lookup([_census_turn(7, (4, WARSHIP_HULL_ID, 5))])
    holds = _sighting_holds(_turn(10), lookup)
    claim = ShipIdClaim(ship_id=4, identity=_identity(WARSHIP_HULL_ID, 8))

    assert holds.other_holder_turn_since(claim, 4) == 7


def test_sighting_scan_never_reads_below_the_accelerated_ensure_floor() -> None:
    lookup = _census_lookup([_census_turn(turn, (4, FREIGHTER_HULL_ID, 0)) for turn in (1, 2)])
    holds = _sighting_holds(_turn(5), lookup)

    assert holds.other_holder_turn_since(WARSHIP_CLAIM, 1) is None
    assert lookup.requested == [4, 3]


def test_sighting_scan_skips_micro_host_turns_before_the_first_reliable_turn() -> None:
    lookup = _census_lookup([_census_turn(1, (4, FREIGHTER_HULL_ID, 0))])
    holds = _sighting_holds(_turn(2, accelerated_turns=5), lookup)

    assert holds.other_holder_turn_since(WARSHIP_CLAIM, 1) is None
    assert lookup.requested == []


def test_sighting_scan_reads_turn_1_without_accelerated_start() -> None:
    lookup = _census_lookup([_census_turn(1, (4, FREIGHTER_HULL_ID, 0))])
    holds = _sighting_holds(_turn(3, accelerated_turns=0), lookup)

    assert holds.other_holder_turn_since(WARSHIP_CLAIM, 1) == 1


@pytest.mark.parametrize(
    ("accelerated_turns", "turn_number", "expected"),
    [
        (0, 1, False),
        (0, 2, True),
        (3, 1, False),
        (3, 2, False),
        (3, 3, True),
        (3, 4, True),
        (1, 1, True),
    ],
)
def test_board_totals_readable_for_starting_holds(
    accelerated_turns: int, turn_number: int, expected: bool
) -> None:
    settings = replace(_turn(10).settings, acceleratedturns=accelerated_turns)
    assert board_totals_readable_for_starting_holds(settings, turn_number) is expected
