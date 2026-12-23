"""Departure capacity after the fleet-alibi cull: a visibly present ship cannot depart."""

from dataclasses import replace

import pytest
from api.analytics.fleet.types import FleetAcquisitionLedger, FleetFieldKnown, FleetShipRecord
from api.analytics.military_score_inference.actions import build_action_catalog
from api.analytics.military_score_inference.count_lattice import DeparturePin, departure_pin
from api.analytics.military_score_inference.inference_api_payload import format_inference_summary
from api.analytics.military_score_inference.models import InferenceProblem
from api.analytics.military_score_inference.public_scoreboard_pairing import (
    RowLattice,
    TransferBudget,
)
from api.analytics.military_score_inference.ship_transfer_families import (
    SHIP_DEPARTURE_ACTION_PREFIX,
    TRADE_ACTION_PREFIX,
    ShipTransferCatalogFragment,
    build_ship_transfer_catalog_fragment,
)
from api.analytics.military_score_inference.solver import STATUS_EXACT, solve_inference_problem

from tests.fixtures.military_score_inference import _observation
from tests.fixtures.ship_transfer_families import (
    _class_flip_trade_catalog,
    _class_only_freighter_record,
    _class_only_warship_record,
    _known_warship_record,
    _peer_row,
    _transfer_fragment_kwargs,
    _two_ship_class_flip_trade_fragment,
    _viewpoint_ship,
)

SHIP_ID = 41
OTHER_SHIP_ID = 42
OTHER_PLAYER_ID = 3


def _seen_as(record: FleetShipRecord, ship_id: int) -> FleetShipRecord:
    """The same record with a known ship id, so a sighting can alibi it."""
    return replace(record, fields=replace(record.fields, ship_id=FleetFieldKnown(ship_id)))


def _drop_fragment(
    synthetic_catalog_context, records, *, this_turn_ships=(), warship=-1, freighter=0
) -> ShipTransferCatalogFragment:
    return build_ship_transfer_catalog_fragment(
        _observation(warship_delta=warship, freighter_delta=freighter, priority_point_delta=1),
        peer_rows=(),
        prior_fleet_records=records,
        **_transfer_fragment_kwargs(synthetic_catalog_context, this_turn_ships=this_turn_ships),
    )


def _has_no_departure_capacity(fragment: ShipTransferCatalogFragment) -> bool:
    return (
        fragment.actions,
        fragment.prior_warship_departure_cap,
        fragment.prior_freighter_departure_cap,
        fragment.prior_departure_group_caps,
        fragment.extra_warship_capacity,
        fragment.extra_freighter_capacity,
    ) == ((), 0, 0, {}, 0, 0)


@pytest.mark.parametrize("warship", [0, -1], ids=["flat", "falling"])
def test_a_visible_warship_adds_no_departure_capacity(synthetic_catalog_context, warship):
    record, _ = _known_warship_record(synthetic_catalog_context)
    fragment = _drop_fragment(
        synthetic_catalog_context,
        (_seen_as(record, SHIP_ID),),
        this_turn_ships=(_viewpoint_ship(ship_id=SHIP_ID),),
        warship=warship,
    )
    assert _has_no_departure_capacity(fragment)


def test_a_visible_freighter_adds_no_departure_capacity(synthetic_catalog_context):
    fragment = _drop_fragment(
        synthetic_catalog_context,
        (_seen_as(_class_only_freighter_record(), SHIP_ID),),
        this_turn_ships=(_viewpoint_ship(ship_id=SHIP_ID, hullid=15),),
        warship=0,
        freighter=-1,
    )
    assert _has_no_departure_capacity(fragment)


def test_a_retired_record_adds_no_departure_capacity(synthetic_catalog_context):
    record, _ = _known_warship_record(synthetic_catalog_context)
    fragment = _drop_fragment(synthetic_catalog_context, (replace(record, disposition="lost"),))
    assert _has_no_departure_capacity(fragment)


@pytest.mark.parametrize(
    ("record_ship_id", "this_turn_ships"),
    [
        (SHIP_ID, ()),
        (SHIP_ID, (_viewpoint_ship(ship_id=OTHER_SHIP_ID),)),
        (SHIP_ID, (_viewpoint_ship(ship_id=SHIP_ID, ownerid=OTHER_PLAYER_ID),)),
        (None, (_viewpoint_ship(ship_id=SHIP_ID),)),
    ],
    ids=["nothing seen", "another ship seen", "seen under another owner", "no known ship id"],
)
def test_a_ship_not_seen_still_owned_can_depart(
    synthetic_catalog_context, record_ship_id, this_turn_ships
):
    record, military_2x = _known_warship_record(synthetic_catalog_context)
    if record_ship_id is not None:
        record = _seen_as(record, record_ship_id)
    fragment = _drop_fragment(synthetic_catalog_context, (record,), this_turn_ships=this_turn_ships)
    assert [action.id for action in fragment.actions] == [
        f"{SHIP_DEPARTURE_ACTION_PREFIX}warship:point:{military_2x}"
    ]
    assert fragment.prior_warship_departure_cap == 1
    assert fragment.extra_warship_capacity == 1


def _two_of_one_group(synthetic_catalog_context) -> tuple[FleetShipRecord, FleetShipRecord, int]:
    first, military_2x = _known_warship_record(synthetic_catalog_context, record_id="serpent-a")
    second, _ = _known_warship_record(synthetic_catalog_context, record_id="serpent-b")
    return _seen_as(first, SHIP_ID), _seen_as(second, OTHER_SHIP_ID), military_2x


