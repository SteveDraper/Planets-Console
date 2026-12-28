"""Export catalog for the scores turn analytic."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any

from api.analytics.export_context import AnalyticQueryContext
from api.analytics.export_types import ExportScope, PathPrefixScopeRule
from api.analytics.exports.catalog import AnalyticExportCatalog
from api.analytics.exports.meta_wire import build_export_meta_branch
from api.analytics.military_score_inference.hull_catalog_mask import resolve_hull_catalog_mask
from api.analytics.military_score_inference.inference_admission import (
    admission_skip_complete_event,
    is_build_inference_available,
    resolve_inference_admission_skip,
)
from api.analytics.military_score_inference.inference_scheduler import StepAdmission
from api.analytics.military_score_inference.inference_stream_rows import (
    ImmediateRowAdmission,
    build_inference_row_plan,
    immediate_row_inference_events,
)
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.military_score_inference.tier_emission_ledger import (
    compact_tier_emissions_from_step_diagnostics,
    tier_emissions_from_wire_complete,
)
from api.analytics.off_mode_prior_dependency import (
    OFF_MODE_PRIOR_FLEET,
    off_mode_ensure_dependencies,
)
from api.analytics.scoreboard_evidence import stamp_scoreboard_row_for_context
from api.analytics.scores.epoch import (
    ScoresEpochPersistGuard,
    current_scores_epoch,
    scores_compute_scope,
)
from api.analytics.scores.export_precedence import (
    ScoresExportResolutionContext,
    ScoresExportResolved,
    closed_horwasp_skip_row,
    horwasp_skip_closes_turn_evidence,
    is_scores_export_ensure_satisfied_from_snapshot,
    is_scores_export_in_progress_from_snapshot,
    is_scores_export_turn_evidence_closed_from_snapshot,
    resolve_scores_export,
)
from api.analytics.scores.export_schema import EXPORT_VALUE_SCHEMA
from api.analytics.scores.export_services import ScoresExportContext, resolve_scores_services
from api.analytics.scores.export_snapshot import (
    ScoresInferenceSnapshot,
    gather_scores_ensure_probe_snapshot,
    gather_scores_inference_snapshot,
    gather_scores_materialization_probe_snapshot,
    scores_inference_stream_scope,
)
from api.analytics.scores.export_wire import wire_complete_event_from_terminal_admission
from api.analytics.scores.prior_fleet_resolution import resolve_prior_fleet_for_scores
from api.analytics.scores.scheduler_ladder_view import CurrentLadder, StaleLadder
from api.analytics.scores_assets import ANALYTIC_ID
from api.exceptions import ConflictError, ValidationError
from api.models.game import TurnInfo
from api.models.player import Score
from api.serialization.inference_row_persistence import (
    PersistedInferenceRow,
    persisted_inference_row_from_wire_complete,
)
from api.services.inference_row_persistence_service import InferenceRowPersistenceService

PATH_PREFIX_SCOPE_RULES = (
    PathPrefixScopeRule(prefix="$.solutions", requires=("player_id",)),
    PathPrefixScopeRule(prefix="$.diagnostics", requires=("player_id",)),
    PathPrefixScopeRule(prefix="$.hullCatalogMask", requires=("player_id",)),
    PathPrefixScopeRule(prefix="$.status", requires=("player_id",)),
    PathPrefixScopeRule(prefix="$.placeholders", requires=("player_id",)),
    PathPrefixScopeRule(prefix="$.unexplainedMilitaryDelta2x", requires=("player_id",)),
    PathPrefixScopeRule(prefix="$.leftover", requires=("player_id",)),
    PathPrefixScopeRule(prefix="$.latticeSignatures", requires=("player_id",)),
    PathPrefixScopeRule(prefix="$.departureReceivers", requires=("player_id",)),
    PathPrefixScopeRule(prefix="$.donorLedgers", requires=("player_id",)),
)

ORDERING_SEMANTICS = {
    "$.solutions": (
        "Descending by objectiveValue (inference solution rank weight / UI "
        "Plausibility). Higher values mean more plausible on a pseudo "
        "log-likelihood scale derived from build priors plus ranking heuristics. "
        "$.solutions[0] is the top held explanation."
    ),
}


@dataclass(frozen=True)
class ScoresRowEnsureInputs:
    """Shared row-level inputs for scores export ensure strategies."""

    player_id: int
    score: Score | None
    stream_scope: InferenceStreamScope
    stream_token: str | None


def _scores_row_ensure_inputs(
    services: ScoresExportContext,
    scope: ExportScope,
    turn: TurnInfo,
) -> ScoresRowEnsureInputs | None:
    player_id = scope.player_id
    if player_id is None:
        return None

    stream_scope = scores_inference_stream_scope(scope)
    stream_token = services.resolve_stream_token(stream_scope)
    score = next((row for row in turn.scores if row.ownerid == player_id), None)
    return ScoresRowEnsureInputs(
        player_id=player_id,
        score=score,
        stream_scope=stream_scope,
        stream_token=stream_token,
    )


def _scores_resolution_context(
    ctx: AnalyticQueryContext,
    services: ScoresExportContext,
    scope: ExportScope,
    turn: TurnInfo,
    player_id: int,
) -> ScoresExportResolutionContext:
    def get_persisted_row(scoreboard_turn: int, row_player_id: int) -> PersistedInferenceRow | None:
        if services.persistence is None:
            return None
        return services.persistence.get_row(
            scope.game_id,
            scope.perspective,
            scoreboard_turn,
            row_player_id,
        )

    score = next((row for row in turn.scores if row.ownerid == player_id), None)
    return ScoresExportResolutionContext(
        scoreboard_turn=scope.turn,
        turn=turn,
        player_id=player_id,
        load_scoreboard_turn=ctx.load_turn,
        get_persisted_row=get_persisted_row,
        player_score=score,
    )


class RevisionUnsettled(Enum):
    """What ``_scores_resolved`` does when the mask revision keeps moving past its retries.

    ``RAISE`` (request entry points) raises a retryable ``ConflictError``.
    ``RETURN_LAST`` (orchestration-plane callers) returns the last result: a
    step's ``generation_at_submit`` is read before its wire build, so the
    orchestrator discards a step built on a moved revision whatever it returned.
    """

    RAISE = "raise"
    RETURN_LAST = "return_last"


_REVISION_RETRIES = 3


def _scope_player_id(scope: ExportScope) -> int:
    """The player a scores export resolution is for; a player-less scope is refused."""
    if scope.player_id is None:
        raise ValidationError("scores export resolution requires a player_id")
    return scope.player_id


def _scores_resolved(
    ctx: AnalyticQueryContext,
    scope: ExportScope,
    *,
    player_id: int,
    over_cap: RevisionUnsettled,
    turn: TurnInfo | None = None,
) -> ScoresExportResolved:
    """Resolve the scope once its content and its mask snapshot share one mask revision.

    A resolution whose snapshot revision is no longer the published one may pair
    rows read under one mask with another mask's snapshot, so the scope is
    resolved again, up to ``_REVISION_RETRIES`` times; then ``over_cap`` decides.

    ``ctx`` keeps no resolution: a finished compute node keeps its context, and a
    resolution can hold a whole tier ladder.
    """
    services = resolve_scores_services(ctx)
    resolved_turn = turn if turn is not None else ctx.load_turn(scope.turn)
    if resolved_turn is None:
        raise ValidationError(f"Turn {scope.turn} is not stored")

    for _attempt in range(1 + _REVISION_RETRIES):
        resolved = resolve_scores_export(
            gather_scores_inference_snapshot(ctx, services, scope, resolved_turn),
            resolution_context=_scores_resolution_context(
                ctx, services, scope, resolved_turn, player_id
            ),
        )
        published = services.mask_overrides.revision(scope.game_id, player_id)
        if resolved.snapshot.mask_snapshot.revision == published:
            return resolved
    if over_cap is RevisionUnsettled.RAISE:
        raise ConflictError(
            f"scores export for player {player_id} at turn {scope.turn}: the hull mask "
            "revision kept moving while the export was resolved; retry",
            client_detail="The hull settings kept changing while scores were read. Try again.",
        )
    return resolved


def held_scores_for_scope(
    ctx: AnalyticQueryContext,
    scope: ExportScope,
    *,
    turn: TurnInfo | None = None,
) -> ScoresExportResolved:
    """Resolve held inference solutions for one player scope via the scores export pipeline.

    Past the revision retries this returns the last result (``RETURN_LAST``) on
    every caller: fleet output carries no ``hullCatalogMask`` to mismatch, and
    the fleet worker callers rely on the epoch discard.
    """
    return _scores_resolved(
        ctx,
        scope,
        player_id=_scope_player_id(scope),
        over_cap=RevisionUnsettled.RETURN_LAST,
        turn=turn,
    )


def _scores_ensure_probe_snapshot_for_scope(
    ctx: AnalyticQueryContext,
    scope: ExportScope,
) -> tuple[ScoresInferenceSnapshot, ScoresExportResolutionContext] | None:
    player_id = scope.player_id
    if player_id is None:
        return None
    if scope.turn <= 1:
        # Game-start neutral priors; fleet@0 is not a valid ensure target.
        return None

    services = resolve_scores_services(ctx)
    turn = ctx.load_turn(scope.turn)
    if turn is None:
        return None

    snapshot = gather_scores_ensure_probe_snapshot(ctx, services, scope)
    return snapshot, _scores_resolution_context(ctx, services, scope, turn, player_id)


def is_scores_export_ensure_satisfied(ctx: AnalyticQueryContext, scope: ExportScope) -> bool:
    """Probe/ensure hook: classify gathered state only; no inference or payload build."""
    probed = _scores_ensure_probe_snapshot_for_scope(ctx, scope)
    if probed is None:
        return True
    snapshot, resolution_context = probed
    return is_scores_export_ensure_satisfied_from_snapshot(
        snapshot,
        resolution_context=resolution_context,
    )


def is_scores_export_in_progress(ctx: AnalyticQueryContext, scope: ExportScope) -> bool:
    """Probe hook: true when scores precedence is the live scheduler branch."""
    probed = _scores_ensure_probe_snapshot_for_scope(ctx, scope)
    if probed is None:
        return False
    snapshot, resolution_context = probed
    return is_scores_export_in_progress_from_snapshot(
        snapshot,
        resolution_context=resolution_context,
    )


def is_scores_export_turn_evidence_closed(ctx: AnalyticQueryContext, scope: ExportScope) -> bool:
    """True when scores@N is terminal for fleet ``turnEvidenceAtN``.

    Uses the same materialization probe fleet uses (no ensure-ephemeral). Ensure-only
    cheap terminals must not mark scores ``is_satisfied`` / skip-complete -- that
    unlocked same-turn fleet while fleet still saw open evidence and no disk row.
    """
    player_id = scope.player_id
    if player_id is None:
        return True
    if scope.turn <= 1:
        return True

    services = resolve_scores_services(ctx)
    turn = ctx.load_turn(scope.turn)
    if turn is None:
        return True
    if not is_build_inference_available(turn):
        return True

    snapshot = gather_scores_materialization_probe_snapshot(services, scope)
    resolution_context = _scores_resolution_context(ctx, services, scope, turn, player_id)
    return is_scores_export_turn_evidence_closed_from_snapshot(
        snapshot,
        resolution_context=resolution_context,
    )


def admit_scores_export_work(
    ctx: AnalyticQueryContext,
    scope: ExportScope,
    *,
    step: StepAdmission,
    backfill_earlier_turns: bool,
) -> bool:
    """Admit scores work for one scope from inside ``step``'s own execution, submitting nothing.

    Admission skips go through ``persist_missing_admission_skip``, which records
    the ImmediateRowAdmission as ensure-ephemeral and rewrites the inference row
    when storage does not have it; real solve work registers a ``RowRun`` that
    ``step``'s own node runs (``enqueue_step_tier_ladder``). The scores
    ``materialize`` and ``tier_solve`` job-wire builders call this, never
    ``ensure_scores_export`` / submit+wait. When ``step`` has ended nothing
    registers, and the ensure probe is read again.
    """
    player_id = scope.player_id
    if player_id is None:
        return True
    if scope.turn <= 1:
        # Game-start neutral priors; fleet@0 is not a valid ensure target.
        return True

    services = resolve_scores_services(ctx)
    turn = ctx.load_turn(scope.turn)
    if turn is None:
        return True
    if not is_build_inference_available(turn):
        return True
    if persist_missing_admission_skip(ctx, scope):
        return True

    snapshot = gather_scores_ensure_probe_snapshot(ctx, services, scope)
    resolution_context = _scores_resolution_context(ctx, services, scope, turn, player_id)
    if is_scores_export_ensure_satisfied_from_snapshot(
        snapshot,
        resolution_context=resolution_context,
    ):
        return True

    mutated = _ensure_admit_inference_row(
        ctx,
        services,
        scope,
        turn,
        step=step,
        backfill_earlier_turns=backfill_earlier_turns,
    )
    if not mutated:
        return is_scores_export_ensure_satisfied_from_snapshot(
            gather_scores_ensure_probe_snapshot(ctx, services, scope),
            resolution_context=resolution_context,
        )

    ctx.invalidate_export_scope_cache(ANALYTIC_ID, scope)
    resolved = _scores_resolved(
        ctx,
        scope,
        player_id=player_id,
        over_cap=RevisionUnsettled.RETURN_LAST,
        turn=turn,
    )
    return resolved.decision.is_ensure_satisfied


def ensure_scores_export(ctx: AnalyticQueryContext, scope: ExportScope) -> bool:
    """Bring scores export scope to durable satisfaction via orchestrator submit+wait."""
    if scope.player_id is None:
        return True
    if scope.turn <= 1:
        return True
    if ctx.load_turn(scope.turn) is None:
        return True

    from api.compute.export_ensure import ensure_export_scope_via_orchestrator

    satisfied = ensure_export_scope_via_orchestrator(ctx, ANALYTIC_ID, scope)
    ctx.invalidate_export_scope_cache(ANALYTIC_ID, scope)
    return satisfied


def _ensure_admit_inference_row(
    ctx: AnalyticQueryContext,
    services: ScoresExportContext,
    scope: ExportScope,
    turn: TurnInfo,
    *,
    step: StepAdmission,
    backfill_earlier_turns: bool,
) -> bool:
    """Register a RowRun for CP-SAT that ``step``'s node runs; return whether one registered.

    Admission skips are handled by the caller.
    """
    player_id = scope.player_id
    if player_id is None:
        return False

    inputs = _scores_row_ensure_inputs(services, scope, turn)
    if inputs is None:
        return False
    score = inputs.score
    # Admission skips, including a missing scoreboard row, return earlier in
    # ``admit_scores_export_work``.
    assert score is not None
    if services.scheduler.row_run_for_player(inputs.stream_scope, inputs.player_id) is not None:
        return False

    fleet_resolution = resolve_prior_fleet_for_scores(
        ctx,
        game_id=scope.game_id,
        perspective=scope.perspective,
        turn_number=scope.turn,
        player_id=inputs.player_id,
        turn=turn,
        backfill_earlier_turns=backfill_earlier_turns,
    )
    plan = build_inference_row_plan(
        score=score,
        turn=turn,
        player_id=inputs.player_id,
        game_id=scope.game_id,
        perspective=scope.perspective,
        search_effort_level=services.search_effort_level(scope.game_id),
        load_scoreboard_turn=ctx.load_turn,
        prior_fleet=fleet_resolution,
        export_services=ctx.export_services,
        query_context=ctx,
        persistence=services.persistence,
    )
    return services.scheduler.enqueue_step_tier_ladder(
        plan.session,
        orchestration=plan.orchestration,
        stream_token=inputs.stream_token,
        step=step,
    )


def persist_missing_admission_skip(
    ctx: AnalyticQueryContext,
    scope: ExportScope,
) -> bool:
    """Write an admission-skip row when inference storage does not have one.

    Full alliance, viewpoint owner, dead, Horwasp, and no-prior-turn skips never
    schedule a ``RowRun``. An in-memory ``ImmediateRowAdmission`` satisfies ensure
    admit, but fleet's materialization probe ignores that ephemeral and still
    sees open turn evidence. Rewriting the skip row closes evidence so
    ``tier_solve`` can skip and fleet finalization can persist.

    ``admit_scores_export_work`` calls this. The Horwasp early path stores
    through ``stored_closed_horwasp_skip`` so that scope is classified once.
    Other job-wire builders reach admission skips through admit. Returns True
    when this scope is an admission skip. The write is guarded by the scores
    epoch taken before the turn is loaded (``_store_admission_skip``).
    """
    if scope.player_id is None or scope.turn <= 1:
        return False

    guard = _admission_skip_guard(ctx, scope)
    turn = ctx.load_turn(scope.turn)
    if turn is None or not is_build_inference_available(turn):
        return False

    immediate = immediate_row_inference_events(
        turn,
        scope.player_id,
        perspective=scope.perspective,
        load_scoreboard_turn=ctx.load_turn,
    )
    if immediate is None:
        return False
    return _store_admission_skip(ctx, scope, immediate, guard=guard)


def stored_closed_horwasp_skip(
    ctx: AnalyticQueryContext,
    scope: ExportScope,
) -> PersistedInferenceRow | None:
    """Store this scope's Horwasp skip and return the row when it closes evidence.

    Viewpoint, dead, and full-alliance classifications stay ahead of Horwasp
    and return None so those rows stay on the admit path. A stored row with a
    different status returns None.
    """
    player_id = scope.player_id
    if player_id is None or scope.turn <= 1:
        return None
    guard = _admission_skip_guard(ctx, scope)
    turn = ctx.load_turn(scope.turn)
    if turn is None or not is_build_inference_available(turn):
        return None
    skip = resolve_inference_admission_skip(
        turn,
        player_id,
        perspective=scope.perspective,
        load_scoreboard_turn=ctx.load_turn,
    )
    if skip is None or not horwasp_skip_closes_turn_evidence(skip.status):
        return None
    if not _store_admission_skip(ctx, scope, (admission_skip_complete_event(skip),), guard=guard):
        return None
    services = resolve_scores_services(ctx)
    if services.persistence is None:
        return None
    return closed_horwasp_skip_row(
        services.persistence.get_row(
            scope.game_id,
            scope.perspective,
            scope.turn,
            player_id,
        )
    )


def _admission_skip_guard(ctx: AnalyticQueryContext, scope: ExportScope) -> ScoresEpochPersistGuard:
    """The guard of an admission-skip write, holding the scope's scores epoch as of now.

    Taken before the skip's turn is loaded. A turn write of the prior chain
    turn that makes the loaded board stale bumps the epoch before it deletes
    the scope's row (``InferenceInvalidationService.invalidate_for_turn_write``),
    so a skip classified on that stale board either lands before the bump and
    is deleted, or is refused.
    """
    compute_scope = scores_compute_scope(scope)
    return ScoresEpochPersistGuard(
        ctx=ctx, scope=compute_scope, epoch=current_scores_epoch(ctx, compute_scope)
    )


def _store_admission_skip(
    ctx: AnalyticQueryContext,
    scope: ExportScope,
    immediate: tuple[dict[str, object], ...],
    *,
    guard: ScoresEpochPersistGuard,
) -> bool:
    """Write the admission-skip row when storage lacks one, then record the admission.

    A write ``guard`` refuses raises ``DiscardedWorkRefused`` and records nothing.
    """
    player_id = scope.player_id
    if player_id is None:
        return False
    services = resolve_scores_services(ctx)
    admission = ImmediateRowAdmission(events=immediate)
    written = False
    persistence = services.persistence
    if (
        persistence is not None
        and persistence.get_row(scope.game_id, scope.perspective, scope.turn, player_id) is None
    ):
        written = _persist_immediate_row_admission(
            persistence, scope, player_id, admission, query_context=ctx, guard=guard
        )
    ctx.record_ensure_ephemeral(ANALYTIC_ID, scope, admission)
    if written:
        ctx.invalidate_export_scope_cache(ANALYTIC_ID, scope)
    return True


def _persist_immediate_row_admission(
    persistence: InferenceRowPersistenceService,
    scope: ExportScope,
    player_id: int,
    admission: ImmediateRowAdmission,
    *,
    query_context: AnalyticQueryContext,
    guard: ScoresEpochPersistGuard,
) -> bool:
    """Write ImmediateRowAdmission to inference-row storage when missing; return whether written.

    ImmediateRowAdmission cheap terminals (the inference admission skip set)
    persist here so materialization probe and fleet ``turnEvidenceAtN`` see a
    closed terminal without relying on ensure-ephemeral.
    """
    wire_event = wire_complete_event_from_terminal_admission(admission)
    row = persisted_inference_row_from_wire_complete(wire_event)
    row = stamp_scoreboard_row_for_context(
        row,
        query_context,
        game_id=scope.game_id,
        perspective=scope.perspective,
        player_id=player_id,
    )
    # Establishing cheap terminal disk evidence must not fire fleet
    # invalidation: on_row_persisted would bump generation mid gap-fill
    # (FleetGapFillEpochInvalidated → 409 on sync table/map). Fleet sees
    # closed evidence on the next provenance resolve via get_row.
    return persistence.put_absent_row_guarded(
        scope.game_id,
        scope.perspective,
        scope.turn,
        player_id,
        row,
        guard=guard,
    )


def _hull_catalog_mask_branch(enabled_hull_ids: frozenset[int] | set[int]) -> dict[str, object]:
    return {"enabledHullIds": sorted(enabled_hull_ids)}


def build_scores_export_materialized_tree(
    resolved: ScoresExportResolved,
    scope: ExportScope,
    *,
    player_id: int,
    turn: TurnInfo,
) -> dict[str, Any]:
    """Materialize the full scores export value tree for one resolved snapshot.

    ``hullCatalogMask`` is resolved from the snapshot's own mask snapshot, the
    one its scores epoch (and so its scheduler ladder view) was formed from.
    """
    payload = resolved.payload
    tree: dict[str, Any] = {
        "meta": build_export_meta_branch(
            host_turn=scope.turn,
            search_status=resolved.decision.search_status,
            solutions_held=payload.solutions_held,
        ),
        "solutions": payload.solutions,
    }
    product = payload.product
    if product.status is not None:
        tree["status"] = product.status
    if product.placeholders is not None:
        tree["placeholders"] = product.placeholders
    if product.unexplained_military_delta_2x is not None:
        tree["unexplainedMilitaryDelta2x"] = product.unexplained_military_delta_2x
    if product.leftover is not None:
        tree["leftover"] = product.leftover
    if product.lattice_signatures is not None:
        tree["latticeSignatures"] = product.lattice_signatures
    if product.departure_receivers is not None:
        tree["departureReceivers"] = product.departure_receivers
    if product.donor_ledgers is not None:
        tree["donorLedgers"] = product.donor_ledgers
    if payload.diagnostics is not None:
        tree["diagnostics"] = payload.diagnostics
    tier_emissions = _tier_emissions_from_resolved(resolved)
    if tier_emissions is not None:
        tree["tierEmissions"] = tier_emissions

    resolved_mask = resolve_hull_catalog_mask(
        turn,
        player_id,
        user_enabled_hull_ids=resolved.snapshot.mask_snapshot.user_override,
    )
    tree["hullCatalogMask"] = _hull_catalog_mask_branch(resolved_mask.effective_enabled_hull_ids)
    return tree


def _tier_emissions_from_resolved(
    resolved: ScoresExportResolved,
) -> list[dict[str, object]] | None:
    """Compact per-tier emission ledger when available on the resolved snapshot."""
    persisted_row = resolved.snapshot.persisted_row
    if persisted_row is not None and persisted_row.tier_emissions:
        return list(persisted_row.tier_emissions)

    terminal = resolved.snapshot.resolved_terminal_admission()
    if terminal is not None:
        wire_event = wire_complete_event_from_terminal_admission(terminal)
        return tier_emissions_from_wire_complete(wire_event)

    match resolved.snapshot.scheduler:
        case CurrentLadder() as current:
            held = current.held_row_solve()
        case StaleLadder() | None:
            return None
    if held is None:
        return None
    emissions = compact_tier_emissions_from_step_diagnostics(held.step_diagnostics)
    return emissions or None


def materialize_scores_export_tree(ctx: AnalyticQueryContext, scope: ExportScope) -> dict[str, Any]:
    """The catalog's materialize: a 409 when the mask revision will not settle."""
    return _materialize_scores_export_tree(ctx, scope, over_cap=RevisionUnsettled.RAISE)


