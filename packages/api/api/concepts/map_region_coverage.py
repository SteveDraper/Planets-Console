"""Hybrid map-region coverage: ideal disks plus nebula-local patches.

Core owns coverage truth. The SPA blits disks and patches; it does not
reimplement V(P) modulation. Patch AABBs are a non-overlapping partition and
exclusive blit authority (clip disks against them, then paint each patch once).
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import ArrayLike, NDArray

from api.concepts.stellar_cartography.nebula_visibility import (
    NebulaCenter,
    distance_ly,
    nebula_density_at,
    nebula_visibility_ly,
)

# Inclusive map-cell AABB: (min_x, min_y, max_x, max_y).
CellAabb = tuple[int, int, int, int]

# Nebula Scanner ability: floor effective reach inside nebulae (still capped
# by base_range when base_range < 100).
NEBULA_SCANNER_FLOOR_LY = 100.0

# Shared polar grid for annular-sector / annulus FoW sampling (#35 / #275).
ANNULUS_RADIAL_SAMPLE_STEP_LY = 10.0
ANNULUS_MIN_ANGLE_SAMPLES = 12
ANNULUS_ANGLE_STEP_RAD = math.pi / 36.0


def annulus_angle_span(angle_start: float, angle_end: float) -> float:
    """Positive CCW span from ``angle_start`` to ``angle_end`` (wraps over 2π)."""
    span = angle_end - angle_start
    if span <= 0:
        span += 2.0 * math.pi
    return span


def annulus_polar_sample_counts(
    *,
    angle_start: float,
    angle_end: float,
    r_inner: float,
    r_outer: float,
) -> tuple[float, int, int]:
    """Return ``(span, angle_samples, radial_steps)`` for the shared polar grid."""
    span = annulus_angle_span(angle_start, angle_end)
    angle_samples = max(
        ANNULUS_MIN_ANGLE_SAMPLES,
        int(math.ceil(span / ANNULUS_ANGLE_STEP_RAD)),
    )
    radial_width = max(0.0, r_outer - r_inner)
    radial_steps = max(1, int(math.ceil(radial_width / ANNULUS_RADIAL_SAMPLE_STEP_LY)))
    return span, angle_samples, radial_steps


def iter_annulus_polar_sample_points(
    *,
    center: tuple[float, float],
    angle_start: float,
    angle_end: float,
    r_inner: float,
    r_outer: float,
    closed_angle: bool = True,
    exclude_inner_boundary: bool = False,
) -> Iterator[tuple[float, float]]:
    """Yield polar-grid sample points in an annular sector (or full annulus).

    ``closed_angle=True`` includes both angle endpoints (sector edges).
    ``closed_angle=False`` omits the end angle so a full 2π sweep does not
    double-count the seam. ``exclude_inner_boundary`` skips the exact ``r_inner``
    ring so samples sit in ``(r_inner, r_outer]`` when ``r_inner > 0``.
    """
    if r_outer <= r_inner:
        return
    span, angle_samples, radial_steps = annulus_polar_sample_counts(
        angle_start=angle_start,
        angle_end=angle_end,
        r_inner=r_inner,
        r_outer=r_outer,
    )
    angle_count = angle_samples + 1 if closed_angle else angle_samples
    center_x, center_y = center
    for angle_index in range(angle_count):
        angle = angle_start + span * (angle_index / angle_samples)
        for radial_index in range(radial_steps + 1):
            radius = r_inner + (r_outer - r_inner) * (radial_index / radial_steps)
            if exclude_inner_boundary and r_inner > 0.0 and radius <= r_inner + 1e-9:
                continue
            if radius > r_outer + 1e-9:
                continue
            yield (
                center_x + radius * math.cos(angle),
                center_y + radius * math.sin(angle),
            )


@dataclass(frozen=True)
class CoverageOrigin:
    """Scan origin for hybrid coverage."""

    x: int
    y: int
    base_range: float
    has_nebula_scanner: bool = False


@dataclass(frozen=True)
class MapRegionOverlayDisk:
    """Ideal coverage disk in game ly."""

    x: int
    y: int
    radius: float


@dataclass(frozen=True)
class CoverageRleRun:
    """One run-length segment of a patch coverage mask."""

    length: int
    covered: bool


@dataclass(frozen=True)
class MapRegionOverlayPatch:
    """Nebula-local coverage patch (1 ly cells, row-major RLE)."""

    origin_x: int
    origin_y: int
    width: int
    height: int
    coverage_rle: tuple[CoverageRleRun, ...]


@dataclass(frozen=True)
class HybridCoverage:
    """Disk union where unmodulated, plus patches where nebulae distort."""

    disks: tuple[MapRegionOverlayDisk, ...]
    patches: tuple[MapRegionOverlayPatch, ...]


@dataclass(frozen=True)
class MapRegionOverlayVertex:
    """Map-space point (ly) for a boundary path."""

    x: float
    y: float


@dataclass(frozen=True)
class MapRegionBoundaryLineEdge:
    """Straight segment between consecutive boundary vertices."""

    type: str = "line"


@dataclass(frozen=True)
class MapRegionBoundaryArcEdge:
    """Circular arc between consecutive boundary vertices (map-space clockwise)."""

    center_x: float
    center_y: float
    clockwise: bool
    type: str = "arc"


MapRegionBoundaryEdge = MapRegionBoundaryLineEdge | MapRegionBoundaryArcEdge


@dataclass(frozen=True)
class MapRegionCoverageGeometry:
    """Hybrid coverage footprint: ideal disks plus nebula-local patches."""

    disks: tuple[MapRegionOverlayDisk, ...]
    patches: tuple[MapRegionOverlayPatch, ...]
    type: str = "coverage"


@dataclass(frozen=True)
class MapRegionBoundaryGeometry:
    """Closed path boundary (line/arc edges) with optional envelope disks.

    Vertices/edges may be empty when the overlay carries disks only (no outline).
    """

    vertices: tuple[MapRegionOverlayVertex, ...]
    edges: tuple[MapRegionBoundaryEdge, ...]
    disks: tuple[MapRegionOverlayDisk, ...] = ()
    type: str = "boundary"


MapRegionOverlayGeometry = MapRegionCoverageGeometry | MapRegionBoundaryGeometry


@dataclass(frozen=True)
class MapRegionPossibleOwner:
    """One possible homeworld owner slot with provenance kind tags for map overlays.

    ``provenance_kinds`` is the unique sorted kind set (style / assert gates).
    ``provenance_kind_counts`` is per-kind observation multiplicity when known
    (machine fact for client formatting); omit when the emitter only has unique tags.
    """

    owner_slot: int
    provenance_kinds: tuple[str, ...]
    provenance_kind_counts: tuple[tuple[str, int], ...] | None = None


@dataclass(frozen=True)
class MapRegionOverlay:
    """Analytic-agnostic shaded region overlay for the combined map.

    Geometry is discriminated: ``coverage`` (disks+patches) or ``boundary``
    (ordered vertices + line|arc edges, optional envelope disks). Optional
    annotations are shared domain/machine facts (``is_pinned``, ``status``,
    ``candidate_count``, ownership evidence) -- not UI copy.
    Clients format hover/display strings. Analytics that do not use annotations
    omit them.
    """

    kind: str
    id: str
    fill_color: str
    fill_opacity: float
    geometry: MapRegionOverlayGeometry
    is_pinned: bool | None = None
    status: str | None = None
    candidate_count: int | None = None
    # Ownership-evidence members after overlay projection (ADR 0010).
    possible_owners: tuple[MapRegionPossibleOwner, ...] | None = None
    # Max-strength class for projected possible_owners (weak|strong|asserted).
    ownership_winning_strength: str | None = None
    # Fill hatch id (``solid`` or a hatch name); absent means a plain fill.
    fill_pattern: str | None = None


def _encode_coverage_rle(cells: NDArray[np.bool_]) -> tuple[CoverageRleRun, ...]:
    """Run-length encode a non-empty flat mask."""
    starts = np.concatenate(([0], np.flatnonzero(cells[1:] != cells[:-1]) + 1))
    lengths = np.diff(starts, append=cells.size)
    return tuple(
        CoverageRleRun(length=length, covered=covered)
        for length, covered in zip(lengths.tolist(), cells[starts].tolist(), strict=True)
    )


def _disk_intersects_nebula(origin: CoverageOrigin, nebula: NebulaCenter) -> bool:
    if nebula.radius <= 0 or nebula.id < 0 or origin.base_range <= 0:
        return False
    return distance_ly(origin.x, origin.y, nebula.x, nebula.y) <= (
        origin.base_range + nebula.radius
    )


def _nebula_aabb(nebula: NebulaCenter) -> CellAabb:
    """Inclusive AABB of the nebula disk as integer map cells."""
    r = nebula.radius
    return (
        nebula.x - r,
        nebula.y - r,
        nebula.x + r,
        nebula.y + r,
    )


def _origin_aabb(origin: CoverageOrigin) -> tuple[float, float, float, float]:
    """AABB of the ideal disk; no effective reach extends past it."""
    r = origin.base_range
    return (origin.x - r, origin.y - r, origin.x + r, origin.y + r)


def aabbs_overlap(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> bool:
    return not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1])


def _aabb_union(a: CellAabb, b: CellAabb) -> CellAabb:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def merge_until_disjoint(boxes: Sequence[CellAabb]) -> list[CellAabb]:
    """Merge AABBs until no two results overlap.

    Needed because AABB-union of an overlap connected component can still
    contain a disjoint box that sits in a pocket of the union rectangle.
    """
    out = list(boxes)
    changed = True
    while changed:
        changed = False
        next_out: list[CellAabb] = []
        for box in out:
            for i, existing in enumerate(next_out):
                if aabbs_overlap(box, existing):
                    next_out[i] = _aabb_union(existing, box)
                    changed = True
                    break
            else:
                next_out.append(box)
        out = next_out
    return out


def _merged_patch_aabbs(
    origins: Sequence[CoverageOrigin],
    nebulas: Sequence[NebulaCenter],
) -> list[CellAabb]:
    """Union nebula AABBs that touch at least one coverage disk.

    Returns a non-overlapping partition of covering AABBs (merge until disjoint).
    """
    boxes: list[CellAabb] = []
    for nebula in nebulas:
        if not any(_disk_intersects_nebula(o, nebula) for o in origins):
            continue
        boxes.append(_nebula_aabb(nebula))
    if not boxes:
        return []
    return merge_until_disjoint(boxes)


def cells_covered(
    xs: ArrayLike,
    ys: ArrayLike,
    origins: Sequence[CoverageOrigin],
    nebulas: Sequence[NebulaCenter],
) -> NDArray[np.bool_]:
    """Whether each map point ``(xs[i], ys[i])`` is inside any origin's effective reach.

    Points are rounded to integer map cells (same grid as hybrid patches). An
    origin reaches ``min(base_range, V(P))``; Nebula Scanner raises ``V(P)`` to
    at least ``NEBULA_SCANNER_FLOOR_LY``.
    """
    cell_xs = np.rint(np.asarray(xs, dtype=np.float64))
    cell_ys = np.rint(np.asarray(ys, dtype=np.float64))
    covered = np.zeros(cell_xs.shape, dtype=np.bool_)
    if not covered.size:
        return covered

    bounds = (
        float(cell_xs.min()),
        float(cell_ys.min()),
        float(cell_xs.max()),
        float(cell_ys.max()),
    )
    near_nebulas = [n for n in nebulas if aabbs_overlap(_nebula_aabb(n), bounds)]
    visibility = nebula_visibility_ly(nebula_density_at(near_nebulas, cell_xs, cell_ys))
    scanner_visibility = np.maximum(visibility, NEBULA_SCANNER_FLOOR_LY)
    for origin in origins:
        if origin.base_range <= 0 or not aabbs_overlap(_origin_aabb(origin), bounds):
            continue
        reach = np.minimum(
            origin.base_range,
            scanner_visibility if origin.has_nebula_scanner else visibility,
        )
        covered |= np.hypot(cell_xs - origin.x, cell_ys - origin.y) <= reach
        if covered.all():
            break
    return covered


def aabb_cells(aabb: CellAabb) -> tuple[NDArray[np.int_], NDArray[np.int_]]:
    """Map x and y of every cell in the box, each shaped ``(height, width)``."""
    min_x, min_y, max_x, max_y = aabb
    xs, ys = np.meshgrid(np.arange(min_x, max_x + 1), np.arange(min_y, max_y + 1))
    return xs, ys


def encode_patch(aabb: CellAabb, covered: NDArray[np.bool_]) -> MapRegionOverlayPatch:
    """Patch over ``aabb`` from its ``(height, width)`` coverage mask."""
    height, width = covered.shape
    return MapRegionOverlayPatch(
        origin_x=aabb[0],
        origin_y=aabb[1],
        width=width,
        height=height,
        coverage_rle=_encode_coverage_rle(covered.ravel()),
    )


def build_hybrid_coverage(
    origins: Sequence[CoverageOrigin],
    nebulas: Sequence[NebulaCenter],
) -> HybridCoverage:
    """Build ideal disks plus nebula-local patches for the given origins.

    Disks are one per origin at ``base_range``. Patches cover merged AABBs of
    disk-intersecting nebulas (merge until no two patch AABBs overlap). Inside
    a patch AABB, coverage truth includes ideal reach outside density and
    V(P)-modulated reach where density > 0.
    """
    active_origins = [o for o in origins if o.base_range > 0]
    return HybridCoverage(
        disks=tuple(
            MapRegionOverlayDisk(x=o.x, y=o.y, radius=o.base_range) for o in active_origins
        ),
        patches=tuple(
            encode_patch(aabb, cells_covered(*aabb_cells(aabb), active_origins, nebulas))
            for aabb in _merged_patch_aabbs(active_origins, nebulas)
        ),
    )


def _disks_to_wire(disks: tuple[MapRegionOverlayDisk, ...]) -> list[dict]:
    return [{"x": d.x, "y": d.y, "radius": d.radius} for d in disks]


def _patches_to_wire(patches: tuple[MapRegionOverlayPatch, ...]) -> list[dict]:
    return [
        {
            "originX": p.origin_x,
            "originY": p.origin_y,
            "width": p.width,
            "height": p.height,
            "coverageRle": [
                {"length": run.length, "covered": run.covered} for run in p.coverage_rle
            ],
        }
        for p in patches
    ]


def _boundary_edge_to_wire(edge: MapRegionBoundaryEdge) -> dict:
    if isinstance(edge, MapRegionBoundaryLineEdge):
        return {"type": "line"}
    return {
        "type": "arc",
        "centerX": edge.center_x,
        "centerY": edge.center_y,
        "clockwise": edge.clockwise,
    }


def _geometry_to_wire(geometry: MapRegionOverlayGeometry) -> dict:
    if isinstance(geometry, MapRegionCoverageGeometry):
        return {
            "type": "coverage",
            "disks": _disks_to_wire(geometry.disks),
            "patches": _patches_to_wire(geometry.patches),
        }
    payload: dict = {
        "type": "boundary",
        "vertices": [{"x": v.x, "y": v.y} for v in geometry.vertices],
        "edges": [_boundary_edge_to_wire(e) for e in geometry.edges],
    }
    if geometry.disks:
        payload["disks"] = _disks_to_wire(geometry.disks)
    return payload


def map_region_overlay_to_wire(overlay: MapRegionOverlay) -> dict:
    """Serialize a map region overlay to camelCase JSON for map payloads."""
    wire: dict = {
        "kind": overlay.kind,
        "id": overlay.id,
        "fillColor": overlay.fill_color,
        "fillOpacity": overlay.fill_opacity,
        "geometry": _geometry_to_wire(overlay.geometry),
    }
    if overlay.fill_pattern is not None:
        wire["fillPattern"] = overlay.fill_pattern
    if overlay.is_pinned is not None:
        wire["isPinned"] = overlay.is_pinned
    if overlay.status is not None:
        wire["status"] = overlay.status
    if overlay.candidate_count is not None:
        wire["candidateCount"] = overlay.candidate_count
    if overlay.possible_owners is not None:
        wire["possibleOwners"] = []
        for owner in overlay.possible_owners:
            entry: dict = {
                "ownerSlot": owner.owner_slot,
                "provenanceKinds": list(owner.provenance_kinds),
            }
            if owner.provenance_kind_counts is not None:
                entry["provenanceKindCounts"] = dict(owner.provenance_kind_counts)
            wire["possibleOwners"].append(entry)
    if overlay.ownership_winning_strength is not None:
        wire["ownershipWinningStrength"] = overlay.ownership_winning_strength
    return wire


def hybrid_coverage_to_overlay(
    coverage: HybridCoverage,
    *,
    kind: str,
    overlay_id: str,
    fill_color: str,
    fill_opacity: float,
) -> MapRegionOverlay:
    """Wrap hybrid geometry with style metadata for the wire."""
    return MapRegionOverlay(
        kind=kind,
        id=overlay_id,
        fill_color=fill_color,
        fill_opacity=fill_opacity,
        geometry=MapRegionCoverageGeometry(
            disks=coverage.disks,
            patches=coverage.patches,
        ),
    )


def boundary_to_overlay(
    *,
    kind: str,
    overlay_id: str,
    fill_color: str,
    fill_opacity: float,
    vertices: Sequence[MapRegionOverlayVertex],
    edges: Sequence[MapRegionBoundaryEdge],
    disks: Sequence[MapRegionOverlayDisk] = (),
    is_pinned: bool | None = None,
    status: str | None = None,
    candidate_count: int | None = None,
    possible_owners: Sequence[MapRegionPossibleOwner] | None = None,
    ownership_winning_strength: str | None = None,
    fill_pattern: str | None = None,
) -> MapRegionOverlay:
    """Wrap a closed boundary path (and optional envelope disks) for the wire.

    ``len(edges)`` must equal ``len(vertices)``: edge ``i`` connects vertex
    ``i`` to vertex ``(i + 1) % n`` (closed ring).
    """
    verts = tuple(vertices)
    edge_tuple = tuple(edges)
    if len(verts) < 3:
        raise ValueError("boundary requires at least 3 vertices")
    if len(edge_tuple) != len(verts):
        raise ValueError(
            f"boundary edge count {len(edge_tuple)} must equal vertex count {len(verts)}"
        )
    return MapRegionOverlay(
        kind=kind,
        id=overlay_id,
        fill_color=fill_color,
        fill_opacity=fill_opacity,
        geometry=MapRegionBoundaryGeometry(
            vertices=verts,
            edges=edge_tuple,
            disks=tuple(disks),
        ),
        is_pinned=is_pinned,
        status=status,
        candidate_count=candidate_count,
        possible_owners=None if possible_owners is None else tuple(possible_owners),
        ownership_winning_strength=ownership_winning_strength,
        fill_pattern=fill_pattern,
    )


def disks_to_boundary_overlay(
    *,
    kind: str,
    overlay_id: str,
    fill_color: str,
    fill_opacity: float,
    disks: Sequence[MapRegionOverlayDisk],
    is_pinned: bool | None = None,
    status: str | None = None,
    candidate_count: int | None = None,
    possible_owners: Sequence[MapRegionPossibleOwner] | None = None,
    ownership_winning_strength: str | None = None,
) -> MapRegionOverlay:
    """Boundary overlay that carries envelope disks without a closed path.

    Clients paint stroke-only disks via analytic ``paint.diskStrokes``; an empty
    vertex/edge list means no boundary outline. Requires at least one disk.
    """
    disk_tuple = tuple(disks)
    if not disk_tuple:
        raise ValueError("disks-only boundary requires at least one disk")
    return MapRegionOverlay(
        kind=kind,
        id=overlay_id,
        fill_color=fill_color,
        fill_opacity=fill_opacity,
        geometry=MapRegionBoundaryGeometry(
            vertices=(),
            edges=(),
            disks=disk_tuple,
        ),
        is_pinned=is_pinned,
        status=status,
        candidate_count=candidate_count,
        possible_owners=None if possible_owners is None else tuple(possible_owners),
        ownership_winning_strength=ownership_winning_strength,
    )


def patch_aabb(patch: MapRegionOverlayPatch) -> CellAabb:
    return (
        patch.origin_x,
        patch.origin_y,
        patch.origin_x + patch.width - 1,
        patch.origin_y + patch.height - 1,
    )


def decode_patch_coverage(patch: MapRegionOverlayPatch) -> NDArray[np.bool_]:
    """Expand RLE to a ``(height, width)`` boolean mask."""
    cells = np.repeat(
        [run.covered for run in patch.coverage_rle],
        [run.length for run in patch.coverage_rle],
    )
    return cells.reshape(patch.height, patch.width)


def patch_cell_covered(patch: MapRegionOverlayPatch, x: int, y: int) -> bool | None:
    """Return coverage at ``(x, y)`` if inside the patch AABB, else ``None``."""
    if x < patch.origin_x or y < patch.origin_y:
        return None
    col = x - patch.origin_x
    row = y - patch.origin_y
    if col >= patch.width or row >= patch.height:
        return None
    return bool(decode_patch_coverage(patch)[row, col])
