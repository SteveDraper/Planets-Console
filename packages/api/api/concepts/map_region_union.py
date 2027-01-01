"""Union of two hybrid map-region coverages.

Inside one of its patch boxes, a coverage is exactly what that patch says: its
disks do not count there. Outside all its boxes, its disks count. The union
covers a cell when either input covers it, and obeys the same rule itself.

- **Patches.** The patch boxes of both inputs are merged until disjoint. Each
  merged box is redrawn as the OR of both inputs, so a disk of one input still
  counts inside a box that only the other input has.
- **Disks.** The first input's disks are kept. A disk of the second input is
  kept unless the disks kept so far cover every integer cell in it. Patches are
  ignored in that test: it may keep a disk that only matters inside a patch, but
  it never drops one that is needed outside.

Every added disk covers at least one new cell, so repeated unions stop growing
once an area is covered.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence

import numpy as np
from numpy.typing import NDArray

from api.concepts.map_region_coverage import (
    CellAabb,
    CoverageOrigin,
    HybridCoverage,
    MapRegionOverlayDisk,
    aabb_cells,
    aabbs_overlap,
    cells_covered,
    decode_patch_coverage,
    encode_patch,
    merge_until_disjoint,
    patch_aabb,
)

# Cell offsets (dx, dy) from a disk center.
CellOffsets = tuple[NDArray[np.int_], NDArray[np.int_]]


def union_hybrid_coverage(a: HybridCoverage, b: HybridCoverage) -> HybridCoverage:
    """Coverage of every cell that ``a`` or ``b`` covers.

    In a chain of unions, pass the running union as ``a``: only the disks of
    ``b`` are tested against the disks already kept.
    """
    boxes = merge_until_disjoint([patch_aabb(patch) for patch in (*a.patches, *b.patches)])
    return HybridCoverage(
        disks=_union_disks(a.disks, b.disks),
        patches=tuple(encode_patch(box, _draw(a, box) | _draw(b, box)) for box in boxes),
    )


def _draw(coverage: HybridCoverage, box: CellAabb) -> NDArray[np.bool_]:
    """Coverage mask of ``box``, which holds each patch it overlaps entirely."""
    xs, ys = aabb_cells(box)
    covered = np.zeros(xs.shape, dtype=np.bool_)
    is_outside_patches = np.ones(xs.shape, dtype=np.bool_)
    for patch in coverage.patches:
        if not aabbs_overlap(patch_aabb(patch), box):
            continue
        row = patch.origin_y - box[1]
        column = patch.origin_x - box[0]
        cells = np.s_[row : row + patch.height, column : column + patch.width]
        covered[cells] = decode_patch_coverage(patch)
        is_outside_patches[cells] = False
    covered[is_outside_patches] = cells_covered(
        xs[is_outside_patches],
        ys[is_outside_patches],
        [CoverageOrigin(x=disk.x, y=disk.y, base_range=disk.radius) for disk in coverage.disks],
        nebulas=(),
    )
    return covered


def _union_disks(
    a: Iterable[MapRegionOverlayDisk],
    b: Iterable[MapRegionOverlayDisk],
) -> tuple[MapRegionOverlayDisk, ...]:
    # A dict keeps insertion order and finds exact duplicates without a cell test.
    kept = dict.fromkeys(a)
    offsets_by_radius: dict[float, tuple[CellOffsets, CellOffsets]] = {}
    for disk in b:
        if disk in kept:
            continue
        if disk.radius not in offsets_by_radius:
            offsets_by_radius[disk.radius] = _edge_and_inner_offsets(disk.radius)
        edge, inner = offsets_by_radius[disk.radius]
        nearby = _overlapping_disks_nearest_first(disk, kept)
        # Most disks that add coverage fail on the few edge cells.
        if not (_do_disks_cover(nearby, disk, edge) and _do_disks_cover(nearby, disk, inner)):
            kept[disk] = None
    return tuple(kept)


def _edge_and_inner_offsets(radius: float) -> tuple[CellOffsets, CellOffsets]:
    """Offsets of a disk's cells: those with a neighbor outside the disk, then the rest."""
    reach = math.floor(radius)
    # One cell of margin gives every disk cell four neighbors in the grid.
    dxs, dys = aabb_cells((-reach - 1, -reach - 1, reach + 1, reach + 1))
    is_in_disk = np.hypot(dxs, dys) <= radius
    is_inner = np.zeros_like(is_in_disk)
    is_inner[1:-1, 1:-1] = (
        is_in_disk[1:-1, 1:-1]
        & is_in_disk[:-2, 1:-1]
        & is_in_disk[2:, 1:-1]
        & is_in_disk[1:-1, :-2]
        & is_in_disk[1:-1, 2:]
    )
    is_edge = is_in_disk & ~is_inner
    return (dxs[is_edge], dys[is_edge]), (dxs[is_inner], dys[is_inner])


def _overlapping_disks_nearest_first(
    disk: MapRegionOverlayDisk,
    others: Iterable[MapRegionOverlayDisk],
) -> list[MapRegionOverlayDisk]:
    """Disks that can share a cell with ``disk``, those reaching furthest into it first."""
    gaps = ((math.hypot(o.x - disk.x, o.y - disk.y) - o.radius, o) for o in others)
    overlapping = [(gap, other) for gap, other in gaps if gap <= disk.radius]
    return [other for _, other in sorted(overlapping, key=lambda pair: pair[0])]


def _do_disks_cover(
    disks: Sequence[MapRegionOverlayDisk],
    disk: MapRegionOverlayDisk,
    offsets: CellOffsets,
) -> bool:
    """Whether ``disks`` together cover every cell at ``offsets`` from the center of ``disk``."""
    dxs, dys = offsets
    for other in disks:
        if not dxs.size:
            break
        is_uncovered = np.hypot(dxs + (disk.x - other.x), dys + (disk.y - other.y)) > other.radius
        dxs, dys = dxs[is_uncovered], dys[is_uncovered]
    return not dxs.size
