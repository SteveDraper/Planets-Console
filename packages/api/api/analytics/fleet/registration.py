"""Fleet turn analytic registration and public compute entrypoints."""

from api.analytics.catalog import catalog_entry
from api.analytics.compute_context import AnalyticComputeContext, invoke_analytic_compute
from api.analytics.export_context import AnalyticQueryContext
from api.analytics.fleet.compute_orchestration import (
    FLEET_COMPUTE_PROFILE,
    FLEET_FINALIZATION_LEG,
    FLEET_OBSERVATION_LEG,
    FLEET_PERSISTENCE_POLICY,
    FLEET_SCOPE_KEY_SPEC,
    build_fleet_finalization_leg_job_wire,
    build_fleet_observation_leg_job_wire,
)
from api.analytics.fleet.constants import ANALYTIC_ID
from api.analytics.on_walk import open_on_walk_root_plan
from api.analytics.registration import TurnAnalyticRegistration
from api.analytics.walk_shell_watch import WALK_SHELL_STREAM_WATCH
from api.compute.wire import StepResult
from api.models.game import TurnInfo


def _run_fleet_observation_leg(job_wire: dict[str, object]) -> StepResult:
    from api.analytics.fleet.compute_plane.observation_leg import run_fleet_observation_leg

    return run_fleet_observation_leg(job_wire)


def _run_fleet_finalization_leg(job_wire: dict[str, object]) -> StepResult:
    from api.analytics.fleet.compute_plane.finalization_leg import run_fleet_finalization_leg

    return run_fleet_finalization_leg(job_wire)


def compute_fleet(ctx: AnalyticComputeContext) -> dict:
    """Shape the fleet table/map wire from the durable roster snapshot.

    REST ``get_turn_analytics`` ensures per-player scopes through the
    orchestrator first. This handler reads that snapshot or fails if it is
    missing. Direct callers that skip ensure use ``get_fleet``.
    """
    from api.analytics.fleet.chain import require_fleet_snapshot
    from api.analytics.fleet.compute_services import resolve_fleet_compute_services
    from api.analytics.fleet.serialization import fleet_turn_snapshot_to_compute_wire

    services = resolve_fleet_compute_services(ctx)
    snapshot = require_fleet_snapshot(
        services.persistence,
        services.game_id,
        services.perspective,
        ctx.turn,
    )
    return fleet_turn_snapshot_to_compute_wire(snapshot, ctx.turn)


def materialize_fleet(ctx: AnalyticComputeContext) -> dict:
    """Gap-fill the roster snapshot, then shape the same table/map wire as REST."""
    from api.analytics.fleet.chain import get_or_materialize_fleet_snapshot
    from api.analytics.fleet.compute_services import resolve_fleet_compute_services
    from api.analytics.fleet.serialization import fleet_turn_snapshot_to_compute_wire

    services = resolve_fleet_compute_services(ctx)
    snapshot = get_or_materialize_fleet_snapshot(
        services.persistence,
        services.game_id,
        services.perspective,
        ctx.turn,
        load_turn=services.load_turn,
        inference_materialization=services.inference_materialization,
        query_context=ctx.exports,
    )
    return fleet_turn_snapshot_to_compute_wire(snapshot, ctx.turn)


def get_fleet(turn: TurnInfo) -> dict:
    """Convenience entry for tests and direct callers without REST ensure."""
    from api.analytics.fleet.compute_services import build_ephemeral_fleet_compute_services
    from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
    from api.storage.memory_asset import MemoryAssetBackend

    services = build_ephemeral_fleet_compute_services(
        turn,
        persistence=FleetSnapshotPersistenceService(MemoryAssetBackend(initial={})),
    )
    return invoke_analytic_compute(
        materialize_fleet,
        turn,
        game_id=services.game_id,
        perspective=services.perspective,
        load_turn=services.load_turn,
        export_services={ANALYTIC_ID: services},
    )


def _load_fleet_export_catalog():
    from api.analytics.fleet.exports import EXPORT_CATALOG

    return EXPORT_CATALOG


def iter_fleet_table_stream(
    turn: TurnInfo,
    player_ids: tuple[int, ...],
    *,
    game_id: int,
    perspective: int,
    fleet_services,
    persistence,
    query_context: AnalyticQueryContext,
    scheduler=None,
):
    """Yield NDJSON wire events for fleet table materialization on one stream."""
    from api.analytics.fleet.fleet_table_stream_rows import iter_fleet_table_stream_events

    yield from iter_fleet_table_stream_events(
        turn,
        player_ids,
        game_id=game_id,
        perspective=perspective,
        fleet_services=fleet_services,
        persistence=persistence,
        scheduler=scheduler,
        query_context=query_context,
    )


REGISTRATION = TurnAnalyticRegistration(
    catalog_entry=catalog_entry(ANALYTIC_ID),
    compute=compute_fleet,
    export_catalog_loader=_load_fleet_export_catalog,
    scope_key_spec=FLEET_SCOPE_KEY_SPEC,
    compute_profile=FLEET_COMPUTE_PROFILE,
    persistence_policy=FLEET_PERSISTENCE_POLICY,
    build_step_job_wires=(
        (FLEET_OBSERVATION_LEG, build_fleet_observation_leg_job_wire),
        (FLEET_FINALIZATION_LEG, build_fleet_finalization_leg_job_wire),
    ),
    run_steps=(
        (FLEET_OBSERVATION_LEG, _run_fleet_observation_leg),
        (FLEET_FINALIZATION_LEG, _run_fleet_finalization_leg),
    ),
    open_root_plan=open_on_walk_root_plan,
    shell_stream_watch=WALK_SHELL_STREAM_WATCH,
)
