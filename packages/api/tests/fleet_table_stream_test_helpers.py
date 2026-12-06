"""Query contexts and scheduler runs for fleet table-stream tests."""

from __future__ import annotations

from api.analytics.export_context import AnalyticQueryContext, make_analytic_query_context
from api.analytics.fleet import ANALYTIC_ID
from api.analytics.fleet.fleet_table_player_run import (
    FleetLedgerWireProgressTracker,
    FleetPlayerStreamSession,
)
from api.analytics.fleet.fleet_table_stream_scheduler import (
    FleetPlayerRegistration,
    _FleetPlayerOrchestratorRun,
    _FleetStreamOrchestratorBinding,
)
from api.analytics.options import TurnAnalyticsOptions
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute.runtime import get_compute_orchestrator
from api.compute.scope import ComputeScope
from api.models.game import TurnInfo
from api.streaming.table_stream.connect import AdmissionSubmit
from api_test_support.export_chain_test_fixtures import fixed_turn_settings, scores_export_context
from api_test_support.fleet_compute_services_helpers import FleetComputeServices


def query_context_for_fleet_services(
    fleet_services: FleetComputeServices,
    *,
    host_turn: TurnInfo,
) -> AnalyticQueryContext:
    """Build a query context from existing fleet services.

    Does not invent a login-backed ``ensure_turn``. Production admit receives
    the factory ctx from ``TurnAnalyticService``. Services with no inference
    materialization get a scores bundle on a fresh memory backend, whose
    epoch's fleet term reads the fleet services' persistence.
    """
    export_services: dict[str, object] = {ANALYTIC_ID: fleet_services}
    if fleet_services.inference_materialization is not None:
        scores_services = fleet_services.inference_materialization.inference.scores_services
    else:
        scores_services = scores_export_context(
            fleet_persistence=fleet_services.persistence,
            turn_settings=fixed_turn_settings(host_turn.settings),
        )
    export_services[SCORES_ANALYTIC_ID] = scores_services
    return make_analytic_query_context(
        host_turn,
        TurnAnalyticsOptions(),
        load_turn=fleet_services.load_turn,
        export_services=export_services,
        game_id=fleet_services.game_id,
        perspective=fleet_services.perspective,
        read_backfill_earlier_turns=fleet_services.persistence.backfill_earlier_turns_enabled,
    )


# For runs that never submit and never reach the scope-outcome listener's
# complete branch; any use fails loudly.
_UNREAD_STREAM_BINDING = _FleetStreamOrchestratorBinding(
    orchestrator=None,  # type: ignore[arg-type]
    query_context=None,  # type: ignore[arg-type]
)


def listener_stream_binding(
    fleet_services: FleetComputeServices,
    *,
    host_turn: TurnInfo,
) -> _FleetStreamOrchestratorBinding:
    """A binding for a run the scope-outcome listener completes; the run never submits."""
    return _FleetStreamOrchestratorBinding(
        orchestrator=None,  # type: ignore[arg-type]
        query_context=query_context_for_fleet_services(fleet_services, host_turn=host_turn),
    )


def fleet_orchestrator_run(
    session: FleetPlayerStreamSession,
    *,
    root_scope: ComputeScope,
    progress_tracker: FleetLedgerWireProgressTracker | None = None,
    binding: _FleetStreamOrchestratorBinding = _UNREAD_STREAM_BINDING,
) -> _FleetPlayerOrchestratorRun:
    """Build a scheduler run for ``session`` at its host turn.

    Without ``progress_tracker`` the run gets a fresh tracker for the session's
    host turn.
    """
    return _FleetPlayerOrchestratorRun(
        session=session,
        host_turn_number=session.turn.settings.turn,
        progress_tracker=(
            progress_tracker
            if progress_tracker is not None
            else FleetLedgerWireProgressTracker(host_turn=session.turn)
        ),
        root_scope=root_scope,
        binding=binding,
    )


def registration_submitting_nothing(session: FleetPlayerStreamSession) -> FleetPlayerRegistration:
    """A registration for a fake schedule: its accept submits nothing."""
    return FleetPlayerRegistration(
        session=session,
        admission_submit=AdmissionSubmit(
            run_id=session.run_id, accept=lambda: None, orchestrator=get_compute_orchestrator()
        ),
    )
