"""Styled map overlays for visibility coverage."""

from __future__ import annotations

from api.analytics.visibility.constants import DEFAULT_FILL_OPACITY
from api.analytics.visibility.types import SavedCoverageType, TurnCoverage
from api.concepts.map_region_coverage import MapRegionOverlay, hybrid_coverage_to_overlay
from api.concepts.visibility_coverage import VISIBILITY_REGION_SPECS


def build_visibility_overlays(
    coverage_type: SavedCoverageType, turn_coverage: TurnCoverage
) -> list[MapRegionOverlay]:
    """Return one styled overlay per kind that covers anything, in paint order."""
    overlays: list[MapRegionOverlay] = []
    for spec in VISIBILITY_REGION_SPECS:
        if spec.kind not in coverage_type.region_kinds:
            continue
        coverage = turn_coverage.coverages[spec.kind]
        if not coverage.disks and not coverage.patches:
            continue
        overlay_kind = f"{spec.kind}{coverage_type.overlay_kind_suffix}"
        overlays.append(
            hybrid_coverage_to_overlay(
                coverage,
                kind=overlay_kind,
                overlay_id=f"visibility-{overlay_kind}",
                fill_color=spec.fill_color,
                fill_opacity=DEFAULT_FILL_OPACITY,
            )
        )
    return overlays
