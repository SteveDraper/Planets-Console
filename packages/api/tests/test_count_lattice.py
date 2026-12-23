"""Departure pin and fleet-alibi remainder sets."""

from __future__ import annotations

import pytest
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetFieldKnown,
    FleetFieldUnknown,
    FleetShipRecord,
    FleetShipRecordFields,
)
from api.analytics.military_score_inference.count_lattice import (
    DeparturePin,
    departure_pin,
    record_has_known_spec,
    remainder_sets_after_alibi,
)
from api.analytics.military_score_inference.public_scoreboard_pairing import (
    RowLattice,
    TradeMatch,
    public_scoreboard_row_from_observation,
    row_lattice,
    transfer_budget_for_row,
)
from api.models.ship import Ship

from tests.fixtures.military_score_inference import _observation
from tests.fixtures.ship_transfer_families import (
    _class_only_freighter_record,
    _class_only_warship_record,
    _known_warship_record,
    _multi_hull_unknown_warship,
    _scoreboard_class_event,
    _singleton_unknown_hull_warship,
)

DIAMOND_FLAME_HULL_ID = 63
PLAYER_ID = 8


def _ledger(*records: FleetShipRecord) -> FleetAcquisitionLedger:
    return FleetAcquisitionLedger(player_id=PLAYER_ID, records=list(records))


def _known_spec_warship(
    *,
    record_id: str,
    hull_id: int = 24,
    ship_id: int | None = None,
    engine_id: int = 1,
    beam_id: int = 1,
    launcher_id: int = 0,
) -> FleetShipRecord:
    return FleetShipRecord(
        record_id=record_id,
        fields=FleetShipRecordFields(
            ship_id=FleetFieldKnown(ship_id) if ship_id is not None else FleetFieldUnknown(),
            hull=FleetFieldKnown(hull_id),
            engine=FleetFieldKnown(engine_id),
            beams=FleetFieldKnown(beam_id),
            launchers=FleetFieldKnown(launcher_id),
        ),
        events=[_scoreboard_class_event("warship")],
    )


def _viewpoint_ship(*, ship_id: int, ownerid: int = PLAYER_ID, hullid: int = 24) -> Ship:
    return Ship(
        id=ship_id,
        friendlycode="aaa",
        name=f"S{ship_id}",
        warp=0,
        x=0,
        y=0,
        beams=0,
        bays=0,
        torps=0,
        mission=0,
        mission1target=0,
        mission2target=0,
        enemy=0,
        damage=0,
        crew=0,
        clans=0,
        neutronium=0,
        tritanium=0,
        duranium=0,
        molybdenum=0,
        supplies=0,
        ammo=0,
        megacredits=0,
        transferclans=0,
        transferneutronium=0,
        transferduranium=0,
        transfertritanium=0,
        transfermolybdenum=0,
        transfersupplies=0,
        transferammo=0,
        transfermegacredits=0,
        transfertargetid=0,
        transfertargettype=0,
        targetx=0,
        targety=0,
        mass=100,
        heading=0,
        turn=1,
        turnkilled=0,
        beamid=0,
        engineid=1,
        hullid=hullid,
        ownerid=ownerid,
        torpedoid=0,
        experience=0,
        infoturn=1,
        podhullid=0,
        podcargo=0,
        goal=0,
        goaltarget=0,
        goaltarget2=0,
    )


_SAME_CLASS_SWAP = TradeMatch(counterparty_player_id=3, warship_delta=0, freighter_delta=0)


def _lattice(observation, trades: tuple[TradeMatch, ...] = ()) -> RowLattice:
    row = public_scoreboard_row_from_observation(observation)
    budget = transfer_budget_for_row(row, settings=None, is_after_ship_limit=False)
    return row_lattice(row, budget, trades=trades)


def _pin(
    observation,
    records: tuple[FleetShipRecord, ...],
    this_turn_ships: tuple[Ship, ...] = (),
    *,
    hulls_by_id,
    trades: tuple[TradeMatch, ...] = (),
) -> tuple[DeparturePin, ...]:
    return departure_pin(
        _lattice(observation, trades),
        _ledger(*records),
        this_turn_ships,
        hulls_by_id=hulls_by_id,
    )


def test_rst_known_single_remainder_is_exact_set_pin(synthetic_catalog_context):
    record, _ = _known_warship_record(synthetic_catalog_context)
    assert record_has_known_spec(record) is True
    pins = _pin(
        _observation(warship_delta=-1, military_delta_2x=-40),
        (record,),
        hulls_by_id=synthetic_catalog_context["hulls_by_id"],
    )
    assert pins == (
        DeparturePin(kind="exact_set", ship_class="warship", record_ids=(record.record_id,)),
    )


