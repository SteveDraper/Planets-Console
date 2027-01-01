"""Export catalog for the visibility turn analytic: counts per region kind, no geometry."""

from __future__ import annotations

from typing import Any

from api.analytics.export_context import AnalyticQueryContext
from api.analytics.export_types import ExportScope
from api.analytics.exports.catalog import AnalyticExportCatalog
from api.analytics.exports.meta_wire import build_export_meta_branch
from api.analytics.visibility.compute_services import resolve_visibility_services
from api.analytics.visibility.constants import ANALYTIC_ID

EXPORT_VALUE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "How much visibility coverage geometry is saved for the turn, per region kind.",
    "properties": {
        "meta": {
            "type": "object",
            "description": "Export meta branch (host turn).",
            "properties": {
                "hostTurn": {
                    "type": "integer",
                    "description": "Host turn the coverage was calculated for.",
                },
            },
        },
        "regionKinds": {
            "type": "array",
            "description": "One entry per saved region kind, including kinds that cover nothing.",
            "items": {
                "type": "object",
                "description": "Geometry counts of one region kind.",
                "properties": {
                    "kind": {
                        "type": "string",
                        "description": "Region kind, such as ship-scan.",
                    },
                    "diskCount": {
                        "type": "integer",
                        "description": "Number of scan circles.",
                    },
                    "patchCount": {
                        "type": "integer",
                        "description": "Number of rectangular areas where nebulae change coverage.",
                    },
                },
            },
        },
    },
}


def is_visibility_export_persisted(ctx: AnalyticQueryContext, scope: ExportScope) -> bool:
    return resolve_visibility_services(ctx).persistence.has_current_coverage(
        scope.game_id, scope.perspective, scope.turn
    )


def ensure_visibility_export(ctx: AnalyticQueryContext, scope: ExportScope) -> bool:
    """Save the scope's coverage through the orchestrator unless it is already saved."""
    if is_visibility_export_persisted(ctx, scope):
        return True

    from api.compute.export_ensure import ensure_export_scope_via_orchestrator

    satisfied = ensure_export_scope_via_orchestrator(ctx, ANALYTIC_ID, scope)
    ctx.invalidate_export_scope_cache(ANALYTIC_ID, scope)
    return satisfied


def materialize_visibility_export_tree(
    ctx: AnalyticQueryContext, scope: ExportScope
) -> dict[str, Any]:
    turn_coverage = resolve_visibility_services(ctx).persistence.get_coverage(
        scope.game_id, scope.perspective, scope.turn
    )
    return {
        "meta": build_export_meta_branch(host_turn=scope.turn),
        "regionKinds": [
            {
                "kind": kind.value,
                "diskCount": len(coverage.disks),
                "patchCount": len(coverage.patches),
            }
            for kind, coverage in turn_coverage.coverages.items()
        ],
    }


EXPORT_CATALOG = AnalyticExportCatalog(
    analytic_id=ANALYTIC_ID,
    value_schema=EXPORT_VALUE_SCHEMA,
    ensure_export=ensure_visibility_export,
    materialize_export_tree=materialize_visibility_export_tree,
    is_persisted=is_visibility_export_persisted,
)