def test_a_group_can_depart_only_its_unseen_ships_and_the_pin_names_the_same_one(
    synthetic_catalog_context,
):
    first, second, military_2x = _two_of_one_group(synthetic_catalog_context)
    this_turn_ships = (_viewpoint_ship(ship_id=SHIP_ID),)
    fragment = _drop_fragment(
        synthetic_catalog_context, (first, second), this_turn_ships=this_turn_ships
    )
    (departure,) = fragment.actions
    assert departure.upper_bound == 1
    assert fragment.prior_departure_group_caps == {f"warship:point:{military_2x}": 1}
    assert fragment.prior_warship_departure_cap == 1

    pins = departure_pin(
        RowLattice(
            warship_delta=-1,
            freighter_delta=0,
            trades=(),
            budget=TransferBudget(implied_ships_built=None, starbases=0, net=-1, excess_out=0),
        ),
        FleetAcquisitionLedger(player_id=8, records=[first, second]),
        this_turn_ships,
        hulls_by_id=synthetic_catalog_context["hulls_by_id"],
    )
    assert pins == (
        DeparturePin(kind="exact_set", ship_class="warship", record_ids=(second.record_id,)),
    )


@pytest.mark.parametrize(
    ("this_turn_ships", "is_offered"),
    [((), True), ((_viewpoint_ship(ship_id=SHIP_ID),), False)],
    ids=["both unseen", "one still owned"],
)
def test_a_two_ship_class_flip_needs_two_unseen_ships_in_one_group(
    synthetic_catalog_context, this_turn_ships, is_offered
):
    first, second, military_2x = _two_of_one_group(synthetic_catalog_context)
    _, fragment = _two_ship_class_flip_trade_fragment(
        synthetic_catalog_context,
        (first, second),
        military_delta_2x=-2 * military_2x,
        this_turn_ships=this_turn_ships,
    )
    trades = [action for action in fragment.actions if action.id.startswith(TRADE_ACTION_PREFIX)]
    assert bool(trades) is is_offered


@pytest.mark.parametrize("is_visible", [True, False], ids=["still owned", "unseen"])
def test_a_flat_column_offers_loss_and_replace_only_for_an_unseen_warship(
    sample_turn, synthetic_catalog_build_context, is_visible
):
    record, _ = _known_warship_record(synthetic_catalog_build_context)
    ships = (_viewpoint_ship(ship_id=SHIP_ID),) if is_visible else ()
    catalog = build_action_catalog(
        _observation(warship_delta=0, freighter_delta=0, priority_point_delta=1),
        **synthetic_catalog_build_context,
        turn=replace(sample_turn, ships=ships, scores=()),
        prior_fleet_records=(_seen_as(record, SHIP_ID),),
    )
    departures = [
        action
        for action in catalog.aggregate_actions
        if action.id.startswith(SHIP_DEPARTURE_ACTION_PREFIX)
    ]
    replacements = [combo for combo in catalog.ship_build_combos if combo.warship_delta > 0]
    assert bool(departures) is not is_visible
    assert bool(replacements) is not is_visible


def _swap_fragment(synthetic_catalog_context, records, *, this_turn_ships=()):
    observation = _observation(military_delta_2x=40, warship_delta=0, freighter_delta=0)
    fragment = build_ship_transfer_catalog_fragment(
        observation,
        peer_rows=(_peer_row(OTHER_PLAYER_ID, warship=0, military_2x=-40),),
        prior_fleet_records=records,
        **_transfer_fragment_kwargs(synthetic_catalog_context, this_turn_ships=this_turn_ships),
    )
    return observation, fragment


def test_a_swap_of_an_unpriced_warship_is_solved_and_worded_as_possible(synthetic_catalog_context):
    observation, fragment = _swap_fragment(
        synthetic_catalog_context, (_class_only_warship_record(),)
    )
    assert fragment.prior_departure_group_caps == {}
    result = solve_inference_problem(
        InferenceProblem(
            observation=observation,
            aggregate_actions=fragment.actions,
            prior_warship_departure_cap=fragment.prior_warship_departure_cap,
            prior_departure_group_caps=fragment.prior_departure_group_caps,
            max_solutions=5,
            time_limit_seconds=2.0,
        )
    )
    assert result.status == STATUS_EXACT
    (chosen,) = result.solutions[0].actions
    assert chosen.label == "Possible warship swap with player 3"
    assert format_inference_summary(result) == "Best: Possible warship swap with player 3"


def test_a_swap_needs_a_warship_that_is_not_seen_still_owned(synthetic_catalog_context):
    warship, _ = _known_warship_record(synthetic_catalog_context)
    _, fragment = _swap_fragment(
        synthetic_catalog_context,
        (_seen_as(warship, SHIP_ID), _class_only_freighter_record()),
        this_turn_ships=(_viewpoint_ship(ship_id=SHIP_ID),),
    )
    assert fragment.actions == ()


def test_a_class_flip_keeps_the_trade_wording(synthetic_catalog_context):
    _, fragment, _, _ = _class_flip_trade_catalog(synthetic_catalog_context)
    assert {action.label for action in fragment.actions} == {"Trade warship with player 3"}


def test_an_unpriced_warship_adds_no_departure_to_a_falling_column(synthetic_catalog_context):
    """The class cap counts it, but each departure is still held to its priced group."""
    priced, military_2x = _known_warship_record(synthetic_catalog_context)
    fragment = _drop_fragment(
        synthetic_catalog_context, (priced, _class_only_warship_record()), warship=-2
    )
    assert fragment.prior_warship_departure_cap == 2
    assert [action.upper_bound for action in fragment.actions] == [1]
    assert fragment.prior_departure_group_caps == {f"warship:point:{military_2x}": 1}
