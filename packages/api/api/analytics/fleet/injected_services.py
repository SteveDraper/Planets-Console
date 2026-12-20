"""Fleet compute service bundle and the none-returning context lookup.

Ledger readers import this module. It does not import held solutions, so
resolving services does not load the scores package.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from api.analytics.export_context import AnalyticQueryContext, export_service_for
from api.analytics.fleet.constants import ANALYTIC_ID
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.compute.scope_node_view import ScopeNodeViews
from api.concepts.ship_id_holds import OpeningStarterEvidenceLookup, ShipIdCensusLookup
from api.models.game import TurnInfo

if TYPE_CHECKING:
    from api.analytics.fleet.held_solutions import FleetInferenceMaterialization


@dataclass(frozen=True)
class FleetComputeServices:
    """What fleet compute reads beyond its job wire for one game and perspective.

    ``load_turn``, ``ship_id_census`` and ``opening_starter_evidence`` are the stored-turn
    reads bound to the game and perspective; together they satisfy ``FleetTurnReads``.
    ``scope_views`` answers point-in-time questions about orchestrator nodes
    (for example, whether a later fleet scope is a pending on-walk hop).
    """

    persistence: FleetSnapshotPersistenceService
    game_id: int
    perspective: int
    load_turn: Callable[[int], TurnInfo | None]
    scope_views: ScopeNodeViews
    ship_id_census: ShipIdCensusLookup
    opening_starter_evidence: OpeningStarterEvidenceLookup
    inference_materialization: FleetInferenceMaterialization | None = None


def lookup_fleet_compute_services(ctx: AnalyticQueryContext) -> FleetComputeServices | None:
    """Return fleet compute services when this query context has them."""
    return export_service_for(ctx, ANALYTIC_ID, FleetComputeServices)


def resolve_fleet_services(exports: AnalyticQueryContext) -> FleetComputeServices:
    """Return fleet compute services, or raise when the context has none."""
    services = lookup_fleet_compute_services(exports)
    if services is not None:
        return services

    injected = exports.export_services.get(ANALYTIC_ID)
    if injected is None:
        raise RuntimeError(
            f"Fleet requires {ANALYTIC_ID!r} in ctx.export_services; "
            "inject FleetComputeServices via TurnAnalyticService or test helpers."
        )
    raise RuntimeError(
        f"Fleet export_services[{ANALYTIC_ID!r}] must be FleetComputeServices, "
        f"got {type(injected).__name__}."
    )
