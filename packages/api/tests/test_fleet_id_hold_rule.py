"""Tests for the fleet ship id hold rule: which rows may be a claimed id's ship."""

from __future__ import annotations

import uuid
from dataclasses import replace

import pytest
from api.analytics.fleet.id_bound_ingest import (
    NotAnIdKnownRecordError,
    claim_from_sighting,
    claim_from_survivor,
    id_hold_admits,
    id_hold_excluding_turn,
)
from api.analytics.fleet.turn_context import FleetTurnContext
from api.analytics.fleet.types import (
    FleetEvidenceEvent,
    FleetFieldBounded,
    FleetFieldConstraint,
    FleetFieldKnown,
    FleetFieldOptions,
    FleetFieldUnknown,
    FleetShipRecord,
    FleetShipRecordFields,
)
from api.concepts.ship_id_holds import HolderIdentity, ShipIdCensus, ShipIdClaim
from api.concepts.turn_component_catalog import hulls_by_id
from api.models.game import TurnInfo

from tests.fleet_fixtures import fleet_turn_context, single_ship_turn, unobserved_placeholder
from tests.ship_id_holds_fixtures import sighting_census

SHELL_TURN = 10
# The sample turn's accelerated start: turn 3 is the first reliable scoreboard turn N.
FIRST_RELIABLE_TURN = 3
# Above the sample roster's starting ids, so only sightings hold it.
SHIP_ID = 40
WARSHIP_HULL_ID = 1
FREIGHTER_HULL_ID = 15
SHOWN_BUILT_TURN = 7


def _shell(*, hull_id: int = WARSHIP_HULL_ID, built_turn: int = SHOWN_BUILT_TURN) -> TurnInfo:
    """Shell turn 10 sighting ship 40 with this hull and shown built turn."""
    turn = single_ship_turn(
        turn_number=SHELL_TURN, ship_id=SHIP_ID, owner_id=1, x=1000, y=1000, hull_id=hull_id
    )
    return replace(turn, ships=[replace(turn.ships[0], turn=built_turn)])


def _context(
    *censuses: tuple[int, ShipIdCensus], shell: TurnInfo | None = None
) -> FleetTurnContext:
    return fleet_turn_context(shell or _shell(), censuses=dict(censuses))


def _freighter_on_ship_id(turn_number: int) -> tuple[int, ShipIdCensus]:
    return turn_number, sighting_census((SHIP_ID, FREIGHTER_HULL_ID, 0))


def _sighting_claim(shell: TurnInfo) -> ShipIdClaim:
    return claim_from_sighting(shell.ships[0], hulls_by_id(shell))


def _row(built_turn: FleetFieldConstraint, *events: FleetEvidenceEvent) -> FleetShipRecord:
    return FleetShipRecord(
        record_id=str(uuid.uuid4()),
        fields=FleetShipRecordFields(
            ship_id=FleetFieldBounded(operator="lte", value=99), built_turn=built_turn
        ),
        events=list(events),
    )


def _placeholder_made_on(shell_turn: int, built_turn: int) -> FleetShipRecord:
    record = unobserved_placeholder("placeholder", "warship", built_scoreboard_turn=shell_turn)
    record.fields.built_turn = FleetFieldKnown(built_turn)
    return record


def _starting_inventory_row(seed_turn: int) -> FleetShipRecord:
    return _row(
        FleetFieldKnown(1),
        FleetEvidenceEvent(
            event_id=str(uuid.uuid4()),
            kind="scoreboard_delta",
            turn=seed_turn,
            source="scoreboard",
            payload={
                "shipClass": "warship",
                "warshipDelta": 0,
                "freighterDelta": 0,
                "homeworldStartingInventory": True,
            },
        ),
    )


@pytest.mark.parametrize(
    ("built_turn", "expected_excluding_turn"),
    [
        (FleetFieldKnown(5), 6),
        (FleetFieldKnown(6), 6),
        (FleetFieldOptions(values=[3, 5]), 6),
        (FleetFieldKnown(7), None),
        (FleetFieldOptions(values=[5, 7]), None),
        (FleetFieldUnknown(), None),
    ],
)
def test_a_row_whose_ship_existed_while_a_different_ship_held_the_id_is_ruled_out(
    built_turn: FleetFieldConstraint, expected_excluding_turn: int | None
) -> None:
    context = _context(_freighter_on_ship_id(6))
    claim = _sighting_claim(context.turn)
    record = _row(built_turn)

    assert id_hold_excluding_turn(record, claim, context.ship_id_holds) == expected_excluding_turn
    assert id_hold_admits(record, claim, context.ship_id_holds) is (expected_excluding_turn is None)


