"""Visibility coverage calculation and map handler."""

from __future__ import annotations

from api.analytics.compute_context import AnalyticComputeContext
from api.analytics.visibility.constants import ANALYTIC_ID
from api.analytics.visibility.overlays import build_visibility_overlays
from api.analytics.visibility.types import TurnCoverage
from api.concepts.map_region_coverage import build_hybrid_coverage, map_region_overlay_to_wire
from api.concepts.visibility_coverage import VISIBILITY_REGION_SPECS, visibility_owner_ids
from api.models.game import TurnInfo


def build_turn_coverage(turn: TurnInfo) -> TurnCoverage:
    """Calculate the coverage of every visibility region kind for one turn."""
    owner_ids = visibility_owner_ids(turn.player.id, turn.relations)
    return TurnCoverage(
        turn=turn.settings.turn,
        coverages={
            spec.kind: build_hybrid_coverage(
                spec.origins(turn, owner_ids),
                turn.nebulas if spec.is_nebula_modulated else (),
            )
            for spec in VISIBILITY_REGION_SPECS
        },
    )


def compute_visibility_map(ctx: AnalyticComputeContext) -> dict:
    """Return hybrid ``regionOverlays`` for every visibility region kind."""
    overlays = build_visibility_overlays(build_turn_coverage(ctx.turn))
    return {
        "analyticId": ANALYTIC_ID,
        "regionOverlays": [map_region_overlay_to_wire(overlay) for overlay in overlays],
        "nodes": [],
        "edges": [],
    }
