"""JSON codec for saved visibility coverage.

A document holds the algorithm version, the host turn, and geometry per region
kind. Patch runs alternate between covered and uncovered cells, so they are
saved as the first run's value and the run lengths.
"""

from __future__ import annotations

from api.analytics.visibility.constants import COVERAGE_ALGORITHM_VERSION
from api.analytics.visibility.types import SavedCoverageType, TurnCoverage
from api.concepts.map_region_coverage import (
    CoverageRleRun,
    HybridCoverage,
    MapRegionOverlayDisk,
    MapRegionOverlayPatch,
)
from api.exceptions import ValidationError

COVERAGE_VERSION_FIELD = "algorithmVersion"


def is_current_coverage_version(version: object) -> bool:
    """Whether a stored version field names the coverage rules this code applies."""
    return version == COVERAGE_ALGORITHM_VERSION


def turn_coverage_to_json(turn_coverage: TurnCoverage) -> dict[str, object]:
    return {
        COVERAGE_VERSION_FIELD: COVERAGE_ALGORITHM_VERSION,
        "turn": turn_coverage.turn,
        "coverages": {
            kind.value: _hybrid_coverage_to_json(coverage)
            for kind, coverage in turn_coverage.coverages.items()
        },
    }


def turn_coverage_from_json(coverage_type: SavedCoverageType, document: object) -> TurnCoverage:
    """Decode a current-version document of ``coverage_type``.

    Raises ``ValidationError`` when the document is malformed, has another
    version, or does not hold exactly the region kinds of its type.
    """
    fields = _object(document, "document")
    if not is_current_coverage_version(fields.get(COVERAGE_VERSION_FIELD)):
        raise _invalid(f"must have {COVERAGE_VERSION_FIELD} {COVERAGE_ALGORITHM_VERSION}")
    coverages = _object(fields.get("coverages"), "coverages")
    if coverages.keys() != set(coverage_type.region_kinds):
        raise _invalid(
            f"must hold exactly the region kinds of {coverage_type.analytic_id}, "
            f"got {sorted(coverages)}"
        )
    return TurnCoverage(
        turn=_integer(fields.get("turn"), "turn", minimum=1),
        coverages={
            kind: _hybrid_coverage_from_json(coverages[kind]) for kind in coverage_type.region_kinds
        },
    )


def _hybrid_coverage_to_json(coverage: HybridCoverage) -> dict[str, object]:
    return {
        "disks": [{"x": disk.x, "y": disk.y, "radius": disk.radius} for disk in coverage.disks],
        "patches": [
            {
                "originX": patch.origin_x,
                "originY": patch.origin_y,
                "width": patch.width,
                "height": patch.height,
                "isFirstRunCovered": patch.coverage_rle[0].covered,
                "runLengths": [run.length for run in patch.coverage_rle],
            }
            for patch in coverage.patches
        ],
    }


def _hybrid_coverage_from_json(value: object) -> HybridCoverage:
    fields = _object(value, "coverage")
    return HybridCoverage(
        disks=tuple(_disk_from_json(disk) for disk in _array(fields.get("disks"), "disks")),
        patches=tuple(
            _patch_from_json(patch) for patch in _array(fields.get("patches"), "patches")
        ),
    )


def _disk_from_json(value: object) -> MapRegionOverlayDisk:
    fields = _object(value, "disk")
    radius = fields.get("radius")
    if isinstance(radius, bool) or not isinstance(radius, int | float) or radius <= 0:
        raise _invalid("disk radius must be a positive number")
    return MapRegionOverlayDisk(
        x=_integer(fields.get("x"), "disk x"),
        y=_integer(fields.get("y"), "disk y"),
        radius=float(radius),
    )


def _patch_from_json(value: object) -> MapRegionOverlayPatch:
    fields = _object(value, "patch")
    width = _integer(fields.get("width"), "patch width", minimum=1)
    height = _integer(fields.get("height"), "patch height", minimum=1)
    is_first_run_covered = fields.get("isFirstRunCovered")
    if not isinstance(is_first_run_covered, bool):
        raise _invalid("patch isFirstRunCovered must be a boolean")
    run_lengths = [
        _integer(length, "patch run length", minimum=1)
        for length in _array(fields.get("runLengths"), "patch runLengths")
    ]
    if sum(run_lengths) != width * height:
        raise _invalid("patch runLengths must add up to the patch's cells")
    return MapRegionOverlayPatch(
        origin_x=_integer(fields.get("originX"), "patch originX"),
        origin_y=_integer(fields.get("originY"), "patch originY"),
        width=width,
        height=height,
        coverage_rle=tuple(
            CoverageRleRun(length=length, covered=is_first_run_covered == (index % 2 == 0))
            for index, length in enumerate(run_lengths)
        ),
    )


def _object(value: object, name: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise _invalid(f"{name} must be a JSON object")
    return value


def _array(value: object, name: str) -> list[object]:
    if not isinstance(value, list):
        raise _invalid(f"{name} must be a JSON array")
    return value


def _integer(value: object, name: str, *, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _invalid(f"{name} must be an integer")
    if minimum is not None and value < minimum:
        raise _invalid(f"{name} must be at least {minimum}")
    return value


def _invalid(problem: str) -> ValidationError:
    return ValidationError(f"Saved visibility coverage is not valid: {problem}")
