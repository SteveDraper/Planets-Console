"""Gathered inference snapshot for scores export precedence and materialization."""

from __future__ import annotations

from dataclasses import dataclass

from api.analytics.export_context import AnalyticQueryContext
from api.analytics.export_types import ExportScope
from api.analytics.military_score_inference.inference_stream_rows import (
    CachedCompleteRowAdmission,
    ImmediateRowAdmission,
    RowStreamAdmission,
    resolve_row_stream_admission,
)
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.military_score_inference.row_run import RowRun
from api.analytics.military_score_inference.tier_ladder import TierLadder
from api.analytics.scores.epoch import (
    SCORES_SCOPE_KEY_SPEC,
    scores_epoch_from,
    scores_player_id,
)
from api.analytics.scores.export_services import ScoresExportContext
from api.analytics.scores.export_wire import terminal_row_admission
from api.analytics.scores.hull_mask_overrides import HullMaskSnapshot
from api.analytics.scores_assets import ANALYTIC_ID
from api.compute.scope import normalize_export_scope_to_compute_scope
from api.models.game import TurnInfo
from api.serialization.inference_row_persistence import PersistedInferenceRow


@dataclass(frozen=True, slots=True)
class CurrentLadder:
    """A scheduler run whose ladder, read once, was computed for the export's scores epoch."""

    run: RowRun
    ladder: TierLadder


@dataclass(frozen=True, slots=True)
class StaleLadder:
    """A scheduler run whose ladder is from another scores epoch, or no claim rebuilt it.

    Its content was computed under inputs the export no longer has (an older
    hull mask or ``fleet@(N-1)``), so the export holds nothing from it.
    """

    run: RowRun


type SchedulerLadderView = CurrentLadder | StaleLadder


def scheduler_ladder_view(run: RowRun, export_epoch: int) -> SchedulerLadderView:
    """How an export formed at ``export_epoch`` sees ``run``'s ladder (read once)."""
    ladder = run.ladder
    if ladder.serves_scores_epoch(export_epoch):
        return CurrentLadder(run, ladder)
    return StaleLadder(run)


@dataclass(frozen=True)
class ScoresInferenceSnapshot:
    """Gathered inference state for scores export persistence and materialization.

    ``mask_snapshot`` and ``scores_epoch`` are read first, before any other
    field: the scheduler view is formed against that epoch and
    ``hullCatalogMask`` is built from that snapshot. ``scheduler`` is None
    when the scope has no scheduler run.
    """

    persisted_row: PersistedInferenceRow | None
    stream_admission: RowStreamAdmission | None
    ensure_sync_admission: ImmediateRowAdmission | None
    scheduler: SchedulerLadderView | None
    globally_paused: bool
    mask_snapshot: HullMaskSnapshot
    scores_epoch: int

    def resolved_terminal_admission(
        self,
    ) -> ImmediateRowAdmission | CachedCompleteRowAdmission | None:
        """Terminal row admission for precedence: ensure-sync overrides live stream."""
        if self.ensure_sync_admission is not None:
            return self.ensure_sync_admission
        return terminal_row_admission(self.stream_admission)


@dataclass(frozen=True, slots=True)
class _GatherStart:
    """The scope's player and scores epoch, formed before anything else is gathered."""

    player_id: int
    stream_scope: InferenceStreamScope
    mask_snapshot: HullMaskSnapshot
    scores_epoch: int


def _start_gather(services: ScoresExportContext, scope: ExportScope) -> _GatherStart:
    compute_scope = normalize_export_scope_to_compute_scope(
        scope, analytic_id=ANALYTIC_ID, scope_key_spec=SCORES_SCOPE_KEY_SPEC
    )
    scores_epoch, mask_snapshot = scores_epoch_from(services, compute_scope)
    return _GatherStart(
        player_id=scores_player_id(compute_scope),
        stream_scope=scores_inference_stream_scope(scope),
        mask_snapshot=mask_snapshot,
        scores_epoch=scores_epoch,
    )


def _ensure_sync_admission_from_context(
    ctx: AnalyticQueryContext,
    scope: ExportScope,
) -> ImmediateRowAdmission | None:
    stored = ctx.ensure_ephemeral(ANALYTIC_ID, scope)
    if stored is None:
        return None
    if not isinstance(stored, ImmediateRowAdmission):
        raise TypeError(
            f"scores ensure ephemeral must be ImmediateRowAdmission, got {type(stored).__name__}"
        )
    return stored


