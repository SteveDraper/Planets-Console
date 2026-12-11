"""Production consumer for prior-turn fleet composition feeding scores inference (#133)."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from api.analytics.export_context import AnalyticQueryContext, make_analytic_query_context
from api.analytics.export_types import ExportScope
from api.analytics.fleet.compute_scope import fleet_compute_scope
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.fleet.export_scope import ledgers_for_scope
from api.analytics.fleet.types import FleetShipRecord, FleetTurnSnapshot
from api.analytics.military_score_inference.prior_turn_fleet_resolution import (
    FleetTorpInputStatus,
    PriorTurnFleetTorpResolution,
    resolution_from_fleet_records,
)
from api.analytics.options import TurnAnalyticsOptions
from api.concepts.accelerated_scoreboard import prior_chain_turn
from api.models.game import TurnInfo


def records_for_scope(
    snapshot: FleetTurnSnapshot,
    scope: ExportScope,
) -> list[FleetShipRecord]:
    records: list[FleetShipRecord] = []
    for ledger in ledgers_for_scope(snapshot, scope):
        records.extend(ledger.records)
    return records


_FLEET_TORP_INPUT_STATUSES: frozenset[str] = frozenset(
    {"not_applicable", "pending", "applied", "unavailable"}
)


def fleet_torp_input_status_diagnostics(
    prior_fleet: PriorTurnFleetTorpResolution | None,
) -> dict[str, object]:
    if prior_fleet is None:
        return {}
    return {"fleetTorpInputStatus": prior_fleet.input_status}


def _validated_fleet_torp_input_status(raw: object | None) -> FleetTorpInputStatus | None:
    if isinstance(raw, str) and raw in _FLEET_TORP_INPUT_STATUSES:
        return raw  # type: ignore[assignment]
    return None


def _filtered_belief_set_torp_ids(raw: object | None) -> list[int] | None:
    if isinstance(raw, list):
        return [torp_id for torp_id in raw if isinstance(torp_id, int)]
    return None


def fleet_torp_complete_wire_fields(
    *,
    diagnostics: dict[str, object] | None,
    fleet_torp_input_status: object | None = None,
    fleet_torp_overlay_belief_set_torp_ids: object | None = None,
) -> tuple[FleetTorpInputStatus | None, list[int] | None]:
    """Promote fleet torp functional fields for wire payloads with shared validation."""
    if fleet_torp_input_status is not None or fleet_torp_overlay_belief_set_torp_ids is not None:
        return (
            _validated_fleet_torp_input_status(fleet_torp_input_status),
            _filtered_belief_set_torp_ids(fleet_torp_overlay_belief_set_torp_ids),
        )

    if not diagnostics:
        return None, None

    input_status = _validated_fleet_torp_input_status(diagnostics.get("fleetTorpInputStatus"))

    belief_set_torp_ids: list[int] | None = None
    overlay = diagnostics.get("fleetTorpOverlay")
    if isinstance(overlay, dict):
        belief_set_torp_ids = _filtered_belief_set_torp_ids(overlay.get("beliefSetTorpIds"))

    return input_status, belief_set_torp_ids


def fleet_torp_complete_wire_fields_from_diagnostics(
    diagnostics: dict[str, object] | None,
) -> tuple[FleetTorpInputStatus | None, list[int] | None]:
    """Promote fleet torp functional fields out of diagnostics for wire payloads."""
    return fleet_torp_complete_wire_fields(diagnostics=diagnostics)


def _resolve_fleet_services(
    *,
    query_context: AnalyticQueryContext | None,
    export_services: Mapping[str, object] | None,
):
    from api.analytics.export_context import export_service_for
    from api.analytics.fleet.injected_services import FleetComputeServices

    if query_context is not None:
        services = export_service_for(query_context, FLEET_ANALYTIC_ID, FleetComputeServices)
        if services is not None:
            return services
        injected = query_context.export_services.get(FLEET_ANALYTIC_ID)
        if isinstance(injected, FleetComputeServices):
            return injected
        return None
    if export_services is None:
        return None
    fleet_services = export_services.get(FLEET_ANALYTIC_ID)
    if isinstance(fleet_services, FleetComputeServices):
        return fleet_services
    return None


def _load_prior_turn_fleet_snapshot(
    *,
    scope: ExportScope,
    query_context: AnalyticQueryContext | None,
    export_services: Mapping[str, object] | None,
    ensure: bool,
    turn: TurnInfo,
    load_turn: Callable[[int], TurnInfo | None],
) -> FleetTurnSnapshot | None:
    """Load prior-turn fleet snapshot from persistence or via export ensure."""
    fleet_services = _resolve_fleet_services(
        query_context=query_context,
        export_services=export_services,
    )
    if fleet_services is None:
        return None

    persistence = fleet_services.persistence
    if ensure:
        from api.analytics.fleet.exports import ensure_fleet_export

        ctx = query_context
        if ctx is None:
            if export_services is None:
                return None
            ctx = make_analytic_query_context(
                turn,
                TurnAnalyticsOptions(),
                game_id=fleet_services.game_id,
                perspective=fleet_services.perspective,
                load_turn=load_turn,
                export_services=export_services,
                read_backfill_earlier_turns=(
                    fleet_services.persistence.backfill_earlier_turns_enabled
                ),
            )
        if not ensure_fleet_export(ctx, scope):
            return None

    if scope.player_id is None:
        if not persistence.has_snapshot(scope.game_id, scope.perspective, scope.turn):
            return None
        return persistence.get_snapshot(scope.game_id, scope.perspective, scope.turn)

    if not persistence.has_final_ledger(
        scope.game_id,
        scope.perspective,
        scope.turn,
        scope.player_id,
    ):
        return None
    persisted = persistence.get_ledger(
        scope.game_id,
        scope.perspective,
        scope.turn,
        scope.player_id,
    )
    if persisted is None:
        return None
    return FleetTurnSnapshot(
        analytic_id=FLEET_ANALYTIC_ID,
        game_id=scope.game_id,
        perspective=scope.perspective,
        turn=scope.turn,
        players=[persisted.ledger],
    )


def _overlay_from_snapshot(
    snapshot: FleetTurnSnapshot,
    scope: ExportScope,
    *,
    prior_turn: TurnInfo,
) -> PriorTurnFleetTorpResolution:
    return resolution_from_fleet_records(
        records_for_scope(snapshot, scope), catalog_turn=prior_turn
    )


def resolve_prior_turn_fleet_torp_overlay(
    *,
    turn: TurnInfo,
    player_id: int,
    load_turn: Callable[[int], TurnInfo | None],
    query_context: AnalyticQueryContext | None = None,
    export_services: Mapping[str, object] | None = None,
    ensure: bool = False,
) -> PriorTurnFleetTorpResolution:
    """Load belief-set torp overlay from fleet export at host turn minus one.

    Returns overlay plus ``input_status`` for inference diagnostics. Callers
    treat ``overlay is None`` as an empty belief set via
    ``effective_fleet_torp_overlay``. When applied, also returns
    ``max_tech_by_axis`` for early tech-gate admission (#227).

    By default reads only persisted fleet snapshots. ``ensure=True`` first runs
    the prior fleet export ensure, blocking the calling thread until it settles.
    """
    prior_turn = prior_chain_turn(turn.settings, turn.settings.turn)
    if prior_turn is None:
        return PriorTurnFleetTorpResolution(overlay=None, input_status="not_applicable")

    fleet_services = _resolve_fleet_services(
        query_context=query_context,
        export_services=export_services,
    )
    if fleet_services is None:
        return PriorTurnFleetTorpResolution(overlay=None, input_status="unavailable")

    prior_turn_info = load_turn(prior_turn)
    if prior_turn_info is None:
        return PriorTurnFleetTorpResolution(overlay=None, input_status="pending")

    scope = ExportScope(
        game_id=fleet_services.game_id,
        perspective=fleet_services.perspective,
        turn=prior_turn,
        player_id=player_id,
    )

    snapshot = _load_prior_turn_fleet_snapshot(
        scope=scope,
        query_context=query_context,
        export_services=export_services,
        ensure=ensure,
        turn=turn,
        load_turn=load_turn,
    )
    if snapshot is None:
        return PriorTurnFleetTorpResolution(overlay=None, input_status="pending")

    return _overlay_from_snapshot(snapshot, scope, prior_turn=prior_turn_info)


def schedule_background_prior_turn_fleet_warm(
    *,
    query_context: AnalyticQueryContext,
    player_ids: tuple[int, ...],
) -> None:
    """Kick off non-blocking per-player materialization of fleet@(host_turn - 1).

    Every player whose prior ledger is not final is submitted ``force_fresh``: a
    finished fleet node there is stale, since a final ledger would have been
    written, so the warm reruns it rather than joining it. When that player's
    prior-turn scores row is missing, the rerun solves it once.

    Submits with the caller ctx so login-backed ``ensure_turn`` is not dropped.
    Each player's submit runs through ``submit_deferring_turn_fetch``, so a chain
    fill that must fetch turns runs on the background lane, where a failure is
    logged.
    """
    turn = query_context.load_turn(query_context.ambient_turn)
    if turn is None:
        return
    prior_turn = prior_chain_turn(turn.settings, turn.settings.turn)
    if prior_turn is None or not player_ids:
        return

    fleet_services = _resolve_fleet_services(
        query_context=query_context,
        export_services=query_context.export_services,
    )
    if fleet_services is None:
        return

    prior_turn_info = query_context.load_turn(prior_turn)
    if prior_turn_info is None:
        return

    persistence = fleet_services.persistence
    game_id = fleet_services.game_id
    perspective = fleet_services.perspective
    players_needing_warm = tuple(
        player_id
        for player_id in player_ids
        if not persistence.has_final_ledger(game_id, perspective, prior_turn, player_id)
    )
    if not players_needing_warm:
        return

    from api.compute.orchestrator import ComputeRequest
    from api.compute.runtime import get_compute_orchestrator

    orchestrator = get_compute_orchestrator()
    for player_id in players_needing_warm:
        orchestrator.submit_deferring_turn_fetch(
            ComputeRequest(
                scope=fleet_compute_scope(
                    game_id=game_id,
                    perspective=perspective,
                    turn=prior_turn,
                    player_id=player_id,
                ),
                priority_band="background",
                ctx=query_context,
                force_fresh=True,
            )
        )
