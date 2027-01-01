"""Union of two coverages, checked cell by cell against the two inputs."""

import random
from itertools import combinations

import pytest
from api.concepts.map_region_coverage import (
    CoverageOrigin,
    CoverageRleRun,
    HybridCoverage,
    MapRegionOverlayDisk,
    MapRegionOverlayPatch,
    aabbs_overlap,
    build_hybrid_coverage,
    decode_patch_coverage,
    patch_aabb,
)
from api.concepts.map_region_union import union_hybrid_coverage
from api.models.space import Nebula

# Cells from MAP_START to MAP_STOP - 1 on both axes, wide enough for every input here.
MAP_START = -40
MAP_STOP = 160
EMPTY = HybridCoverage(disks=(), patches=())


def _covered_cells(coverage: HybridCoverage) -> set[tuple[int, int]]:
    """Every covered cell, by the rule written out one cell at a time."""
    covered: set[tuple[int, int]] = set()
    in_patch: set[tuple[int, int]] = set()
    for patch in coverage.patches:
        for row, row_cells in enumerate(decode_patch_coverage(patch).tolist()):
            for column, is_covered in enumerate(row_cells):
                cell = (patch.origin_x + column, patch.origin_y + row)
                in_patch.add(cell)
                if is_covered:
                    covered.add(cell)
    for disk in coverage.disks:
        for x in range(MAP_START, MAP_STOP):
            for y in range(MAP_START, MAP_STOP):
                is_in_disk = (x - disk.x) ** 2 + (y - disk.y) ** 2 <= disk.radius**2
                if is_in_disk and (x, y) not in in_patch:
                    covered.add((x, y))
    return covered


def _disk(x: int, y: int, radius: float) -> MapRegionOverlayDisk:
    return MapRegionOverlayDisk(x=x, y=y, radius=radius)


def _uniform_patch(
    x: int, y: int, width: int, height: int, *, covered: bool
) -> MapRegionOverlayPatch:
    return MapRegionOverlayPatch(
        origin_x=x,
        origin_y=y,
        width=width,
        height=height,
        coverage_rle=(CoverageRleRun(length=width * height, covered=covered),),
    )


def _random_coverage(rng: random.Random) -> HybridCoverage:
    """Scans from random origins; each call has its own nebulae, as each turn does."""
    return build_hybrid_coverage(
        [
            CoverageOrigin(
                x=rng.randrange(120),
                y=rng.randrange(120),
                base_range=rng.choice((8.0, 20.0, 20.5, 35.0)),
            )
            for _ in range(rng.randrange(2, 7))
        ],
        [
            Nebula(
                id=nebula_id,
                x=rng.randrange(120),
                y=rng.randrange(120),
                radius=rng.randrange(5, 25),
                # Dense enough for V(P) to fall below these short ranges.
                intensity=rng.randrange(100, 900),
            )
            for nebula_id in range(1, rng.randrange(1, 8))
        ],
    )


def _assert_is_union(result: HybridCoverage, *inputs: HybridCoverage) -> None:
    assert _covered_cells(result) == set().union(*map(_covered_cells, inputs))
    for first, second in combinations(result.patches, 2):
        assert not aabbs_overlap(patch_aabb(first), patch_aabb(second))
    assert len(set(result.disks)) == len(result.disks)


@pytest.mark.parametrize("seed", range(25))
def test_union_covers_exactly_the_cells_either_input_covers(seed: int):
    rng = random.Random(seed)
    a, b = _random_coverage(rng), _random_coverage(rng)
    union = union_hybrid_coverage(a, b)
    _assert_is_union(union, a, b)
    _assert_is_union(union_hybrid_coverage(b, a), a, b)
    assert union_hybrid_coverage(a, b) == union
    assert union_hybrid_coverage(union, b) == union


@pytest.mark.parametrize("seed", range(5))
def test_a_chain_of_unions_covers_the_cells_of_every_input(seed: int):
    rng = random.Random(seed)
    turns = [_random_coverage(rng) for _ in range(8)]
    history = EMPTY
    for turn in turns:
        history = union_hybrid_coverage(history, turn)
    _assert_is_union(history, *turns)


