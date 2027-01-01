"""Visibility coverage calculation and map handler."""

from __future__ import annotations

from api.analytics.compute_context import AnalyticComputeContext
from api.analytics.visibility.compute_services import resolve_visibility_services
from api.analytics.visibility.constants import ANALYTIC_ID
from api.analytics.visibility.overlays import build_visibility_overlays
from api.analytics.visibility.types import TurnCoverage
from api.concepts.map_region_coverage import build_hybrid_coverage, map_region_overlay_to_wire
from api.concepts.visibility_coverage import (
    VISIBILITY_REGION_SPECS,
    available_region_kinds,
    visibility_owner_ids,
)
from api.models.game import TurnInfo


def build_turn_coverage(turn: TurnInfo, turn_number: int) -> TurnCoverage:
    """Calculate the coverage of every visibility region kind for stored turn ``turn_number``.

    A kind that is not available in the turn's game covers nothing.
    """
    owner_ids = visibility_owner_ids(turn.player.id, turn.relations)
    return TurnCoverage(
        turn=turn_number,
        coverages={
            spec.kind: build_hybrid_coverage(
                spec.origins(turn, owner_ids) if spec.is_available(turn.settings) else (),
                turn.nebulas if spec.is_nebula_modulated else (),
            )
            for spec in VISIBILITY_REGION_SPECS
        },
    )


def compute_visibility_map(ctx: AnalyticComputeContext) -> dict:
    """Return hybrid ``regionOverlays`` from the turn's saved coverage.

    ``availableRegionKinds`` lists the kinds that mean anything in this game,
    including those that cover nothing this turn.

    Raises ``VisibilityCoverageMissingError`` when the coverage is not saved.
    """
    scope = ctx.exports
    turn_coverage = resolve_visibility_services(scope).persistence.get_coverage(
        scope.game_id, scope.perspective, scope.ambient_turn
    )
    return {
        "analyticId": ANALYTIC_ID,
        "regionOverlays": [
            map_region_overlay_to_wire(overlay)
            for overlay in build_visibility_overlays(turn_coverage)
        ],
        "availableRegionKinds": [kind.value for kind in available_region_kinds(ctx.turn.settings)],
        "nodes": [],
        "edges": [],
    }
