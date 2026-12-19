"""Approximate fleet ledger and the terminal scoreboard replacement.

One writer for both backfill settings. The observation persist copies the prior
ledger, records this turn's scoreboard departures, matches this turn's visible
ships, and saves that player's fleet file. A terminal same-turn scoreboard result
replaces the file. A missing prior is an empty ledger and is not created.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from api.analytics.fleet.compute_plane.turn_delta import copy_prior_for_approximate
from api.analytics.fleet.compute_scope import fleet_compute_scope
from api.analytics.fleet.id_bound_ingest import tighten_inferred_ship_id_bounds_if_computable
from api.analytics.fleet.materialization_provenance import resolve_fleet_materialization_provenance
from api.analytics.fleet.observation_ingest import (
    apply_id_bounds_then_observations,
    apply_sightings_for_turn,
)
from api.analytics.fleet.scoreboard_departures import record_scoreboard_departures
from api.analytics.fleet.turn_context import FleetTurnContext
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetCountDiscrepancy,
    FleetLedgerWriteIntent,
    FleetMaterializationProvenance,
    PersistedFleetLedger,
)
from api.concepts.scoreboard_rows import current_turn_score_for_player
from api.exceptions import DiscardedWorkRefused
from api.models.game import TurnInfo

if TYPE_CHECKING:
    from api.analytics.fleet.held_solutions import FleetInferenceMaterialization
    from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
    from api.compute.scope_node_view import ScopeNodeViews


def start_turn_ledger(
    prior_ledger: FleetAcquisitionLedger,
    turn: TurnInfo,
) -> FleetAcquisitionLedger:
    """The prior copied to shell turn T, with T's scoreboard departures recorded.

    The first step of both materializations, so a turn's departures are on the
    ledger whether it is written approximate or terminal.
    """
    ledger = copy_prior_for_approximate(prior_ledger, turn)
    record_scoreboard_departures(ledger, turn)
    return ledger


def approximate_fleet_ledger(
    prior_ledger: FleetAcquisitionLedger,
    turn: TurnInfo,
    *,
    perspective: int,
    turn_context: FleetTurnContext | None = None,
) -> FleetAcquisitionLedger:
    """Prior copy plus this turn's departures and sightings (own-owner match and donor trim).

    No inferred acquisitions or count collapse.
    """
    ledger = start_turn_ledger(prior_ledger, turn)
    resolved_context = (
        turn_context if turn_context is not None else FleetTurnContext.from_turn(turn)
    )
    tighten_inferred_ship_id_bounds_if_computable(ledger, resolved_context)
    apply_sightings_for_turn(ledger, resolved_context, perspective=perspective)
    record_surplus_count_discrepancy(ledger, turn)
    return ledger


def terminal_fleet_ledger(
    prior_ledger: FleetAcquisitionLedger,
    turn: TurnInfo,
    *,
    game_id: int,
    perspective: int,
    inference_materialization: FleetInferenceMaterialization | None,
    turn_context: FleetTurnContext | None = None,
) -> FleetAcquisitionLedger:
    """Fold a terminal scoreboard into the prior, match sightings, then collapse."""
    from api.analytics.fleet.inferred_acquisition_ingest import ingest_player_inferred_acquisitions

    ledger = start_turn_ledger(prior_ledger, turn)
    ingest_player_inferred_acquisitions(
        ledger,
        turn,
        game_id=game_id,
        perspective=perspective,
        inference_materialization=inference_materialization,
    )
    resolved_context = (
        turn_context if turn_context is not None else FleetTurnContext.from_turn(turn)
    )
    apply_id_bounds_then_observations(
        ledger,
        resolved_context,
        perspective=perspective,
    )
    record_surplus_count_discrepancy(ledger, turn)
    return ledger


def fleet_ledger_after_prior(
    prior_ledger: FleetAcquisitionLedger,
    turn: TurnInfo,
    *,
    prior_is_ensure_final: bool,
    game_id: int,
    perspective: int,
    player_id: int,
    load_turn: Callable[[int], TurnInfo | None],
    inference_materialization: FleetInferenceMaterialization | None,
    turn_context: FleetTurnContext | None = None,
) -> tuple[FleetAcquisitionLedger, FleetMaterializationProvenance]:
    """Approximate copy, or the terminal replacement when this turn's scoreboard is closed."""
    resolved_context = (
        turn_context if turn_context is not None else FleetTurnContext.from_turn(turn)
    )
    provenance = resolve_fleet_materialization_provenance(
        materialize_turn=turn.settings.turn,
        prior_is_ensure_final=prior_is_ensure_final,
        turn_context=resolved_context,
        player_id=player_id,
        game_id=game_id,
        perspective=perspective,
        load_turn=load_turn,
        inference_materialization=inference_materialization,
    )
    if provenance.turn_evidence_at_n:
        ledger = terminal_fleet_ledger(
            prior_ledger,
            turn,
            game_id=game_id,
            perspective=perspective,
            inference_materialization=inference_materialization,
            turn_context=resolved_context,
        )
        return ledger, provenance
    ledger = approximate_fleet_ledger(
        prior_ledger,
        turn,
        perspective=perspective,
        turn_context=resolved_context,
    )
    return ledger, FleetMaterializationProvenance(
        turn_evidence_at_n=False,
        prior_ledger_at_n_minus_1=provenance.prior_ledger_at_n_minus_1,
    )