def test_still_owned_known_ship_id_is_alibied(synthetic_catalog_context):
    kept = _known_spec_warship(record_id="kept", ship_id=20)
    seen = _known_spec_warship(record_id="seen", ship_id=10)
    pins = _pin(
        _observation(warship_delta=-1, military_delta_2x=-40),
        (seen, kept),
        (_viewpoint_ship(ship_id=10),),
        hulls_by_id=synthetic_catalog_context["hulls_by_id"],
    )
    assert pins == (DeparturePin(kind="exact_set", ship_class="warship", record_ids=("kept",)),)


def test_two_remaining_mixed_hulls_with_drop_two_are_exact_set_pin(synthetic_catalog_context):
    serpent = _known_spec_warship(record_id="serpent", hull_id=24)
    carrier = _known_spec_warship(record_id="carrier", hull_id=71, beam_id=0)
    pins = _pin(
        _observation(warship_delta=-2, military_delta_2x=-80),
        (serpent, carrier),
        hulls_by_id=synthetic_catalog_context["hulls_by_id"],
    )
    assert pins == (
        DeparturePin(
            kind="exact_set",
            ship_class="warship",
            record_ids=("serpent", "carrier"),
        ),
    )


def test_ten_identical_known_diamond_flames_drop_one_is_spec_only_pin(
    synthetic_catalog_context,
):
    records = tuple(
        _known_spec_warship(
            record_id=f"flame-{index}",
            hull_id=DIAMOND_FLAME_HULL_ID,
            ship_id=100 + index,
        )
        for index in range(10)
    )
    pins = _pin(
        _observation(warship_delta=-1, military_delta_2x=-40),
        records,
        hulls_by_id=synthetic_catalog_context["hulls_by_id"],
    )
    assert pins == (DeparturePin(kind="spec_only", ship_class="warship", record_ids=()),)


def test_zero_drop_class_is_omitted_not_fail(synthetic_catalog_context):
    record, _ = _known_warship_record(synthetic_catalog_context)
    pins = _pin(
        _observation(warship_delta=0, military_delta_2x=0),
        (record,),
        hulls_by_id=synthetic_catalog_context["hulls_by_id"],
    )
    assert pins == ()


def test_ten_mixed_known_hulls_drop_one_fails(synthetic_catalog_context):
    records = tuple(
        _known_spec_warship(
            record_id=f"mixed-{index}",
            hull_id=24 if index < 5 else 71,
            beam_id=1 if index < 5 else 0,
        )
        for index in range(10)
    )
    pins = _pin(
        _observation(warship_delta=-1, military_delta_2x=-40),
        records,
        hulls_by_id=synthetic_catalog_context["hulls_by_id"],
    )
    assert pins == (DeparturePin(kind="fail", ship_class="warship", record_ids=()),)


def test_known_spec_plus_unique_fill_sibling_fails(synthetic_catalog_context):
    known, _ = _known_warship_record(synthetic_catalog_context)
    pins = _pin(
        _observation(warship_delta=-1, military_delta_2x=-40),
        (known, _singleton_unknown_hull_warship()),
        hulls_by_id=synthetic_catalog_context["hulls_by_id"],
    )
    assert pins == (DeparturePin(kind="fail", ship_class="warship", record_ids=()),)


def test_last_turn_inference_singleton_option_set_is_not_known_spec(
    synthetic_catalog_context,
):
    unique_fill = _singleton_unknown_hull_warship()
    assert record_has_known_spec(unique_fill) is False
    pins = _pin(
        _observation(warship_delta=-1, military_delta_2x=-40),
        (unique_fill,),
        hulls_by_id=synthetic_catalog_context["hulls_by_id"],
    )
    assert pins == (DeparturePin(kind="fail", ship_class="warship", record_ids=()),)


def test_unid_inferred_row_cannot_be_alibied_by_hull_only_sighting(
    synthetic_catalog_context,
):
    inferred = _multi_hull_unknown_warship()
    pins = _pin(
        _observation(warship_delta=-1, military_delta_2x=-40),
        (inferred,),
        (_viewpoint_ship(ship_id=99, hullid=24),),
        hulls_by_id=synthetic_catalog_context["hulls_by_id"],
    )
    assert pins == (DeparturePin(kind="fail", ship_class="warship", record_ids=()),)


