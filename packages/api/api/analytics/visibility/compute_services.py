"""Resolve visibility services from an ``AnalyticQueryContext``."""

from __future__ import annotations

from dataclasses import dataclass

from api.analytics.export_context import AnalyticQueryContext, export_service_for
from api.analytics.visibility.constants import ANALYTIC_ID
from api.analytics.visibility.persistence import VisibilityPersistenceService
from api.exceptions import ValidationError


@dataclass(frozen=True)
class VisibilityComputeServices:
    """Injected services for visibility ensure and compute."""

    persistence: VisibilityPersistenceService


def resolve_visibility_services(ctx: AnalyticQueryContext) -> VisibilityComputeServices:
    services = export_service_for(ctx, ANALYTIC_ID, VisibilityComputeServices)
    if services is None:
        raise ValidationError(
            f"Visibility requires VisibilityComputeServices at export_services[{ANALYTIC_ID!r}]"
        )
    return services
