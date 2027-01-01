"""Coverage and homeworld sampling match recorded reference output cell for cell."""

from __future__ import annotations

import json
from dataclasses import replace
from itertools import compress
from pathlib import Path

import pytest
from api.analytics.homeworld_locator.cluster_fow_credit import (
    cluster_band_fow_credit,
    observed_area_fraction,
)
from api.analytics.homeworld_locator.sector_overlays import (
    closest_unobserved_band_point,
    unobserved_band_sample_points,
)
from api.concepts.homeworld_layout import MAP_SHAPE_RECTANGULAR, MAP_SHAPE_ROUND
from api.concepts.map_region_coverage import (
    CoverageOrigin,
    build_hybrid_coverage,
    cells_covered,
    decode_patch_coverage,
    iter_annulus_polar_sample_points,
)
from api.models.game import TurnInfo
from api.models.planet import Planet
from api.models.space import Nebula
from api.serialization.turn import turn_info_from_json

_RECORDED = json.loads(
    (Path(__file__).parent / "fixtures/map_region_coverage/recorded_coverage.json").read_text(
        encoding="utf-8"
    )
)
_SAMPLE_TURN = Path(__file__).parent.parent / "api/storage/assets/turn_sample.json"
_MAP_SHAPES = {"round": MAP_SHAPE_ROUND, "rectangular": MAP_SHAPE_RECTANGULAR}


@pytest.fixture(scope="module")
def sample_turn() -> TurnInfo:
    raw = json.loads(_SAMPLE_TURN.read_text(encoding="utf-8"))
    return turn_info_from_json(raw, settings_defaults=raw["settings"])


def _origins(case: dict) -> list[CoverageOrigin]:
    return [
        CoverageOrigin(x=x, y=y, base_range=base_range, has_nebula_scanner=has_scanner)
        for x, y, base_range, has_scanner in case["origins"]
    ]


def _nebulas(case: dict) -> list[Nebula]:
    return [
        Nebula(id=nebula_id, x=x, y=y, radius=radius, intensity=intensity)
        for nebula_id, x, y, radius, intensity in case["nebulas"]
    ]


def _planet(turn: TurnInfo, planet_id: int, x: int, y: int) -> Planet:
    return replace(turn.planets[0], id=planet_id, x=x, y=y, debrisdisk=0)


def _expand_runs(runs: list[int]) -> list[bool]:
    """Expand ``[first_value, length, length, ...]`` alternating runs."""
    covered = bool(runs[0])
    cells: list[bool] = []
    for length in runs[1:]:
        cells.extend([covered] * length)
        covered = not covered
    return cells


@pytest.mark.parametrize("case", _RECORDED["patches"], ids=lambda case: case["name"])
def test_patches_match_recording(case: dict):
    patches = build_hybrid_coverage(_origins(case), _nebulas(case)).patches
    assert [[p.origin_x, p.origin_y, p.width, p.height] for p in patches] == [
        expected["aabb"] for expected in case["expected"]
    ]
    for patch, expected in zip(patches, case["expected"], strict=True):
        assert decode_patch_coverage(patch).ravel().tolist() == _expand_runs(expected["runs"])


def test_fractional_points_match_recording():
    case = _RECORDED["points"]
    xs, ys = zip(*case["points"], strict=True)
    covered = cells_covered(xs, ys, _origins(case), _nebulas(case))
    assert covered.tolist() == _expand_runs(case["expected"])


@pytest.mark.parametrize("case", _RECORDED["observedArea"])
def test_observed_area_fraction_matches_recording(case: dict, sample_turn: TurnInfo):
    fraction = observed_area_fraction(
        planets=[
            _planet(sample_turn, planet_id, x, y)
            for planet_id, (x, y) in enumerate(case["planets"], start=1)
        ],
        settings=replace(
            sample_turn.settings,
            mapshape=_MAP_SHAPES[case["mapShape"]],
            mapwidth=case["mapWidth"],
            mapheight=case["mapHeight"],
        ),
        origins=_origins(case),
        nebulas=_nebulas(case),
        map_center=tuple(case["mapCenter"]),
    )
    assert fraction == pytest.approx(case["expected"], rel=1e-12)


@pytest.mark.parametrize("case", _RECORDED["annulus"])
def test_unobserved_annulus_areas_match_recording(case: dict, sample_turn: TurnInfo):
    # Unit density makes the credit equal the unobserved area of each band.
    credit = cluster_band_fow_credit(
        _planet(sample_turn, 1, *case["candidate"]),
        density_per_ly2=1.0,
        origins=_origins(case),
        nebulas=_nebulas(case),
    )
    assert [credit.very_close, credit.close_band] == pytest.approx(case["expected"], rel=1e-12)


@pytest.mark.parametrize("case", _RECORDED["bands"])
def test_sector_band_sampling_matches_recording(case: dict):
    band = {
        "center": tuple(case["center"]),
        "angle_start": case["angleStart"],
        "angle_end": case["angleEnd"],
        "r_inner": case["rInner"],
        "r_outer": case["rOuter"],
    }
    coverage = {"origins": _origins(case), "nebulas": _nebulas(case)}
    is_unobserved = [not covered for covered in _expand_runs(case["expectedCovered"])]
    assert unobserved_band_sample_points(**band, **coverage) == tuple(
        compress(iter_annulus_polar_sample_points(**band), is_unobserved)
    )

    closest = closest_unobserved_band_point(**band, **coverage)
    if case["expectedClosest"] is None:
        assert closest is None
    else:
        assert closest == pytest.approx(case["expectedClosest"], rel=1e-12)