def scores_inference_stream_scope(scope: ExportScope) -> InferenceStreamScope:
    return InferenceStreamScope(
        game_id=scope.game_id,
        perspective=scope.perspective,
        turn_number=scope.turn,
    )


def _load_persisted_row(
    services: ScoresExportContext,
    scope: ExportScope,
    player_id: int,
) -> PersistedInferenceRow | None:
    if services.persistence is None:
        return None
    return services.persistence.get_row(
        scope.game_id,
        scope.perspective,
        scope.turn,
        player_id,
    )


def _row_admission(
    ctx: AnalyticQueryContext,
    services: ScoresExportContext,
    scope: ExportScope,
    turn: TurnInfo,
    player_id: int,
) -> RowStreamAdmission | None:
    return resolve_row_stream_admission(
        turn,
        player_id,
        game_id=scope.game_id,
        perspective=scope.perspective,
        turn_number=scope.turn,
        load_scoreboard_turn=ctx.load_turn,
        persistence=services.persistence,
    )


def _scheduler_view(
    services: ScoresExportContext,
    start: _GatherStart,
) -> SchedulerLadderView | None:
    run = services.scheduler.row_run_for_player(start.stream_scope, start.player_id)
    if run is None:
        return None
    return scheduler_ladder_view(run, start.scores_epoch)


def _cached_stream_admission(
    services: ScoresExportContext,
    scope: ExportScope,
    player_id: int,
) -> CachedCompleteRowAdmission | None:
    """Return persisted wire-complete admission only; never run row inference."""
    if services.persistence is None:
        return None
    cached = services.persistence.wire_complete_for_row(
        scope.game_id,
        scope.perspective,
        scope.turn,
        player_id,
    )
    if cached is None:
        return None
    return CachedCompleteRowAdmission(event=cached)


def _gather_scores_probe_snapshot(
    services: ScoresExportContext,
    scope: ExportScope,
    *,
    ensure_sync_admission: ImmediateRowAdmission | None,
) -> ScoresInferenceSnapshot:
    """Shared probe gather: cached stream admission only, no live inference."""
    start = _start_gather(services, scope)
    persisted_row = _load_persisted_row(services, scope, start.player_id)
    pause_status = services.scheduler.global_pause_status(start.stream_scope)
    return ScoresInferenceSnapshot(
        persisted_row=persisted_row,
        stream_admission=_cached_stream_admission(services, scope, start.player_id),
        ensure_sync_admission=ensure_sync_admission,
        scheduler=_scheduler_view(services, start),
        globally_paused=bool(pause_status.get("paused")),
        mask_snapshot=start.mask_snapshot,
        scores_epoch=start.scores_epoch,
    )


def gather_scores_materialization_probe_snapshot(
    services: ScoresExportContext,
    scope: ExportScope,
) -> ScoresInferenceSnapshot:
    """Lightweight scores snapshot for fleet materialization provenance (no export context)."""
    return _gather_scores_probe_snapshot(services, scope, ensure_sync_admission=None)


def gather_scores_ensure_probe_snapshot(
    ctx: AnalyticQueryContext,
    services: ScoresExportContext,
    scope: ExportScope,
) -> ScoresInferenceSnapshot:
    """Lightweight snapshot for export probe walks: persistence and scheduler lookups only."""
    return _gather_scores_probe_snapshot(
        services,
        scope,
        ensure_sync_admission=_ensure_sync_admission_from_context(ctx, scope),
    )


def gather_scores_inference_snapshot(
    ctx: AnalyticQueryContext,
    services: ScoresExportContext,
    scope: ExportScope,
    turn: TurnInfo,
) -> ScoresInferenceSnapshot:
    start = _start_gather(services, scope)
    persisted_row = _load_persisted_row(services, scope, start.player_id)
    pause_status = services.scheduler.global_pause_status(start.stream_scope)
    ensure_sync_admission = _ensure_sync_admission_from_context(ctx, scope)
    # Ensure-ephemeral terminals already own precedence; skip live stream admission
    # so cheap-path helpers (immediate_row_inference_events) are not re-run.
    stream_admission = (
        None
        if ensure_sync_admission is not None
        else _row_admission(ctx, services, scope, turn, start.player_id)
    )
    return ScoresInferenceSnapshot(
        persisted_row=persisted_row,
        stream_admission=stream_admission,
        ensure_sync_admission=ensure_sync_admission,
        scheduler=_scheduler_view(services, start),
        globally_paused=bool(pause_status.get("paused")),
        mask_snapshot=start.mask_snapshot,
        scores_epoch=start.scores_epoch,
    )