def _materialize_scores_export_tree(
    ctx: AnalyticQueryContext,
    scope: ExportScope,
    *,
    over_cap: RevisionUnsettled,
) -> dict[str, Any]:
    player_id = _scope_player_id(scope)
    turn = ctx.load_turn(scope.turn)
    if turn is None:
        raise ValidationError(f"Turn {scope.turn} is not stored")

    resolved = _scores_resolved(ctx, scope, player_id=player_id, over_cap=over_cap, turn=turn)
    return build_scores_export_materialized_tree(
        resolved,
        scope,
        player_id=player_id,
        turn=turn,
    )


EXPORT_CATALOG = AnalyticExportCatalog(
    analytic_id=ANALYTIC_ID,
    value_schema=EXPORT_VALUE_SCHEMA,
    path_prefix_scope_rules=PATH_PREFIX_SCOPE_RULES,
    ordering_semantics=ORDERING_SEMANTICS,
    ensure_dependencies=OFF_MODE_PRIOR_FLEET,
    ensure_dependencies_for=off_mode_ensure_dependencies,
    ensure_export=ensure_scores_export,
    materialize_export_tree=materialize_scores_export_tree,
    is_ensure_satisfied=is_scores_export_ensure_satisfied,
    is_in_progress=is_scores_export_in_progress,
    backfill_rewalks_satisfied_scope=True,
)
