"""Military values of every legal warship fill of one hull."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.concepts.ship_build_military import (
    ship_build_counts_as_warship,
    ship_build_military_score_delta_2x,
    warship_construction_envelope_2x,
    warship_fill_values_2x,
)
from api.models.components import Hull

from tests.fixtures.ship_component_catalog import component_tables

HULL_ID = 24


def _hull(sample_turn, **changes) -> Hull:
    hull = next(hull for hull in sample_turn.hulls if hull.id == HULL_ID)
    return replace(hull, **changes)


def _brute_force_values(
    hull,
    tables,
    *,
    engine_ids=None,
    beam_ids=None,
    torp_ids=None,
    beam_counts=None,
    launcher_counts=None,
) -> tuple[int, ...]:
    values = {
        ship_build_military_score_delta_2x(
            hull, engine, beam, torpedo, beam_count=beam_count, launcher_count=launcher_count
        )
        for engine_id, engine in tables["engines_by_id"].items()
        if engine_ids is None or engine_id in engine_ids
        for beam_id, beam in tables["beams_by_id"].items()
        if beam_ids is None or beam_id in beam_ids
        for torp_id, torpedo in tables["torpedos_by_id"].items()
        if torp_ids is None or torp_id in torp_ids
        for beam_count in (range(hull.beams + 1) if beam_counts is None else beam_counts)
        for launcher_count in (
            range(hull.launchers + 1) if launcher_counts is None else launcher_counts
        )
        if ship_build_counts_as_warship(hull, beam_count=beam_count, launcher_count=launcher_count)
    }
    return tuple(sorted(values))


@pytest.mark.parametrize(
    "slots",
    [
        {"beams": 2, "launchers": 0, "fighterbays": 0},
        {"beams": 0, "launchers": 3, "fighterbays": 0},
        {"beams": 4, "launchers": 3, "fighterbays": 0},
        {"beams": 2, "launchers": 0, "fighterbays": 5},
        {"beams": 0, "launchers": 0, "fighterbays": 5},
        {"beams": 4, "launchers": 3, "fighterbays": 0, "engines": 2},
    ],
    ids=["beams", "launchers", "both", "beams-and-bays", "bays", "two-engines"],
)
def test_fills_are_every_legal_warship_fill_and_meet_the_envelope(sample_turn, slots):
    hull = _hull(sample_turn, **slots)
    tables = component_tables(sample_turn)
    values = warship_fill_values_2x(hull, **tables)
    assert values == _brute_force_values(hull, tables)
    assert (values[0], values[-1]) == warship_construction_envelope_2x(
        hulls_by_id={HULL_ID: hull}, buildable_hull_ids=frozenset({HULL_ID}), **tables
    )


@pytest.mark.parametrize(
    ("fixed", "brute_force"),
    [
        ({"engine_id": 1}, {"engine_ids": {1}}),
        ({"beam_id": 3}, {"beam_ids": {3}, "beam_counts": (1, 2, 3, 4)}),
        ({"torp_id": 1}, {"torp_ids": {1}, "launcher_counts": (1, 2, 3)}),
        ({"beam_count": 2}, {"beam_counts": (2,)}),
        ({"beam_count": 0}, {"beam_counts": (0,)}),
        ({"beam_id": 0}, {"beam_counts": (0,)}),
        ({"launcher_count": 0}, {"launcher_counts": (0,)}),
        ({"torp_id": 0}, {"launcher_counts": (0,)}),
        ({"beam_id": 3, "beam_count": 0}, {"beam_counts": (0,)}),
        (
            {"engine_id": 1, "beam_id": 3, "beam_count": 4, "launcher_count": 1},
            {"engine_ids": {1}, "beam_ids": {3}, "beam_counts": (4,), "launcher_counts": (1,)},
        ),
    ],
)
def test_a_fixed_part_limits_the_fills(sample_turn, fixed, brute_force):
    hull = _hull(sample_turn, beams=4, launchers=3)
    tables = component_tables(sample_turn)
    values = warship_fill_values_2x(hull, **tables, **fixed)
    assert values == _brute_force_values(hull, tables, **brute_force)
    assert values


@pytest.mark.parametrize(
    ("slots", "fixed"),
    [
        ({"beams": 0, "launchers": 0, "fighterbays": 0}, {}),
        ({"beams": 2}, {"beam_count": 0, "launcher_count": 0}),
        ({"beams": 2}, {"beam_count": 3}),
        ({"beams": 2}, {"beam_id": 0, "beam_count": 2}),
        ({"beams": 2}, {"engine_id": 999}),
    ],
    ids=["freighter", "unarmed", "more-than-the-slots", "empty-mount-with-count", "unknown-engine"],
)
def test_no_legal_warship_fill_has_no_value(sample_turn, slots, fixed):
    hull = _hull(sample_turn, **slots)
    assert warship_fill_values_2x(hull, **component_tables(sample_turn), **fixed) == ()


def test_an_empty_engine_catalog_has_no_fill(sample_turn):
    tables = component_tables(sample_turn) | {"engines_by_id": {}}
    assert warship_fill_values_2x(_hull(sample_turn), **tables) == ()