def record_surplus_count_discrepancy(
    ledger: FleetAcquisitionLedger,
    turn: TurnInfo,
) -> None:
    """Set a discrepancy only when the columns imply fewer active ships than the roster.

    A shortfall or a missing score row leaves the field unset. The call drops
    whatever discrepancy the copied prior carried.
    """
    ledger.discrepancy = None
    score = current_turn_score_for_player(turn, ledger.player_id)
    if score is None:
        return
    implied = score.capitalships + score.freighters
    active = sum(1 for record in ledger.records if record.disposition == "active")
    if active > implied:
        ledger.discrepancy = FleetCountDiscrepancy(
            host_turn=turn.settings.turn,
            active_row_count=active,
            scoreboard_implied_count=implied,
        )


def pending_on_walk_hop_predicate(
    scope_views: ScopeNodeViews,
    *,
    game_id: int,
    perspective: int,
    player_id: int,
) -> Callable[[int], bool]:
    """Whether one player's fleet node at a host turn is a pending on-walk hop.

    Each call reads ``scope_views`` afresh, so the answer reflects the
    orchestrator's nodes when the later-file refresh reaches that turn.
    """

    def is_pending_on_walk_hop(turn: int) -> bool:
        view = scope_views.peek_scope_view(
            fleet_compute_scope(
                game_id=game_id,
                perspective=perspective,
                turn=turn,
                player_id=player_id,
            )
        )
        return view is not None and view.is_pending_on_walk

    return is_pending_on_walk_hop


def refresh_following_approximate_fleets(
    *,
    persistence: FleetSnapshotPersistenceService,
    game_id: int,
    perspective: int,
    player_id: int,
    saved_turn: int,
    player_invalidation_generation: int,
    load_turn: Callable[[int], TurnInfo | None],
    inference_materialization: FleetInferenceMaterialization | None,
    stop_after_turn: int | None,
    is_pending_on_walk_hop: Callable[[int], bool],
) -> None:
    """Replace each later approximate file from the ledger just saved.

    ``player_invalidation_generation`` is the job epoch for the save that
    started this walk. After each rebuild the walk reads that epoch again and
    re-reads the target, then stops before the put when the epoch no longer
    matches or the target is missing, eliminated, or ensure-final. Under the
    generation lock, the put compares that same epoch, refuses to replace an
    ensure-final target (``FleetLedgerWriteIntent.REPLACE_NON_FINAL``), and
    chooses the generation, so a final ledger stored after the re-read stays.
    ``DiscardedWorkRefused`` from that put stops the walk. The same file stop
    applies before the rebuild. A stop does not raise and does not roll back
    puts already stored. Does not create the missing turn. A terminal
    same-turn scoreboard writes the replacement; otherwise the copy stays
    approximate. ``stop_after_turn`` ends the walk after that turn. None walks
    every later approximate file.

    ``is_pending_on_walk_hop`` says whether a later turn's fleet node is a hop
    of an on-walk that has not reached a final outcome. The walk stops at the
    first such turn, with the same checks as the file stops, and leaves that
    turn and every turn after it to the hop. Stopping is safe: any observation
    the hop has already run read a prior at least as new as this save, and its
    finalization persist is still to come, re-reads the prior from disk and,
    being on-walk, refreshes with no ceiling, so it reaches at least as far as
    this walk would have. Skipping the hop instead would rewrite the turns
    beyond it from a prior the hop is about to replace.
    """
    from api.analytics.fleet.eliminated_player import fleet_player_eliminated_at_turn
    from api.analytics.fleet.fleet_table_stream_scheduler import publish_saved_host_turn_ledger

    def epoch_matches() -> bool:
        return (
            persistence.player_invalidation_generation(game_id, perspective, player_id)
            == player_invalidation_generation
        )

    next_turn = saved_turn + 1

    def target_stops_the_walk() -> bool:
        if is_pending_on_walk_hop(next_turn):
            return True
        stored = persistence.get_ledger(game_id, perspective, next_turn, player_id)
        if stored is None or stored.provenance.eliminated_at_turn:
            return True
        return persistence.ledger_is_ensure_final(
            game_id,
            perspective,
            next_turn,
            player_id,
            stored,
        )

    while True:
        if stop_after_turn is not None and next_turn > stop_after_turn:
            return
        if not epoch_matches() or target_stops_the_walk():
            return
        turn = load_turn(next_turn)
        if turn is None or fleet_player_eliminated_at_turn(turn, player_id):
            return
        prior = persistence.get_ledger(game_id, perspective, next_turn - 1, player_id)
        if prior is None:
            return
        prior_is_ensure_final = persistence.ledger_is_ensure_final(
            game_id,
            perspective,
            next_turn - 1,
            player_id,
            prior,
        )
        ledger, provenance = fleet_ledger_after_prior(
            prior.ledger,
            turn,
            prior_is_ensure_final=prior_is_ensure_final,
            game_id=game_id,
            perspective=perspective,
            player_id=player_id,
            load_turn=load_turn,
            inference_materialization=inference_materialization,
        )
        if not epoch_matches() or target_stops_the_walk():
            return
        try:
            put_result = persistence.put_ledger(
                game_id,
                perspective,
                next_turn,
                player_id,
                PersistedFleetLedger(ledger=ledger, provenance=provenance),
                expected_player_epoch=player_invalidation_generation,
                intent=FleetLedgerWriteIntent.REPLACE_NON_FINAL,
            )
        except DiscardedWorkRefused:
            return
        publish_saved_host_turn_ledger(
            game_id=game_id,
            perspective=perspective,
            turn_number=next_turn,
            player_id=player_id,
            persisted=put_result.stored,
            evidence_gaps=put_result.evidence_gaps,
        )
        next_turn += 1
