"""Core scoreboard analytic."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from typing import TYPE_CHECKING

from api.analytics.catalog import catalog_entry
from api.analytics.compute_context import AnalyticComputeContext, invoke_analytic_compute
from api.analytics.military_score_inference.inference_admission import (
    is_build_inference_available,
)
from api.analytics.on_walk import open_on_walk_root_plan
from api.analytics.options import TurnAnalyticsOptions
from api.analytics.registration import TurnAnalyticRegistration
from api.analytics.scores.compute_orchestration import (
    SCORES_COMPUTE_PROFILE,
    SCORES_MATERIALIZE,
    SCORES_PERSISTENCE_POLICY,
    SCORES_TIER_SOLVE,
    build_scores_materialize_job_wire,
    build_scores_tier_solve_job_wire,
    run_scores_materialize,
    run_scores_tier_solve,
    settled_scores_result_wire,
)
from api.analytics.scores.epoch import SCORES_SCOPE_KEY_SPEC
from api.analytics.scores.inference import get_scores_row_inference as get_scores_row_inference
from api.analytics.scores_assets import ANALYTIC_ID
from api.analytics.turn_roster import players_by_id as turn_players_by_id
from api.analytics.walk_shell_watch import WALK_SHELL_STREAM_WATCH
from api.concepts.scoreboard_deltas import ScoreboardRowChanges, scoreboard_row_changes
from api.models.game import TurnInfo
from api.models.player import Score
from api.services.inference_row_persistence_service import InferenceRowPersistenceService

if TYPE_CHECKING:
    from api.analytics.export_context import AnalyticQueryContext
    from api.analytics.military_score_inference.inference_scheduler import (
        InferenceRowScheduler,
    )
    from api.analytics.military_score_inference.prior_turn_fleet_resolution import (
        PriorTurnFleetTorpResolution,
    )


def _score_row(
    score: Score,
    *,
    players_by_id: dict[int, object],
    races_by_id: dict[int, object],
) -> dict[str, object]:
    player = players_by_id.get(score.ownerid)
    race = races_by_id.get(player.raceid) if player is not None else None
    if race is not None and player is not None:
        race_player = f"{race.name} ({player.username})"
    elif player is not None:
        race_player = player.username
    else:
        race_player = f"Player {score.ownerid}"
    return {
        "playerId": score.ownerid,
        "racePlayer": race_player,
        **_score_cells(score),
    }


def _score_cells(score: Score) -> dict[str, dict[str, int | None]]:
    """Each total with its increment; no increment where the row's changes are not known."""
    cells: dict[str, tuple[int, Callable[[ScoreboardRowChanges], int]]] = {
        "planets": (score.planets, lambda changes: changes.planets),
        "starbases": (score.starbases, lambda changes: changes.starbases),
        "warShips": (score.capitalships, lambda changes: changes.ships),
        "freighters": (score.freighters, lambda changes: changes.freighters),
        "military": (score.militaryscore, lambda changes: changes.military),
        "priorityPoints": (score.prioritypoints, lambda changes: changes.priority_points),
    }
    row_changes = scoreboard_row_changes(score)
    return {
        key: {
            "value": total,
            "change": None if row_changes is None else increment_of(row_changes),
        }
        for key, (total, increment_of) in cells.items()
    }


def compute_scores_table(ctx: AnalyticComputeContext) -> dict:
    """Return scoreboard values for each player in a turn."""
    turn = ctx.turn
    players_by_id = turn_players_by_id(turn)
    races_by_id = {race.id: race for race in turn.races}

    rows = [
        _score_row(score, players_by_id=players_by_id, races_by_id=races_by_id)
        for score in turn.scores
    ]
    return {
        "analyticId": ANALYTIC_ID,
        "rows": rows,
        "buildInferenceAvailable": is_build_inference_available(turn),
    }


def get_scores_table(
    turn: TurnInfo,
    options: TurnAnalyticsOptions | None = None,
) -> dict:
    """Convenience entry for tests and direct callers."""
    return invoke_analytic_compute(
        compute_scores_table,
        turn,
        options,
        game_id=turn.game.id,
        perspective=turn.player.id,
    )


def iter_scores_table_inference_stream(
    turn: TurnInfo,
    player_ids: tuple[int, ...],
    *,
    game_id: int,
    perspective: int,
    reload_host_turn: Callable[[], TurnInfo],
    load_scoreboard_turn: Callable[[int], TurnInfo | None] | None = None,
    resolve_fleet_torp_resolution_for_player: Callable[[int], PriorTurnFleetTorpResolution]
    | None = None,
    export_services: Mapping[str, object] | None = None,
    persistence: InferenceRowPersistenceService | None = None,
    scheduler: InferenceRowScheduler | None = None,
    query_context: AnalyticQueryContext | None = None,
) -> Iterator[dict[str, object]]:
    """Yield NDJSON wire events for all scoreboard rows on one stream."""
    from api.analytics.military_score_inference.inference_stream_rows import (
        iter_scores_table_inference_events,
    )

    yield from iter_scores_table_inference_events(
        turn,
        player_ids,
        game_id=game_id,
        perspective=perspective,
        reload_host_turn=reload_host_turn,
        load_scoreboard_turn=load_scoreboard_turn,
        resolve_fleet_torp_resolution_for_player=resolve_fleet_torp_resolution_for_player,
        export_services=export_services,
        persistence=persistence,
        scheduler=scheduler,
        query_context=query_context,
    )


def _load_scores_export_catalog():
    from api.analytics.scores.exports import EXPORT_CATALOG

    return EXPORT_CATALOG


REGISTRATION = TurnAnalyticRegistration(
    catalog_entry=catalog_entry(ANALYTIC_ID),
    compute=compute_scores_table,
    export_catalog_loader=_load_scores_export_catalog,
    scope_key_spec=SCORES_SCOPE_KEY_SPEC,
    compute_profile=SCORES_COMPUTE_PROFILE,
    persistence_policy=SCORES_PERSISTENCE_POLICY,
    build_step_job_wires=(
        (SCORES_MATERIALIZE, build_scores_materialize_job_wire),
        (SCORES_TIER_SOLVE, build_scores_tier_solve_job_wire),
    ),
    run_steps=(
        (SCORES_MATERIALIZE, run_scores_materialize),
        (SCORES_TIER_SOLVE, run_scores_tier_solve),
    ),
    open_root_plan=open_on_walk_root_plan,
    shell_stream_watch=WALK_SHELL_STREAM_WATCH,
    settled_result_wire=settled_scores_result_wire,
)