def test_the_same_ship_holding_the_id_earlier_does_not_rule_a_row_out() -> None:
    context = _context((6, sighting_census((SHIP_ID, WARSHIP_HULL_ID, SHOWN_BUILT_TURN))))

    assert id_hold_admits(
        _row(FleetFieldKnown(5)), _sighting_claim(context.turn), context.ship_id_holds
    )


def test_build_placeholders_made_on_the_first_reliable_turn_are_exempt() -> None:
    context = _context(_freighter_on_ship_id(FIRST_RELIABLE_TURN))
    claim = _sighting_claim(context.turn)

    made_on_n = _placeholder_made_on(FIRST_RELIABLE_TURN, built_turn=2)
    made_after_n = _placeholder_made_on(FIRST_RELIABLE_TURN + 1, built_turn=FIRST_RELIABLE_TURN)

    assert id_hold_admits(made_on_n, claim, context.ship_id_holds)
    assert id_hold_excluding_turn(made_after_n, claim, context.ship_id_holds) == FIRST_RELIABLE_TURN


@pytest.mark.parametrize("seed_turn", [FIRST_RELIABLE_TURN, 5])
def test_starting_inventory_rows_are_exempt(seed_turn: int) -> None:
    """Original starters (seeded on N) and late joiners' (seeded on their first row) alike."""
    context = _context(_freighter_on_ship_id(FIRST_RELIABLE_TURN), _freighter_on_ship_id(6))

    assert id_hold_admits(
        _starting_inventory_row(seed_turn), _sighting_claim(context.turn), context.ship_id_holds
    )


def test_a_sighting_claims_its_hull_and_shown_built_turn() -> None:
    shell = _shell()
    hulls = hulls_by_id(shell)

    assert _sighting_claim(shell) == ShipIdClaim(
        ship_id=SHIP_ID, identity=HolderIdentity.of(WARSHIP_HULL_ID, SHOWN_BUILT_TURN, hulls)
    )
    hidden = replace(shell.ships[0], hullid=0, turn=0)
    assert claim_from_sighting(hidden, hulls).identity == HolderIdentity(
        hull_id=None, is_freighter=None, built_turn=None
    )


def _survivor(*, built_turn: int) -> FleetShipRecord:
    return FleetShipRecord(
        record_id="survivor",
        fields=FleetShipRecordFields(
            ship_id=FleetFieldKnown(SHIP_ID),
            hull=FleetFieldKnown(WARSHIP_HULL_ID),
            built_turn=FleetFieldKnown(built_turn),
        ),
    )


def test_a_survivor_claims_its_built_turn_only_from_the_shell_turn_sighting() -> None:
    """A wrong inferred ``builtTurn`` does not make the survivor's own earlier sighting differ."""
    context = _context((8, sighting_census((SHIP_ID, WARSHIP_HULL_ID, SHOWN_BUILT_TURN))))
    hulls = hulls_by_id(context.turn)
    survivor = _survivor(built_turn=3)
    absorbable = _row(FleetFieldKnown(5))

    claim = claim_from_survivor(survivor, context, hulls)

    assert claim.identity.built_turn == SHOWN_BUILT_TURN
    assert id_hold_admits(absorbable, claim, context.ship_id_holds)
    claim_from_built_turn_field = ShipIdClaim(
        ship_id=SHIP_ID, identity=HolderIdentity.of(WARSHIP_HULL_ID, 3, hulls)
    )
    assert not id_hold_admits(absorbable, claim_from_built_turn_field, context.ship_id_holds)


def test_a_survivor_the_shell_turn_does_not_sight_claims_no_built_turn() -> None:
    context = _context(shell=replace(_shell(), ships=[]))

    claim = claim_from_survivor(_survivor(built_turn=3), context, hulls_by_id(context.turn))

    assert claim.identity.built_turn is None
    assert claim.identity.hull_id == WARSHIP_HULL_ID


def test_a_survivor_whose_shell_turn_sighting_was_killed_claims_no_built_turn() -> None:
    shell = _shell()
    context = _context(shell=replace(shell, ships=[replace(shell.ships[0], turnkilled=SHELL_TURN)]))

    claim = claim_from_survivor(_survivor(built_turn=3), context, hulls_by_id(context.turn))

    assert claim.identity.built_turn is None


def test_a_survivor_claim_needs_a_known_ship_id() -> None:
    context = _context()

    with pytest.raises(NotAnIdKnownRecordError):
        claim_from_survivor(_row(FleetFieldKnown(5)), context, hulls_by_id(context.turn))
