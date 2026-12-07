"""Resolve the fleet compute services injected into a compute context."""

from __future__ import annotations

from api.analytics.compute_context import AnalyticComputeContext
from api.analytics.fleet.injected_services import (
    FleetComputeServices,
    resolve_fleet_services,
)


def resolve_fleet_compute_services(ctx: AnalyticComputeContext) -> FleetComputeServices:
    return resolve_fleet_services(ctx.exports)