def test_unique_option_hull_id_cannot_unique_fill_into_a_pin(synthetic_catalog_context):
    unique_fill = _singleton_unknown_hull_warship()
    assert unique_fill.build_option_sets[0].hull_id == 24
    pins = _pin(
        _observation(warship_delta=-1, military_delta_2x=-40),
        (unique_fill,),
        hulls_by_id=synthetic_catalog_context["hulls_by_id"],
    )
    assert pins == (DeparturePin(kind="fail", ship_class="warship", record_ids=()),)


def test_remainder_sets_carry_each_class_column_drop(synthetic_catalog_context):
    record, _ = _known_warship_record(synthetic_catalog_context)
    remainder_sets = remainder_sets_after_alibi(
        _lattice(_observation(warship_delta=-2, freighter_delta=1, military_delta_2x=-80)),
        _ledger(record),
        (),
        hulls_by_id=synthetic_catalog_context["hulls_by_id"],
    )
    by_class = {item.ship_class: item for item in remainder_sets}
    assert by_class["warship"].drop == 2
    assert by_class["warship"].remainders == (record,)
    assert by_class["freighter"].drop == 0


@pytest.mark.parametrize(
    ("warship_delta", "freighter_delta", "records", "ship_class"),
    [
        (-1, 0, (), "warship"),
        (0, -1, (), "freighter"),
        (-2, 0, (_known_spec_warship(record_id="known"),), "warship"),
        (-2, 0, (_class_only_warship_record(),), "warship"),
        (0, -2, (_class_only_freighter_record(),), "freighter"),
        (0, -1, (_known_spec_warship(record_id="other-class"),), "freighter"),
    ],
    ids=[
        "no warship",
        "no freighter",
        "one known-spec warship for two",
        "one unknown-spec warship for two",
        "one unknown-spec freighter for two",
        "only the other class",
    ],
)
def test_fewer_records_than_the_drop_is_count_short(
    synthetic_catalog_context, warship_delta, freighter_delta, records, ship_class
):
    pins = _pin(
        _observation(warship_delta=warship_delta, freighter_delta=freighter_delta),
        records,
        hulls_by_id=synthetic_catalog_context["hulls_by_id"],
    )
    assert pins == (DeparturePin(kind="count_short", ship_class=ship_class),)


def test_an_alibied_record_does_not_count_toward_the_drop(synthetic_catalog_context):
    pins = _pin(
        _observation(warship_delta=-1, military_delta_2x=-40),
        (_known_spec_warship(record_id="seen", ship_id=10),),
        (_viewpoint_ship(ship_id=10),),
        hulls_by_id=synthetic_catalog_context["hulls_by_id"],
    )
    assert pins == (DeparturePin(kind="count_short", ship_class="warship"),)


def test_enough_unknown_spec_freighters_fail_without_being_count_short(synthetic_catalog_context):
    pins = _pin(
        _observation(warship_delta=0, freighter_delta=-1),
        (_class_only_freighter_record(),),
        hulls_by_id=synthetic_catalog_context["hulls_by_id"],
    )
    assert pins == (DeparturePin(kind="fail", ship_class="freighter"),)


@pytest.mark.parametrize(
    "records",
    [
        (),
        (_known_spec_warship(record_id="seen", ship_id=10),),
        (_class_only_freighter_record(),),
    ],
    ids=["no records", "only an alibied warship", "only a freighter"],
)
def test_a_same_class_swap_without_an_unalibied_warship_is_count_short(
    synthetic_catalog_context, records
):
    pins = _pin(
        _observation(warship_delta=0, military_delta_2x=-40),
        records,
        (_viewpoint_ship(ship_id=10),),
        hulls_by_id=synthetic_catalog_context["hulls_by_id"],
        trades=(_SAME_CLASS_SWAP,),
    )
    assert pins == (DeparturePin(kind="count_short", ship_class="warship"),)


@pytest.mark.parametrize(
    "record",
    [_known_spec_warship(record_id="known"), _class_only_warship_record()],
    ids=["known spec", "unpriced"],
)
def test_a_same_class_swap_with_one_unalibied_warship_has_no_pin(synthetic_catalog_context, record):
    """A swapped-out ship is not identified, so no pin names a record for fleet to retire."""
    pins = _pin(
        _observation(warship_delta=0, military_delta_2x=-40),
        (record,),
        hulls_by_id=synthetic_catalog_context["hulls_by_id"],
        trades=(_SAME_CLASS_SWAP,),
    )
    assert pins == ()
