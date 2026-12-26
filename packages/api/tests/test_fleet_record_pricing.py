"""The military values a fleet ship record can have as a warship."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.fleet.types import (
    FleetBuildOptionSet,
    FleetFieldKnown,
    FleetShipRecord,
    FleetShipRecordFields,
)
from api.analytics.military_score_inference.fleet_record_pricing import (
    RecordMilitaryValues,
    record_military_values_2x,
)
from api.concepts.hulls import UNKNOWN_MILITARY_SHIP_SENTINEL_HULL_ID
from api.concepts.ship_build_military import (
    ship_build_military_score_delta_2x,
    warship_fill_values_2x,
)
from api.concepts.turn_component_catalog import hulls_by_id

from tests.fixtures.ship_component_catalog import component_tables

HULL_ID = 24
CARRIER_ID = 44


@pytest.fixture
def tables(sample_turn) -> dict[str, dict]:
    """Hull 24 has 4 beams and 3 launchers; hull 44 has 2 beams and fighter bays."""
    hulls = hulls_by_id(sample_turn)
    return {
        "hulls_by_id": {
            **hulls,
            HULL_ID: replace(hulls[HULL_ID], beams=4, launchers=3, fighterbays=0),
            CARRIER_ID: replace(hulls[CARRIER_ID], beams=2, launchers=0, fighterbays=5),
        },
        **component_tables(sample_turn),
    }


def _record(*option_sets: FleetBuildOptionSet, **fields: int) -> FleetShipRecord:
    return FleetShipRecord(
        record_id="ship",
        fields=FleetShipRecordFields(
            **{name: FleetFieldKnown(value) for name, value in fields.items()}
        ),
        build_option_sets=list(option_sets),
    )


def _fit(**changes) -> FleetBuildOptionSet:
    """A full fit of hull 24: engine 1, two of beam 3 and no launchers."""
    return replace(
        FleetBuildOptionSet(
            hull_id=HULL_ID, engine_id=1, beam_id=3, beam_count=2, launcher_count=0
        ),
        **changes,
    )


def _inferred_fit(**changes) -> FleetBuildOptionSet:
    return _fit(combo_id="combo", **changes)


def _value(tables, fit: FleetBuildOptionSet) -> int:
    return ship_build_military_score_delta_2x(
        tables["hulls_by_id"][fit.hull_id],
        tables["engines_by_id"][fit.engine_id],
        tables["beams_by_id"].get(fit.beam_id),
        tables["torpedos_by_id"].get(fit.torp_id),
        beam_count=fit.beam_count,
        launcher_count=fit.launcher_count,
    )


def _fills(tables, **fixed) -> tuple[int, ...]:
    components = {name: table for name, table in tables.items() if name != "hulls_by_id"}
    return warship_fill_values_2x(tables["hulls_by_id"][HULL_ID], **components, **fixed)


def test_an_observed_full_fit_has_its_one_value(tables):
    record = _record(_fit(), hull=HULL_ID, engine=1, beams=3, launchers=0)
    assert record_military_values_2x(record, **tables) == RecordMilitaryValues(
        values_2x=(_value(tables, _fit()),), is_inferred=False
    )


def test_inferred_full_fits_give_their_distinct_values_ascending(tables):
    dear = _inferred_fit(beam_count=4)
    cheap = _inferred_fit(beam_count=1)
    record = _record(dear, cheap, replace(dear, combo_id="same-value"))
    assert record_military_values_2x(record, **tables) == RecordMilitaryValues(
        values_2x=(_value(tables, cheap), _value(tables, dear)), is_inferred=True
    )


@pytest.mark.parametrize("hull", [{}, {"hull": HULL_ID}], ids=["hull-unknown", "hull-known"])
def test_an_inferred_fit_with_an_empty_mount_keeps_its_value_beside_a_fitted_one(tables, hull):
    no_beams = _inferred_fit(beam_id=None, beam_count=0, torp_id=1, launcher_count=2)
    no_launchers = _inferred_fit()
    values = record_military_values_2x(_record(no_beams, no_launchers, **hull), **tables)
    assert values is not None
    assert set(values.values_2x) == {_value(tables, no_beams), _value(tables, no_launchers)}


def test_fits_of_several_hulls_each_give_a_value(tables):
    carrier = _inferred_fit(hull_id=CARRIER_ID, beam_id=None, beam_count=0)
    values = record_military_values_2x(_record(_inferred_fit(), carrier), **tables)
    assert values is not None
    assert set(values.values_2x) == {_value(tables, _inferred_fit()), _value(tables, carrier)}


def test_a_partial_option_set_adds_nothing_beside_a_full_one(tables):
    record = _record(_fit(), _fit(engine_id=None), hull=HULL_ID)
    values = record_military_values_2x(record, **tables)
    assert values is not None
    assert values.values_2x == (_value(tables, _fit()),)


@pytest.mark.parametrize(
    "unknown",
    [
        {"engine_id": None},
        {"beam_id": None},
        {"beam_id": None, "beam_count": None},
        {"launcher_count": None},
    ],
    ids=["engine", "component-of-a-known-count", "beams", "launchers"],
)
def test_a_partial_fit_of_a_known_hull_gives_the_fills_that_agree(tables, unknown):
    partial = _fit(**unknown)
    values = record_military_values_2x(_record(partial, hull=HULL_ID), **tables)
    assert values is not None
    assert values.is_inferred is False
    assert values.values_2x == _fills(
        tables,
        engine_id=partial.engine_id,
        beam_id=partial.beam_id,
        beam_count=partial.beam_count,
        launcher_count=partial.launcher_count,
    )
    assert len(values.values_2x) > 1


def test_a_known_hull_without_option_sets_gives_every_legal_fill(tables):
    values = record_military_values_2x(_record(hull=HULL_ID), **tables)
    assert values == RecordMilitaryValues(values_2x=_fills(tables), is_inferred=False)


def test_known_fields_limit_the_fills_and_zero_is_a_confirmed_empty_mount(tables):
    record = _record(hull=HULL_ID, engine=1, beams=3, launchers=0)
    values = record_military_values_2x(record, **tables)
    assert values is not None
    assert values.values_2x == _fills(tables, engine_id=1, beam_id=3, launcher_count=0)


@pytest.mark.parametrize(
    ("contradiction", "fields"),
    [
        ({"hull_id": CARRIER_ID}, {}),
        ({"engine_id": 2}, {"engine": 1}),
        ({"beam_id": 1}, {"beams": 3}),
        ({"torp_id": 1, "launcher_count": 2}, {"launchers": 0}),
        ({"beam_id": None, "beam_count": 0, "torp_id": 1, "launcher_count": 2}, {"beams": 3}),
    ],
    ids=["hull", "engine", "beam", "empty-mount", "fitted-mount"],
)
def test_a_contradicting_option_set_is_dropped_first(tables, contradiction, fields):
    contradicting = _inferred_fit(**contradiction)
    beside_an_agreeing_one = record_military_values_2x(
        _record(contradicting, _fit(), hull=HULL_ID, **fields), **tables
    )
    assert beside_an_agreeing_one == RecordMilitaryValues(
        values_2x=(_value(tables, _fit()),), is_inferred=False
    )
    alone = record_military_values_2x(_record(contradicting, hull=HULL_ID, **fields), **tables)
    known_fields_only = record_military_values_2x(_record(hull=HULL_ID, **fields), **tables)
    assert alone == known_fields_only
    assert alone is not None


@pytest.mark.parametrize(
    "option_sets",
    [
        (),
        (FleetBuildOptionSet(hull_id=UNKNOWN_MILITARY_SHIP_SENTINEL_HULL_ID),),
        (_fit(engine_id=None), _fit(engine_id=None, hull_id=CARRIER_ID)),
    ],
    ids=["no-option-set", "unknown-military-ship", "partial-fits-of-two-hulls"],
)
def test_an_unknown_hull_is_unpriced(tables, option_sets):
    assert record_military_values_2x(_record(*option_sets), **tables) is None


def test_a_seen_beam_type_is_never_priced_as_an_empty_mount(tables):
    record = _record(hull=HULL_ID, engine=1, beams=3)
    values = record_military_values_2x(record, **tables)
    assert values is not None
    assert min(values.values_2x) == _value(tables, _fit(beam_count=1))


def test_a_confirmed_unarmed_ship_is_unpriced(tables):
    unarmed = _fit(beam_id=None, beam_count=0)
    record = _record(unarmed, hull=HULL_ID, engine=1, beams=0, launchers=0)
    assert record_military_values_2x(record, **tables) is None
