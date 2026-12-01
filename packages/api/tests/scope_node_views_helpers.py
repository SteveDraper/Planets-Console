"""Node views that test-built fleet services query.

``PROCESS_SCOPE_NODE_VIEWS`` resolves the process orchestrator on every query,
as ``TurnAnalyticService`` does in production: a test that walks on the
process orchestrator sees that walk's nodes, and a test with no process
orchestrator sees none.
"""

from __future__ import annotations

from api.compute.runtime import peek_compute_orchestrator
from api.services.in_flight_orchestrator import ResolvingScopeNodeViews

PROCESS_SCOPE_NODE_VIEWS = ResolvingScopeNodeViews(peek_compute_orchestrator)