def test_union_with_an_empty_side_keeps_the_other():
    coverage = HybridCoverage(
        disks=(_disk(0, 0, 10.0), _disk(30, 0, 10.0)),
        patches=(_uniform_patch(5, -5, 6, 6, covered=False),),
    )
    assert union_hybrid_coverage(coverage, EMPTY) == coverage
    assert union_hybrid_coverage(EMPTY, coverage) == coverage
    assert union_hybrid_coverage(EMPTY, EMPTY) == EMPTY


def test_a_disk_counts_inside_the_patch_of_the_other_side_only():
    disk = _disk(0, 0, 10.0)
    fogged = HybridCoverage(disks=(disk,), patches=(_uniform_patch(5, -5, 11, 11, covered=False),))
    clear = HybridCoverage(disks=(_disk(12, 0, 4.0),), patches=())
    union = union_hybrid_coverage(fogged, clear)
    _assert_is_union(union, fogged, clear)
    cells = _covered_cells(union)
    assert (12, 0) in cells
    assert (6, 0) not in cells


def test_merged_boxes_hold_patches_of_both_sides_and_the_gap_between_them():
    # The patch of b bridges both patches of a, and the merged box has corners in none.
    a = HybridCoverage(
        disks=(_disk(15, 0, 12.0),),
        patches=(
            _uniform_patch(0, 0, 10, 10, covered=False),
            _uniform_patch(20, 0, 10, 10, covered=True),
        ),
    )
    b = HybridCoverage(
        disks=(_disk(15, 12, 9.0),),
        patches=(_uniform_patch(8, 8, 14, 10, covered=False),),
    )
    union = union_hybrid_coverage(a, b)
    _assert_is_union(union, a, b)
    assert [patch_aabb(patch) for patch in union.patches] == [(0, 0, 29, 17)]


def test_a_disk_is_kept_when_only_a_patch_covers_the_rest_of_it():
    patched = HybridCoverage(
        disks=(_disk(0, 0, 10.0),),
        patches=(_uniform_patch(5, -20, 30, 41, covered=True),),
    )
    other = HybridCoverage(disks=(_disk(4, 0, 10.0),), patches=())
    union = union_hybrid_coverage(patched, other)
    _assert_is_union(union, patched, other)
    assert union.disks == (_disk(0, 0, 10.0), _disk(4, 0, 10.0))


def test_a_disk_over_the_map_edge_keeps_its_cells_outside_the_map():
    inside = HybridCoverage(disks=(_disk(5, 5, 12.0),), patches=())
    over_edge = HybridCoverage(disks=(_disk(0, 5, 12.0),), patches=())
    union = union_hybrid_coverage(inside, over_edge)
    _assert_is_union(union, inside, over_edge)
    assert (-12, 5) in _covered_cells(union)


def test_a_disk_covered_by_several_others_is_dropped():
    around = HybridCoverage(
        disks=tuple(_disk(x, y, 10.0) for x in (-6, 6) for y in (-6, 6)), patches=()
    )
    middle = HybridCoverage(disks=(_disk(0, 0, 10.0),), patches=())
    assert union_hybrid_coverage(around, middle) == around


def test_a_disk_is_kept_when_only_an_inner_cell_is_uncovered():
    # A ring of small disks covers every edge cell of the middle disk but not its center.
    center = _disk(0, 0, 10.0)
    ring = HybridCoverage(
        disks=tuple(
            _disk(x, y, 6.0)
            for x, y in ((9, 0), (7, 7), (0, 9), (-7, 7), (-9, 0), (-7, -7), (0, -9), (7, -7))
        ),
        patches=(),
    )
    middle = HybridCoverage(disks=(center,), patches=())
    union = union_hybrid_coverage(ring, middle)
    _assert_is_union(union, ring, middle)
    assert union.disks == (*ring.disks, center)


def test_repeated_unions_add_no_disk_where_the_area_is_covered():
    rng = random.Random(7)
    area = HybridCoverage(
        disks=tuple(_disk(x, y, 10.0) for x in range(-10, 41, 10) for y in range(-10, 41, 10)),
        patches=(),
    )
    history = area
    for _ in range(100):
        turn = HybridCoverage(
            disks=tuple(_disk(rng.randrange(31), rng.randrange(31), 10.0) for _ in range(4)),
            patches=(),
        )
        history = union_hybrid_coverage(history, turn)
    assert history == area
