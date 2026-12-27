"""Fleet analytic compute orchestrator registration surface."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from api.analytics.export_context import AnalyticQueryContext
from api.analytics.fleet.constants import FLEET_MATERIALIZATION_VERSION
from api.analytics.fleet.eliminated_player import fleet_player_eliminated_at_turn
from api.analytics.fleet.injected_services import (
    FleetComputeServices,
    lookup_fleet_compute_services,
    resolve_fleet_services,
)
from api.analytics.fleet.off_mode_persist import (
    job_player_epoch,
    observation_merge_generation,
    refuse_stale_fleet_epoch,
)
from api.analytics.fleet.serialization import (
    PERSISTED_LEDGER_WIRE_FIELD,
    persisted_ledger_paint_to_result_wire,
    persisted_ledger_player_id_from_json,
)
from api.analytics.fleet.turn_context import FleetTurnContext
from api.analytics.fleet.types import PersistedFleetLedger, PersistedLedgerPaint
from api.analytics.off_mode_wire import parse_off_mode_wire, stamp_submission_open
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute.persistence import PersistDependencyRecovery
from api.compute.profile import AnalyticComputeProfile, ComputeStepSpec
from api.compute.scope import (
    WILDCARD,
    ComputeScope,
    compute_scope_to_export_scope,
)
from api.compute.submission_open import SubmissionOpen
from api.compute.wire import DependencyOutputs
from api.concepts.accelerated_scoreboard import prior_chain_turn
from api.evidence_losses import EMPTY_EVIDENCE_WATCH, EvidenceWatch
from api.models.game import GameSettings

if TYPE_CHECKING:
    from api.compute.orchestrator import ComputeOrchestrator
    from api.models.game import TurnInfo


FLEET_OBSERVATION_LEG = "observation_leg"
FLEET_FINALIZATION_LEG = "finalization_leg"

# Two-phase fleet materialization:
# 1. Observation carries no ledger. Persist copies the prior stored now,
#    matches this turn's sightings once, and writes the approximate file
#    (never ensure-final).
# 2. Finalization replaces that file once the same-turn scoreboard is terminal.

FLEET_COMPUTE_PROFILE = AnalyticComputeProfile(
    steps=(
        ComputeStepSpec(step_kind=FLEET_OBSERVATION_LEG, backend="thread"),
        ComputeStepSpec(step_kind=FLEET_FINALIZATION_LEG, backend="inline"),
    ),
)


def _fleet_prior_turn(
    scope: ComputeScope,
    *,
    settings: GameSettings,
) -> int | None:
    """Turn whose stored ledger is the prior, or None at the ensure baseline."""
    if scope.turn == WILDCARD or not isinstance(scope.turn, int):
        return None
    return prior_chain_turn(settings, scope.turn)


def build_fleet_observation_leg_job_wire(
    scope: ComputeScope,
    *,
    dependency_outputs: DependencyOutputs,
    ctx: AnalyticQueryContext,
    submission_open: SubmissionOpen,
    **_kwargs: object,
) -> dict[str, Any]:
    """Assemble a serializable job wire for one fleet observation leg."""
    return build_fleet_materialization_leg_job_wire(
        scope,
        dependency_outputs=dependency_outputs,
        ctx=ctx,
        submission_open=submission_open,
    )


def build_fleet_materialization_leg_job_wire(
    scope: ComputeScope,
    *,
    dependency_outputs: DependencyOutputs,
    ctx: AnalyticQueryContext,
    submission_open: SubmissionOpen,
    **_kwargs: object,
) -> dict[str, Any]:
    """Assemble a serializable job wire for one fleet observation leg.

    The leg does not carry a ledger. Observation persist loads the prior from
    fleet storage at write time. This builder does not resolve provenance:
    that probe exists to compute turnEvidenceAtN, which observation persist
    forces false.
    """
    del dependency_outputs
    if scope.player_id == WILDCARD or not isinstance(scope.player_id, int):
        raise ValueError("fleet materialization leg requires concrete player_id")
    if scope.turn == WILDCARD or not isinstance(scope.turn, int):
        raise ValueError("fleet materialization leg requires concrete turn")

    export_scope = compute_scope_to_export_scope(scope)
    turn = ctx.load_turn(export_scope.turn)
    if turn is None:
        raise ValueError(f"stored turn {export_scope.turn} is required for fleet materialization")

    player_id = scope.player_id
    if fleet_player_eliminated_at_turn(turn, player_id):
        wire = _eliminated_fleet_job_wire(scope, player_id=player_id, ctx=ctx)
    else:
        services = resolve_fleet_services(ctx)
        wire = {
            "gameId": scope.game_id,
            "perspective": scope.perspective,
            "playerId": player_id,
            "materializeTurn": scope.turn,
            "playerInvalidationGeneration": services.persistence.player_invalidation_generation(
                scope.game_id,
                scope.perspective,
                player_id,
            ),
        }
    stamp_submission_open(wire, scope, submission_open)
    return wire


def _eliminated_fleet_job_wire(
    scope: ComputeScope,
    *,
    player_id: int,
    ctx: AnalyticQueryContext,
) -> dict[str, Any]:
    """Job wire for an eliminated player: flag only, no ledger.

    Observation persist writes the empty non-final ledger from the flag.
    Finalization persist rebuilds the empty final ledger from the loaded turn.
    The epoch is the player's current invalidation generation. There is no
    default generation.
    """
    services = resolve_fleet_services(ctx)
    return {
        "gameId": scope.game_id,
        "perspective": scope.perspective,
        "playerId": player_id,
        "materializeTurn": scope.turn,
        "eliminatedAtTurn": True,
        "playerInvalidationGeneration": services.persistence.player_invalidation_generation(
            scope.game_id,
            scope.perspective,
            player_id,
        ),
    }


def build_fleet_finalization_leg_job_wire(
    scope: ComputeScope,
    *,
    dependency_outputs: DependencyOutputs,
    ctx: AnalyticQueryContext,
    node_result_wire: object | None,
    submission_open: SubmissionOpen,
    **_kwargs: object,
) -> dict[str, Any]:
    """Pass the observation continue wire into the inline finalization leg."""
    del dependency_outputs
    if not isinstance(node_result_wire, dict):
        raise RuntimeError("fleet finalization leg requires observation result wire on node")
    if scope.player_id == WILDCARD or not isinstance(scope.player_id, int):
        raise ValueError("fleet finalization leg requires concrete player_id")
    payload = dict(node_result_wire)
    services = resolve_fleet_services(ctx)
    payload["playerInvalidationGeneration"] = services.persistence.player_invalidation_generation(
        scope.game_id,
        scope.perspective,
        scope.player_id,
    )
    stamp_submission_open(payload, scope, submission_open)
    return payload


def scores_evidence_recovery(scope: ComputeScope) -> PersistDependencyRecovery:
    """The dependency a fleet persist defers on while same-turn scores evidence is open.

    It recreates the scores solve of the same game, perspective, turn,
    player and parameters as the fleet ``scope`` from its ``tier_solve``
    step; the orchestrator grafts that scope onto the fleet node.
    """
    return PersistDependencyRecovery(
        dependency_scope=ComputeScope(
            analytic_id=SCORES_ANALYTIC_ID,
            game_id=scope.game_id,
            perspective=scope.perspective,
            turn=scope.turn,
            player_id=scope.player_id,
            parameters=scope.parameters,
        ),
        step_kind="tier_solve",
    )


class FleetPersistencePolicy:
    """Orchestrator persistence hooks for per-player fleet ledger scopes.

    Observation persist writes the approximate fleet. Finalization replaces
    that file when the same-turn scoreboard is terminal, and leaves it in place
    when the scoreboard row is not. The stored ledger is written back onto
    ``result_wire["persistedLedgerWire"]`` so listeners and in-run priors see
    the file, not the step's pre-persist payload.
    """

    def is_satisfied(self, ctx: AnalyticQueryContext, scope: ComputeScope) -> bool:
        if scope.player_id == WILDCARD or not isinstance(scope.player_id, int):
            return False
        if scope.turn == WILDCARD or not isinstance(scope.turn, int):
            return False
        services = resolve_fleet_services(ctx)
        return services.persistence.has_final_ledger(
            scope.game_id,
            scope.perspective,
            scope.turn,
            scope.player_id,
        )

    def satisfied_result_wire(
        self,
        ctx: AnalyticQueryContext,
        scope: ComputeScope,
    ) -> dict[str, object] | None:
        """The durable final ledger's wire, or None when the stored ledger is not final."""
        if scope.player_id == WILDCARD or not isinstance(scope.player_id, int):
            return None
        if scope.turn == WILDCARD or not isinstance(scope.turn, int):
            return None
        services = resolve_fleet_services(ctx)
        persisted = services.persistence.get_ledger(
            scope.game_id,
            scope.perspective,
            scope.turn,
            scope.player_id,
        )
        if persisted is None or not services.persistence.ledger_is_ensure_final(
            scope.game_id,
            scope.perspective,
            scope.turn,
            scope.player_id,
            persisted,
        ):
            return None
        return persisted_ledger_paint_to_result_wire(
            PersistedLedgerPaint(stored=persisted, evidence_gaps=frozenset())
        )

    def persist(
        self,
        ctx: AnalyticQueryContext,
        scope: ComputeScope,
        result_wire: object,
    ) -> Callable[[], None] | None:
        if not isinstance(result_wire, dict):
            raise TypeError(f"fleet result wire must be dict, got {type(result_wire).__name__}")
        persist_leg = result_wire.get("fleetPersistLeg")
        if persist_leg == "observation":
            return self._persist_observation(ctx, scope, result_wire)
        return self._persist_finalization(ctx, scope, result_wire)

    def _stored_prior(
        self,
        services: FleetComputeServices,
        scope: ComputeScope,
        turn: TurnInfo,
    ) -> tuple[PersistedFleetLedger | None, bool]:
        """Prior ledger stored now, and whether that file is ensure-final.

        A missing prior is not created. The boolean is false when the file is
        absent. Callers then copy the in-memory ensure baseline.
        """
        if not isinstance(scope.player_id, int):
            raise ValueError("fleet prior load requires concrete player_id")
        prior_turn = _fleet_prior_turn(scope, settings=turn.settings)
        if prior_turn is None:
            return None, False
        prior = services.persistence.get_ledger(
            scope.game_id,
            scope.perspective,
            prior_turn,
            scope.player_id,
        )
        if prior is None:
            return None, False
        return prior, services.persistence.ledger_is_ensure_final(
            scope.game_id,
            scope.perspective,
            prior_turn,
            scope.player_id,
            prior,
        )

    def _persist_observation(
        self,
        ctx: AnalyticQueryContext,
        scope: ComputeScope,
        result_wire: dict[str, object],
    ) -> Callable[[], None] | None:
        """Copy the prior stored now, match sightings once, and save.

        The observation job does not carry a ledger. A prior written after the
        job was built is the one folded. A missing prior is not created.
        turnEvidenceAtN stays false, so this write does not wake the
        ensure-final side channel.
        """
        from api.analytics.fleet.approximate_fleet import approximate_fleet_ledger
        from api.analytics.fleet.chain import ensure_fleet_baseline_for_player
        from api.analytics.fleet.fleet_table_stream_scheduler import publish_saved_host_turn_ledger
        from api.analytics.fleet.materialization_provenance import fleet_prior_ledger_at_n_minus_1
        from api.analytics.fleet.types import FleetAcquisitionLedger, FleetMaterializationProvenance

        services = resolve_fleet_services(ctx)
        if scope.player_id == WILDCARD or not isinstance(scope.player_id, int):
            raise ValueError("fleet observation persist requires concrete player_id")
        if scope.turn == WILDCARD or not isinstance(scope.turn, int):
            raise ValueError("fleet observation persist requires concrete turn")
        fields = parse_off_mode_wire(result_wire)
        refuse_stale_fleet_epoch(services, scope, fields)
        job_epoch = job_player_epoch(fields)

        turn = ctx.load_turn(scope.turn)
        eliminated = result_wire.get("eliminatedAtTurn") is True or (
            turn is not None and fleet_player_eliminated_at_turn(turn, scope.player_id)
        )
        if eliminated:
            # Flag only. Do not fold a prior, and do not mark the file final.
            persisted = PersistedFleetLedger(
                ledger=FleetAcquisitionLedger(player_id=scope.player_id),
                provenance=FleetMaterializationProvenance(),
            )
        else:
            if turn is None:
                raise ValueError(f"stored turn {scope.turn} is required for fleet persist")
            prior, prior_is_ensure_final = self._stored_prior(services, scope, turn)
            if prior is not None:
                source_ledger = prior.ledger
            else:
                source_ledger = ensure_fleet_baseline_for_player(
                    scope.game_id,
                    scope.perspective,
                    turn,
                    scope.player_id,
                )
            persisted = PersistedFleetLedger(
                ledger=approximate_fleet_ledger(
                    source_ledger,
                    FleetTurnContext.build(turn, services),
                    perspective=scope.perspective,
                ),
                provenance=FleetMaterializationProvenance(
                    turn_evidence_at_n=False,
                    prior_ledger_at_n_minus_1=fleet_prior_ledger_at_n_minus_1(
                        materialize_turn=scope.turn,
                        settings=turn.settings,
                        prior_is_ensure_final=prior_is_ensure_final,
                    ),
                ),
            )
        put_result = services.persistence.put_ledger(
            scope.game_id,
            scope.perspective,
            scope.turn,
            scope.player_id,
            persisted,
            defer_ledger_persisted_notification=True,
            evidence_generation=observation_merge_generation(services, scope, fields),
            expected_player_epoch=job_epoch,
        )
        result_wire.update(persisted_ledger_paint_to_result_wire(put_result.paint))
        if eliminated:
            return None
        publish_saved_host_turn_ledger(
            game_id=scope.game_id,
            perspective=scope.perspective,
            turn_number=scope.turn,
            player_id=scope.player_id,
            persisted=put_result.stored,
            evidence_gaps=put_result.evidence_gaps,
        )
        if fields.catch_up:
            # Planned hops write the turns before the open turn. This hop does
            # not walk later files, so it leaves the open turn's file unread.
            return None
        return self._refresh_following_callback(
            services,
            scope,
            job_epoch,
            fields.open_turn,
        )

    def _persist_finalization(
        self,
        ctx: AnalyticQueryContext,
        scope: ComputeScope,
        result_wire: dict[str, object],
    ) -> Callable[[], None] | None:
        from api.analytics.fleet.materialization_provenance import (
            resolve_fleet_materialization_provenance,
        )

        if not isinstance(result_wire, dict):
            raise TypeError(f"fleet result wire must be dict, got {type(result_wire).__name__}")
        persisted_wire = result_wire.get(PERSISTED_LEDGER_WIRE_FIELD)
        if not isinstance(persisted_wire, dict):
            raise TypeError(f"fleet result wire missing {PERSISTED_LEDGER_WIRE_FIELD} object")
        wire_player_id = persisted_ledger_player_id_from_json(persisted_wire)
        services = resolve_fleet_services(ctx)
        if scope.player_id == WILDCARD or not isinstance(scope.player_id, int):
            raise ValueError("fleet persist requires concrete player_id")
        if scope.turn == WILDCARD or not isinstance(scope.turn, int):
            raise ValueError("fleet persist requires concrete turn")
        if wire_player_id != scope.player_id:
            raise ValueError("fleet persist ledger player does not match scope")
        fields = parse_off_mode_wire(result_wire)
        refuse_stale_fleet_epoch(services, scope, fields)
        job_epoch = job_player_epoch(fields)

        turn = ctx.load_turn(scope.turn)
        if turn is None:
            raise ValueError(f"stored turn {scope.turn} is required for fleet persist")

        if fleet_player_eliminated_at_turn(turn, scope.player_id):
            return self._persist_eliminated_empty(
                ctx,
                scope,
                result_wire,
                turn,
                expected_player_epoch=job_epoch,
            )
        if fields.catch_up:
            # Observation already merged the refreshed prior. Do not read this
            # turn's stored scoreboard and do not schedule a solve.
            return None
        turn_context = FleetTurnContext.build(turn, services)

        prior_on_disk, prior_is_ensure_final = self._stored_prior(services, scope, turn)
        provenance = resolve_fleet_materialization_provenance(
            materialize_turn=scope.turn,
            prior_is_ensure_final=prior_is_ensure_final,
            turn_context=turn_context,
            player_id=scope.player_id,
            game_id=scope.game_id,
            perspective=scope.perspective,
            turns=services,
            inference_materialization=services.inference_materialization,
        )

        if not provenance.turn_evidence_at_n:
            # Same-turn scores evidence is still open. Persisting and completing the
            # fleet node would unlock dependents and leave a non-final ledger with no
            # automatic rematerialization (empty scores complete hang fingerprint).
            # PersistDependencyRecovery is the sole reopen mechanism here: the
            # orchestrator's persist-deferred recovery always recreates the scores
            # scope with a force_fresh submit from tier_solve, which refreshes
            # waiting_deps / absent / terminal nodes alike. Do not also submit
            # scores from here -- that would be a second encoding of the same
            # reopen policy.
            from api.errors import FleetScoresEvidenceOpenError

            raise FleetScoresEvidenceOpenError(
                f"fleet persist refused for game {scope.game_id} perspective "
                f"{scope.perspective} player {scope.player_id} turn {scope.turn}: "
                "scores turn evidence is not closed",
                recovery=scores_evidence_recovery(scope),
            )

        from api.analytics.fleet.approximate_fleet import terminal_fleet_ledger
        from api.analytics.fleet.chain import ensure_fleet_baseline_for_player

        if prior_on_disk is not None:
            prior_ledger = prior_on_disk.ledger
        else:
            prior_ledger = ensure_fleet_baseline_for_player(
                scope.game_id,
                scope.perspective,
                turn,
                scope.player_id,
            )
        ledger = terminal_fleet_ledger(
            prior_ledger,
            turn_context,
            game_id=scope.game_id,
            perspective=scope.perspective,
            inference_materialization=services.inference_materialization,
        )
        return self._commit_living_final(
            services,
            scope,
            result_wire,
            PersistedFleetLedger(
                ledger=ledger,
                provenance=provenance,
                materialization_version=FLEET_MATERIALIZATION_VERSION,
            ),
            player_invalidation_generation=job_epoch,
            open_turn=fields.open_turn,
        )

    def _commit_living_final(
        self,
        services: FleetComputeServices,
        scope: ComputeScope,
        result_wire: dict[str, object],
        persisted: PersistedFleetLedger,
        *,
        player_invalidation_generation: int,
        open_turn: int | None,
    ) -> Callable[[], None]:
        """Store a living final ledger, then wake scores and later approximate files."""
        if not isinstance(services, FleetComputeServices):
            raise TypeError("fleet finalization persist requires FleetComputeServices")
        if scope.player_id == WILDCARD or not isinstance(scope.player_id, int):
            raise ValueError("fleet finalization persist requires concrete player_id")
        if scope.turn == WILDCARD or not isinstance(scope.turn, int):
            raise ValueError("fleet finalization persist requires concrete turn")
        put_result = services.persistence.put_ledger(
            scope.game_id,
            scope.perspective,
            scope.turn,
            scope.player_id,
            persisted,
            defer_ledger_persisted_notification=True,
            expected_player_epoch=player_invalidation_generation,
        )
        result_wire.update(persisted_ledger_paint_to_result_wire(put_result.paint))
        scores_notification = put_result.deferred_notification
        refresh = self._refresh_following_callback(
            services,
            scope,
            player_invalidation_generation,
            open_turn,
        )

        def _after_final_save() -> None:
            if scores_notification is not None:
                scores_notification()
            refresh()

        return _after_final_save

    def _refresh_following_callback(
        self,
        services: FleetComputeServices,
        scope: ComputeScope,
        player_invalidation_generation: int,
        open_turn: int | None,
    ) -> Callable[[], None]:
        """Replace later approximate files from the ledger this persist just saved.

        ``player_invalidation_generation`` is the job epoch the early check
        accepted. Each later put compares that epoch when it stamps.
        ``open_turn`` is the submission root on the job wire. The walk stops
        after that turn when it is set, and continues through later turns when
        it is None. Either way it stops at the first later turn whose fleet
        node is a pending on-walk hop, read from ``services.scope_views`` when
        the refresh reaches that turn.
        """
        from api.analytics.fleet.approximate_fleet import (
            pending_on_walk_hop_predicate,
            refresh_following_approximate_fleets,
        )

        if not isinstance(services, FleetComputeServices):
            raise TypeError("fleet later-file refresh requires FleetComputeServices")
        if scope.player_id == WILDCARD or not isinstance(scope.player_id, int):
            raise ValueError("fleet later-file refresh requires concrete player_id")
        if scope.turn == WILDCARD or not isinstance(scope.turn, int):
            raise ValueError("fleet later-file refresh requires concrete turn")
        player_id = scope.player_id
        saved_turn = scope.turn
        generation = player_invalidation_generation
        is_pending_on_walk_hop = pending_on_walk_hop_predicate(
            services.scope_views,
            game_id=scope.game_id,
            perspective=scope.perspective,
            player_id=player_id,
        )

        def _refresh() -> None:
            refresh_following_approximate_fleets(
                persistence=services.persistence,
                game_id=scope.game_id,
                perspective=scope.perspective,
                player_id=player_id,
                saved_turn=saved_turn,
                player_invalidation_generation=generation,
                turns=services,
                inference_materialization=services.inference_materialization,
                stop_after_turn=open_turn,
                is_pending_on_walk_hop=is_pending_on_walk_hop,
            )

        return _refresh

    def _persist_eliminated_empty(
        self,
        ctx: AnalyticQueryContext,
        scope: ComputeScope,
        result_wire: dict[str, object],
        turn: TurnInfo,
        *,
        expected_player_epoch: int,
    ) -> Callable[[], None] | None:
        """Write an empty final ledger. Does not wait on scores or a prior fleet."""
        from api.analytics.fleet.eliminated_player import (
            eliminated_empty_fleet_ledger,
            eliminated_fleet_provenance,
        )

        if not isinstance(scope.player_id, int):
            raise ValueError("eliminated fleet persist requires concrete player_id")
        if not isinstance(scope.turn, int):
            raise ValueError("eliminated fleet persist requires concrete turn")
        services = resolve_fleet_services(ctx)
        persisted = PersistedFleetLedger(
            ledger=eliminated_empty_fleet_ledger(turn, scope.player_id),
            provenance=eliminated_fleet_provenance(),
            materialization_version=FLEET_MATERIALIZATION_VERSION,
        )
        put_result = services.persistence.put_ledger(
            scope.game_id,
            scope.perspective,
            scope.turn,
            scope.player_id,
            persisted,
            defer_ledger_persisted_notification=True,
            expected_player_epoch=expected_player_epoch,
        )
        result_wire.update(persisted_ledger_paint_to_result_wire(put_result.paint))
        return put_result.deferred_notification

    def invalidation_generation(self, ctx: AnalyticQueryContext, scope: ComputeScope) -> int:
        if scope.player_id == WILDCARD or not isinstance(scope.player_id, int):
            return 0
        services = resolve_fleet_services(ctx)
        return services.persistence.player_invalidation_generation(
            scope.game_id,
            scope.perspective,
            scope.player_id,
        )

    def watch_evidence(self, ctx: AnalyticQueryContext, root_scope: ComputeScope) -> EvidenceWatch:
        """Watch the root player's ledgers and evidence mark on the root's perspective."""
        services = lookup_fleet_compute_services(ctx)
        if services is None:
            return EMPTY_EVIDENCE_WATCH
        if root_scope.player_id == WILDCARD or not isinstance(root_scope.player_id, int):
            return EMPTY_EVIDENCE_WATCH
        return services.persistence.evidence_losses.watch(
            (root_scope.game_id, root_scope.perspective, root_scope.player_id)
        )


FLEET_PERSISTENCE_POLICY = FleetPersistencePolicy()


def wake_fleet_scope(
    scope: ComputeScope,
    *,
    orchestrator: ComputeOrchestrator | None = None,
) -> None:
    """force_fresh-submit a fleet scope after durable wipe when no table stream is open.

    Uses the node's retained orchestration bundle so a hollow terminal (durable
    ledger gone, DAG still ``complete``) can be replaced without a live stream.
    In-flight nodes attach; ``force_fresh`` never supersedes ``running``. No-op
    when the process orchestrator has no node for the scope, or the node has no
    bundle. The submit runs through ``submit_deferring_turn_fetch``: in place on
    a top-level lane item, else on the lane when its chain fill must fetch,
    where a failure is logged.
    """
    from api.compute.orchestrator import ComputeRequest
    from api.compute.runtime import get_compute_orchestrator

    resolved_orchestrator = orchestrator or get_compute_orchestrator()
    node = resolved_orchestrator.nodes.get(scope)
    if node is None or node.bundle is None:
        return
    resolved_orchestrator.submit_deferring_turn_fetch(
        ComputeRequest(scope=scope, force_fresh=True, bundle=node.bundle)
    )
