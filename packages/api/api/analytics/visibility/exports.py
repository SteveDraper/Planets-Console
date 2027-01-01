"""Export catalogs of visibility and its history: counts per region kind, no geometry."""

from __future__ import annotations

from functools import partial
from typing import Any

from api.analytics.export_context import AnalyticQueryContext
from api.analytics.export_types import EnsureDependency, ExportScope
from api.analytics.exports.catalog import AnalyticExportCatalog
from api.analytics.exports.meta_wire import build_export_meta_branch
from api.analytics.visibility.compute_services import resolve_visibility_services
from api.analytics.visibility.constants import ANALYTIC_ID, HISTORY_ANALYTIC_ID
from api.analytics.visibility.types import (
    CUMULATIVE_COVERAGE,
    SINGLE_TURN_COVERAGE,
    SavedCoverageType,
)

EXPORT_VALUE_SCHEMA: dict[str, Any] = {
    "type": "object",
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


HISTORY_ENSURE_DEPENDENCIES: tuple[EnsureDependency, ...] = (
    EnsureDependency(analytic_id=ANALYTIC_ID),
    EnsureDependency(analytic_id=HISTORY_ANALYTIC_ID, turn_delta=-1),
)


def is_visibility_export_persisted(
    coverage_type: SavedCoverageType, ctx: AnalyticQueryContext, scope: ExportScope
) -> bool:
    return resolve_visibility_services(ctx).persistence.has_current_coverage(
        coverage_type, scope.game_id, scope.perspective, scope.turn
    )


def ensure_visibility_export(
    coverage_type: SavedCoverageType, ctx: AnalyticQueryContext, scope: ExportScope
) -> bool:
    """Save the scope's coverage through the orchestrator unless it is already saved."""
    if is_visibility_export_persisted(coverage_type, ctx, scope):
        return True

    from api.compute.export_ensure import ensure_export_scope_via_orchestrator

    satisfied = ensure_export_scope_via_orchestrator(ctx, coverage_type.analytic_id, scope)
    ctx.invalidate_export_scope_cache(coverage_type.analytic_id, scope)
    return satisfied


def materialize_visibility_export_tree(
    coverage_type: SavedCoverageType, ctx: AnalyticQueryContext, scope: ExportScope
) -> dict[str, Any]:
    turn_coverage = resolve_visibility_services(ctx).persistence.get_coverage(
        coverage_type, scope.game_id, scope.perspective, scope.turn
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


def _export_catalog(
    coverage_type: SavedCoverageType,
    *,
    description: str,
    ensure_dependencies: tuple[EnsureDependency, ...] = (),
) -> AnalyticExportCatalog:
    return AnalyticExportCatalog(
        analytic_id=coverage_type.analytic_id,
        value_schema={**EXPORT_VALUE_SCHEMA, "description": description},
        ensure_dependencies=ensure_dependencies,
        ensure_export=partial(ensure_visibility_export, coverage_type),
        materialize_export_tree=partial(materialize_visibility_export_tree, coverage_type),
        is_persisted=partial(is_visibility_export_persisted, coverage_type),
    )


EXPORT_CATALOG = _export_catalog(
    SINGLE_TURN_COVERAGE,
    description="How much visibility coverage geometry is saved for the turn, per region kind.",
)

HISTORY_EXPORT_CATALOG = _export_catalog(
    CUMULATIVE_COVERAGE,
    description=(
        "How much geometry is saved for the cumulative visibility coverage of every turn "
        "through this one, per region kind."
    ),
    ensure_dependencies=HISTORY_ENSURE_DEPENDENCIES,
)
