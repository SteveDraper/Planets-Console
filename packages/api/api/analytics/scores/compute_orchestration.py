"""Scores analytic compute orchestrator registration surface."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from functools import partial
from typing import Any, assert_never

from api.analytics.export_context import AnalyticQueryContext, export_service_for
from api.analytics.export_dependency_walk import settings_for_ensure_scope
from api.analytics.export_types import ExportScope
from api.analytics.military_score_inference.durable_turn_evidence import (
    is_durable_turn_evidence_row_status,
)
from api.analytics.military_score_inference.inference_row_runner import (
    InferenceTierJobCallbacks,
    TierJobContinue,
    TierJobOutcome,
    TierJobRowComplete,
    run_inference_tier_job,
)
from api.analytics.military_score_inference.inference_scheduler import StepAdmission
from api.analytics.military_score_inference.inference_stream_domain_events import RowComplete
from api.analytics.military_score_inference.prior_turn_fleet_resolution import (
    PriorTurnFleetTorpResolution,
)
from api.analytics.military_score_inference.row_run import RowRun
from api.analytics.military_score_inference.search_effort import RowSearchEffort
from api.analytics.military_score_inference.stored_row_use import StoredRowUse, stored_row_use
from api.analytics.military_score_inference.tier_ladder import LadderRebuild, rebuild_tier_ladder
from api.analytics.off_mode_wire import (
    ON_WALK_WIRE_FIELD,
    copy_submission_open_fields,
    parse_off_mode_wire,
)
from api.analytics.scores.epoch import (
    current_scores_epoch,
    player_row_saves_held,
    scores_epoch_from,
)
from api.analytics.scores.export_services import ScoresExportContext, resolve_scores_services
from api.analytics.scores.exports import stored_closed_horwasp_skip
from api.analytics.scores.persist_guard import RowRunPersistRefused, TierRowPersistGuard
from api.analytics.scores.prior_fleet_resolution import resolve_prior_fleet_for_scores
from api.analytics.scores.tier_row_run_registry import (
    LadderSource,
    TierLadderStamp,
    claim_tier_ladder,
    get_row_run,
    get_tier_callbacks,
    take_pending_rebuild,
)
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute.profile import AnalyticComputeProfile, ComputeStepSpec
from api.compute.scope import (
    ComputeScope,
    compute_scope_to_export_scope,
)
from api.compute.submission_open import SubmissionOpen
from api.compute.wire import DependencyOutputs, StepResult
from api.concepts.accelerated_scoreboard import (
    first_reliable_accelerated_scoreboard_turn,
    is_accelerated_backfill_scoreboard_turn,
)
from api.evidence_losses import EMPTY_EVIDENCE_WATCH, EvidenceWatch
from api.exceptions import ScoresTierOutcomeError, ValidationError

SCORES_MATERIALIZE = "materialize"
SCORES_TIER_SOLVE = "tier_solve"
SCORES_TIER_SOLVE_PROFILE_INDEX = 1

logger = logging.getLogger(__name__)

# The ``TierLadderStamp`` of a tier step's ladder claim, carried from its job
# wire to its persist.
LADDER_STAMP_WIRE_FIELD = "ladderStamp"

SCORES_COMPUTE_PROFILE = AnalyticComputeProfile(
    steps=(
        ComputeStepSpec(step_kind=SCORES_MATERIALIZE, backend="inline"),
        ComputeStepSpec(
            step_kind=SCORES_TIER_SOLVE,
            backend="thread",
        ),
    ),
    # REST table is a TurnInfo projection. Inference ensure/stream is a
    # different caller; routing table GET through ensure would wait on
    # fleet@(N-1) and turn scores into a gap-fill barrier.
    route_table_map=False,
)


def build_scores_materialize_job_wire(
    scope: ComputeScope,
    *,
    dependency_outputs: DependencyOutputs,
    ctx: AnalyticQueryContext,
    submission_open: SubmissionOpen,
    execution_generation: int,
    is_execution_live: Callable[[], bool],
    **_kwargs: object,
) -> dict[str, Any]:
    """Materialize scores export tree on the orchestration plane.

    The row this node admits is registered for this execution to run; nothing
    is submitted.
    """
    from api.analytics.scores.exports import (
        RevisionUnsettled,
        _materialize_scores_export_tree,
        admit_scores_export_work,
    )

    del dependency_outputs
    export_scope = compute_scope_to_export_scope(scope)
    # Admit only -- never ensure_scope / wait. Fleet deps are already terminal on the DAG.
    admit_scores_export_work(
        ctx,
        export_scope,
        step=StepAdmission(execution_generation, is_execution_live),
        backfill_earlier_turns=submission_open.backfill_earlier_turns,
    )
    tree = _materialize_scores_export_tree(
        ctx, export_scope, over_cap=RevisionUnsettled.RETURN_LAST
    )
    return {"exportTree": tree}


def build_scores_tier_solve_job_wire(
    scope: ComputeScope,
    *,
    dependency_outputs: DependencyOutputs,
    ctx: AnalyticQueryContext,
    submission_open: SubmissionOpen,
    execution_generation: int,
    is_execution_live: Callable[[], bool],
    **_kwargs: object,
) -> dict[str, Any]:
    """Assemble the in-process job wire for one scores inference tier step.

    Horwasp production is not modeled. That classification writes the skip row
    and returns the evidence-closed sentinel before the ladder claim, fleet
    resolution, or the satisfaction probe. The persisted row is the mark
    fleet's materialization probe reads.

    Other skip sentinels (``runId: None``, ``evidenceClosed: True``) are allowed
    only when turn evidence is already closed (persisted / durable terminal under
    the same materialization probe fleet uses). Admission skips (full alliance,
    viewpoint owner, dead, no prior turn) close that evidence because admit
    rewrites the skip row when it is missing; they do not need a ``RowRun``.

    Invariant: when ensure is satisfied and evidence is still open, this dispatch
    must attach a ``runId`` from the tier registry. Parking on ``{runId: None}``
    with open evidence is forbidden -- that state has no armed wake publisher and
    hung dependents (Birds hang). Raise instead. A hull mask revision that keeps
    moving through admit's retries can also reach this branch: admit returns its
    last result, the second claim finds no run, and the node fails.

    The RowRun comes from ``claim_tier_ladder``, one registry operation that
    chooses the run, stamps it with this node execution and the scores epoch,
    hands it an unfinished ladder another run for the scope held, and retires
    every other run for the scope. A continuation whose stream closed
    mid-ladder resumes its own ``DETACHED`` run. With no run to claim, the
    admit runs outside the registry lock and the ladder is claimed again.
    After the claim, the scheduler forgets the retired runs and, on a
    hand-over, the claimed run's stream gets the moved ladder's held solutions
    without an inference evidence announcement. After the claim, one assignment
    replaces ``session.prior_fleet`` on the claimed run, which is what its tier
    step reads. The ladder is not touched.

    A claimed run gets the evidence-closed sentinel too when the row stored for
    its scope is one it should show (``stored_row_use``), so a better row is
    never solved over. The question waits for a save already past its own claim
    question. A run that has started its ladder is not asked again: the answer
    was to solve, and no older save can land after it was given. Until then
    each claim asks, since the orchestrator may have discarded the last answer.

    A claim for an execution that ended while its wire was being built raises
    ``ComputeExecutionEndedError`` and changes nothing; the orchestrator
    ignores the failed build of an ended execution.

    The wire carries ``onWalk`` from the node's submission open, so the persist
    it produces classifies stamp versus bump by this execution's walk
    membership, and ``ladderStamp``, the claim that persist must still hold.
    """
    export_scope = _export_scope_for_compute(scope)
    if export_scope is None:
        raise ValueError("scores tier_solve requires concrete scores scope")

    horwasp_skip = _horwasp_evidence_closed_skip_wire(ctx, scope, export_scope)
    if horwasp_skip is not None:
        return horwasp_skip

    backfill_earlier_turns = submission_open.backfill_earlier_turns
    claim_epoch, mask_snapshot = scores_epoch_from(resolve_scores_services(ctx), scope)
    claim_ladder = partial(
        claim_tier_ladder,
        scope,
        execution_generation=execution_generation,
        rebuild=LadderRebuild(user_override=mask_snapshot.user_override, scores_epoch=claim_epoch),
        is_execution_live=is_execution_live,
    )
    claim = claim_ladder()
    ensure_satisfied = True
    if claim is None:
        # Materialize already admits; re-admit covers tier_solve entry submits and
        # races where the stream has not registered yet but admit can still schedule.
        from api.analytics.scores.exports import admit_scores_export_work

        ensure_satisfied = admit_scores_export_work(
            ctx,
            export_scope,
            step=StepAdmission(execution_generation, is_execution_live),
            backfill_earlier_turns=backfill_earlier_turns,
        )
        claim = claim_ladder()
    if claim is None:
        if ScoresPersistencePolicy().is_satisfied(ctx, scope):
            return _evidence_closed_skip_wire(scope)
        raise RuntimeError(
            "scores tier_solve invariant broken: ensure "
            f"{'satisfied' if ensure_satisfied else 'unsatisfied'} but no attachable "
            f"RowRun while turn evidence is still open "
            f"(game_id={scope.game_id}, perspective={scope.perspective}, "
            f"turn={scope.turn}, player_id={scope.player_id})"
        )
    run = claim.run
    scheduler = resolve_scores_services(ctx).scheduler
    scheduler.forget_runs(claim.retired_run_ids)
    if claim.source is not LadderSource.CONTINUED and _is_run_overtaken(ctx, scope, run):
        return _evidence_closed_skip_wire(scope)
    if claim.source is LadderSource.HANDED_OVER:
        scheduler.deliver_held_solutions_to_stream(run.session)

    turn = ctx.load_turn(export_scope.turn)
    if turn is None or export_scope.player_id is None:
        prior_fleet = PriorTurnFleetTorpResolution(
            overlay=None,
            input_status="pending",
        )
    else:
        prior_fleet = resolve_prior_fleet_for_scores(
            ctx,
            game_id=scope.game_id,
            perspective=scope.perspective,
            turn_number=export_scope.turn,
            player_id=export_scope.player_id,
            turn=turn,
            dependency_outputs=dependency_outputs,
            backfill_earlier_turns=backfill_earlier_turns,
        )
    run.session.prior_fleet = prior_fleet

    return {
        "runId": run.run_id,
        "gameId": scope.game_id,
        "perspective": scope.perspective,
        "turn": scope.turn,
        "playerId": scope.player_id,
        ON_WALK_WIRE_FIELD: submission_open.on_walk,
        LADDER_STAMP_WIRE_FIELD: claim.stamp,
    }


def _is_run_overtaken(ctx: AnalyticQueryContext, scope: ComputeScope, run: RowRun) -> bool:
    """Whether the row stored for ``scope`` is one ``run`` should show instead of solving.

    Asked after ``run``'s claim, which refuses every save that has not yet
    asked its claim question. The stored row is read under the hold such a save
    writes in, so one already past that question is waited for and no older save
    can land after the read.
    """
    services = resolve_scores_services(ctx)
    if services.persistence is None:
        return False
    with player_row_saves_held(services, scope):
        stored = services.persistence.get_row(
            scope.game_id, scope.perspective, scope.turn, scope.player_id
        )
    if stored is None:
        return False
    use = stored_row_use(
        stored,
        run.search_effort_level,
        ctx,
        run.session.turn,
        game_id=scope.game_id,
        perspective=scope.perspective,
        player_id=scope.player_id,
    )
    return use is StoredRowUse.SHOW


def _evidence_closed_skip_wire(scope: ComputeScope) -> dict[str, Any]:
    """Tier wire that completes with no CP-SAT once turn evidence is closed."""
    return {
        "runId": None,
        "evidenceClosed": True,
        "gameId": scope.game_id,
        "perspective": scope.perspective,
        "turn": scope.turn,
        "playerId": scope.player_id,
    }


def _horwasp_evidence_closed_skip_wire(
    ctx: AnalyticQueryContext,
    scope: ComputeScope,
    export_scope: ExportScope,
) -> dict[str, Any] | None:
    """Return the skip wire once a Horwasp row is stored, before any solve work.

    Fleet finalization reads the persisted inference row and ignores the
    in-memory admission. The stored-row rule is ``closed_horwasp_skip_row``.
    """
    if stored_closed_horwasp_skip(ctx, export_scope) is None:
        return None
    return _evidence_closed_skip_wire(scope)


def run_scores_materialize(job_wire: dict[str, Any]) -> StepResult:
    """Inline scores materialize then continue into ``tier_solve`` on the same node.

    Fleet finalization PersistDeferred-depends on same-turn scores evidence.
    Completing after materialize alone unlocked finalization before inference
    solutions existed; continuing keeps the scores node non-terminal until
    tier_solve finishes (or skips when no RowRun is needed).

    The export tree is carried as the continue payload so no-work skip paths still
    leave a dependency ``result_wire`` for fleet dispatch.
    """
    export_tree = job_wire["exportTree"]
    return StepResult(outcome="continue", payload=export_tree)


def tier_job_outcome_to_step_result(
    run: RowRun,
    outcome: TierJobOutcome,
    job_wire: Mapping[str, Any],
) -> StepResult:
    """Map one inference tier job outcome to an orchestrator step result.

    A continuation re-queues ``tier_solve``; the runner has already advanced the
    ladder. A terminal persists and completes the scores node. A terminal whose
    status does not close turn evidence breaks the tier job contract and raises
    :class:`ScoresTierOutcomeError`, which fails the node. A row payload copies
    the submission open fields ``job_wire`` carries.
    """
    match outcome:
        case TierJobContinue():
            return StepResult(outcome="continue")
        case TierJobRowComplete(row_complete=row_complete):
            status = row_complete.wire_payload.status
            if not is_durable_turn_evidence_row_status(status):
                raise ScoresTierOutcomeError(run_id=run.run_id, status=status)
            return StepResult(
                outcome="persist",
                payload=_tier_persist_payload(run, row_complete, job_wire),
            )
    assert_never(outcome)


def run_scores_tier_solve(job_wire: dict[str, Any]) -> StepResult:
    """Run one scores inference tier step and return an explicit orchestrator outcome."""
    run_id = job_wire.get("runId")
    if run_id is None:
        if job_wire.get("evidenceClosed") is True:
            # Skip sentinel from ``build_scores_tier_solve_job_wire`` when turn
            # evidence is already closed -- no CP-SAT.
            return StepResult(outcome="complete")
        raise RuntimeError(
            "scores tier_solve received open-evidence wait wire without runId; "
            "wire build must attach a RowRun or emit evidenceClosed skip"
        )
    if not isinstance(run_id, str):
        raise TypeError("scores tier_solve job wire requires string runId")
    run = get_row_run(run_id)
    if run is None:
        # The claimed run was retired between wire build and this step (a peer
        # claim, a cancel before its abort, a scheduler clear). Continuing runs
        # wire build again, which re-claims, admits, skips on closed evidence or
        # raises, so the node moves on without anything having to wake it.
        logger.info("scores tier_solve missing_row_run %s: continuing to rebuild the wire", run_id)
        return StepResult(outcome="continue")

    callbacks = get_tier_callbacks(run_id)
    if callbacks is None:
        callbacks = InferenceTierJobCallbacks(
            emit_tier_started_progress=lambda: None,
            emit_progress=lambda: None,
            emit_held_solutions=lambda: None,
        )
    with run.tier_lock:
        # First, before the tier job's cancel and segment checks, so an old
        # ladder's exhausted segments cannot complete the row.
        rebuild = take_pending_rebuild(run)
        if rebuild is not None:
            run.ladder = rebuild_tier_ladder(run.session, run.ladder, rebuild)
        outcome = run_inference_tier_job(run, callbacks)
        # Still under the lock: a row's payload reads the ladder that solved it.
        return tier_job_outcome_to_step_result(run, outcome, job_wire)


def _tier_persist_payload(
    run: RowRun,
    row_complete: RowComplete,
    job_wire: Mapping[str, Any],
) -> dict[str, object]:
    """Build the persist payload for a row complete from its job wire and its run's ladder.

    A wire without a ladder stamp (the tier-solve probe never claims) leaves it
    off the payload, so persist rejects it.
    """
    payload: dict[str, object] = {
        "runId": run.run_id,
        "rowComplete": row_complete,
        "searchEffort": run.ladder.ladder_state.row_search_effort(),
        "improvesStoredRow": run.session.improves_stored_row,
    }
    if LADDER_STAMP_WIRE_FIELD in job_wire:
        payload[LADDER_STAMP_WIRE_FIELD] = job_wire[LADDER_STAMP_WIRE_FIELD]
    copy_submission_open_fields(job_wire, payload)
    return payload


def settled_scores_result_wire(result_wire: object) -> dict[str, object]:
    """Keep the run id, which decides whether a later submit joins the finished node.

    The row result, with its action catalog, goes to the outcome listeners and
    storage. Dependents read scores from storage.
    """
    run_id = result_wire.get("runId") if isinstance(result_wire, dict) else None
    return {} if run_id is None else {"runId": run_id}


class ScoresPersistencePolicy:
    """Orchestrator persistence hooks for per-player scores inference scopes."""

    def is_satisfied(self, ctx: AnalyticQueryContext, scope: ComputeScope) -> bool:
        """True when scores@N has terminal evidence (not merely a scheduled RowRun)."""
        from api.analytics.scores.exports import is_scores_export_turn_evidence_closed

        export_scope = _export_scope_for_compute(scope)
        if export_scope is None:
            return False
        return is_scores_export_turn_evidence_closed(ctx, export_scope)

    def satisfied_result_wire(
        self,
        ctx: AnalyticQueryContext,
        scope: ComputeScope,
    ) -> None:
        """None: scores has no cheap rowComplete wire; the stream uses admission."""
        del ctx, scope
        return None

    def persist(
        self,
        ctx: AnalyticQueryContext,
        scope: ComputeScope,
        result_wire: object,
    ) -> None:
        """Write the row a tier step solved, while the step's ladder claim is current.

        The guard asks inside the player's row-save lock. A save whose claim is
        no longer current writes nothing and returns; a stale scores epoch
        raises ``DiscardedWorkRefused``.
        """
        if not isinstance(result_wire, dict):
            raise TypeError(
                f"scores persist result wire must be dict, got {type(result_wire).__name__}"
            )
        row_complete = result_wire.get("rowComplete")
        if not isinstance(row_complete, RowComplete):
            raise TypeError("scores persist result wire missing RowComplete payload")
        search_effort = result_wire.get("searchEffort")
        if not isinstance(search_effort, RowSearchEffort):
            raise TypeError("scores persist result wire missing RowSearchEffort")
        improves_stored_row = result_wire.get("improvesStoredRow")
        if not isinstance(improves_stored_row, bool):
            raise TypeError("scores persist result wire missing boolean improvesStoredRow")
        # Walk membership of the producing execution, carried from its job wire.
        on_walk = parse_off_mode_wire(result_wire).on_walk
        if on_walk is None:
            raise ValidationError(
                f"scores persist result wire requires boolean {ON_WALK_WIRE_FIELD}"
            )
        # The step's ladder claim, carried from its job wire.
        ladder_stamp = result_wire.get(LADDER_STAMP_WIRE_FIELD)
        if not isinstance(ladder_stamp, TierLadderStamp):
            raise ValidationError(
                f"scores persist result wire requires a TierLadderStamp {LADDER_STAMP_WIRE_FIELD}"
            )

        export_scope = _export_scope_for_compute(scope)
        if export_scope is None or export_scope.player_id is None:
            return

        services = resolve_scores_services(ctx)
        if services.persistence is None:
            return

        try:
            services.persistence.persist_row_complete_guarded(
                row_complete,
                guard=TierRowPersistGuard(ctx=ctx, scope=scope, stamp=ladder_stamp),
                game_id=export_scope.game_id,
                perspective=export_scope.perspective,
                host_turn=export_scope.turn,
                player_id=export_scope.player_id,
                query_context=ctx,
                on_walk=on_walk,
                search_effort=search_effort,
                rerun_run_id=ladder_stamp.run_id if improves_stored_row else None,
            )
        except RowRunPersistRefused:
            # A cancelled, retired or replaced run saves nothing, silently: a
            # stale scores epoch is what re-queues a node that is still live.
            return

    def invalidation_generation(self, ctx: AnalyticQueryContext, scope: ComputeScope) -> int:
        return current_scores_epoch(ctx, scope)

    def watch_evidence(self, ctx: AnalyticQueryContext, root_scope: ComputeScope) -> EvidenceWatch:
        """Watch the stored rows that can answer for the root's own turn.

        They are the root's own row and, on an accelerated turn filled from it, the
        first reliable turn's row. Rows of other turns are left out: no plan
        depends on one.
        """
        services = export_service_for(ctx, SCORES_ANALYTIC_ID, ScoresExportContext)
        export_scope = _export_scope_for_compute(root_scope)
        if services is None or services.persistence is None or export_scope is None:
            return EMPTY_EVIDENCE_WATCH
        host_turns = [export_scope.turn]
        settings = settings_for_ensure_scope(ctx, export_scope)
        if settings is not None and is_accelerated_backfill_scoreboard_turn(
            export_scope.turn, settings
        ):
            host_turns.append(first_reliable_accelerated_scoreboard_turn(settings))
        return services.persistence.evidence_losses.watch(
            *(
                (export_scope.game_id, export_scope.perspective, turn, export_scope.player_id)
                for turn in host_turns
            )
        )


def _export_scope_for_compute(scope: ComputeScope) -> ExportScope | None:
    if scope.player_id == "*" or not isinstance(scope.player_id, int):
        return None
    if scope.turn == "*" or not isinstance(scope.turn, int):
        return None
    if scope.perspective == "*" or not isinstance(scope.perspective, int):
        return None
    return ExportScope(
        game_id=scope.game_id,
        perspective=scope.perspective,
        turn=scope.turn,
        player_id=scope.player_id,
    )


SCORES_PERSISTENCE_POLICY = ScoresPersistencePolicy()
