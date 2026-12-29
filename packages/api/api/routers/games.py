"""Game info and turn data REST API routes."""

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Response
from fastapi.responses import StreamingResponse

from api.models.game import GameInfo, TurnInfo
from api.planets_nu import PlanetsNuClient
from api.services.backfill_walk_stop import stop_backfill_walks
from api.services.deps import (
    get_game_service,
    get_league_team_directory_service,
    get_load_all_turns_service,
    get_territory_movie_service,
    get_turn_analytic_service,
    get_turn_load_service,
)
from api.services.game_service import GameService
from api.services.in_flight_orchestrator import (
    InFlightOrchestrator,
    process_in_flight_orchestrator,
)
from api.services.league_team_directory import LeagueTeamDirectoryService
from api.services.load_all_turns import LoadAllTurnsService
from api.services.territory_movie import TerritoryMovieService
from api.services.turn_analytic_service import TurnAnalyticService
from api.services.turn_load_service import TurnLoadService
from api.transport.backfill_earlier_turns import BackfillEarlierTurnsBody
from api.transport.connections_options import (
    DEFAULT_FLARE_DEPTH,
    FLARE_DEPTH_DESCRIPTION,
    FLARE_DEPTH_QUERY,
    FLARE_MODE_QUERY,
    GRAVITONIC_MOVEMENT_QUERY,
    INCLUDE_ILLUSTRATIVE_ROUTES_DESCRIPTION,
    INCLUDE_ILLUSTRATIVE_ROUTES_QUERY,
    WARP_SPEED_QUERY,
    FlareConnectionMode,
)
from api.transport.fleet_table_stream import stream_fleet_table_ndjson
from api.transport.game_info_update import GameInfoUpdateRequest, RefreshGameInfoParams
from api.transport.homeworld_assertions import HomeworldAssertionRequest
from api.transport.inference_hull_catalog import InferenceHullCatalogMaskUpdateRequest
from api.transport.inference_stream import stream_inference_ndjson
from api.transport.league_teams import LeagueTeamsResponse
from api.transport.load_all_turns import (
    LoadAllTurnsRequest,
    LoadAllTurnsStatusResponse,
    stream_load_all_turns,
)
from api.transport.search_effort_level import SearchEffortLevelBody
from api.transport.territory_movie import TerritoryMovieResponse

router = APIRouter(prefix="/v1/games", tags=["games"])


def _auto_fetch_username_description(planner: str) -> str:
    """OpenAPI text for a username query that lets `planner` auto-fetch missing turns."""
    return (
        f"Optional turn-load credential username so {planner} can "
        "auto-fetch missing historical turns (stored account API key)."
    )


def get_planets_client() -> PlanetsNuClient:
    return PlanetsNuClient.from_config()


@router.get("/{game_id}/info")
def get_game_info(
    game_id: int,
    svc: GameService = Depends(get_game_service),
) -> GameInfo:
    """Return game info for the given game."""
    return svc.get_game_info(game_id)


@router.post("/{game_id}/info")
def post_game_info(
    game_id: int,
    body: GameInfoUpdateRequest,
    svc: GameService = Depends(get_game_service),
    planets: PlanetsNuClient = Depends(get_planets_client),
) -> GameInfo:
    """Apply an update operation (e.g. refresh from Planets.nu) and return stored game info."""
    return svc.update_game_info(game_id, body, planets)


@router.get("/{game_id}/backfill-earlier-turns", response_model=BackfillEarlierTurnsBody)
def get_backfill_earlier_turns(
    game_id: int,
    svc: GameService = Depends(get_game_service),
) -> BackfillEarlierTurnsBody:
    """Return the game-wide Backfill earlier turns choice.

    A stored game with no setting record is false. This read does not submit a walk.
    """
    return BackfillEarlierTurnsBody(backfillEarlierTurns=svc.get_backfill_earlier_turns(game_id))


@router.put("/{game_id}/backfill-earlier-turns", response_model=BackfillEarlierTurnsBody)
def put_backfill_earlier_turns(
    game_id: int,
    body: BackfillEarlierTurnsBody,
    svc: GameService = Depends(get_game_service),
) -> BackfillEarlierTurnsBody:
    """Store one Backfill earlier turns choice for this game id."""
    enabled = svc.set_backfill_earlier_turns(game_id, body.backfill_earlier_turns)
    return BackfillEarlierTurnsBody(backfillEarlierTurns=enabled)


@router.get("/{game_id}/search-effort-level", response_model=SearchEffortLevelBody)
def get_search_effort_level(
    game_id: int,
    svc: GameService = Depends(get_game_service),
) -> SearchEffortLevelBody:
    """Return the game-wide search effort level.

    A stored game with no setting record is balanced. This read submits no work.
    """
    return SearchEffortLevelBody(searchEffortLevel=svc.get_search_effort_level(game_id))


@router.put("/{game_id}/search-effort-level", response_model=SearchEffortLevelBody)
def put_search_effort_level(
    game_id: int,
    body: SearchEffortLevelBody,
    svc: GameService = Depends(get_game_service),
) -> SearchEffortLevelBody:
    """Store one search effort level for this game id. This write submits no work."""
    level = svc.set_search_effort_level(game_id, body.search_effort_level)
    return SearchEffortLevelBody(searchEffortLevel=level)


@router.post("/{game_id}/backfill-walks/stop", status_code=204)
def post_backfill_walks_stop(
    game_id: int,
    background_tasks: BackgroundTasks,
    orchestrator: InFlightOrchestrator = Depends(process_in_flight_orchestrator),
) -> Response:
    """Stop every accepted Backfill earlier turns walk in this game, in every perspective.

    The stop settles before the response; 204 follows for any game id, and the
    route reads no storage. The stop's follow-up runs after the response, as a
    background task: it drains the post-lock work the stop queued, then
    reschedules the live rows whose own work the stop ended.
    """
    follow_up = stop_backfill_walks(orchestrator, game_id)
    background_tasks.add_task(follow_up)
    return Response(status_code=204)


@router.get("/{game_id}/league-teams", response_model=LeagueTeamsResponse)
def get_league_teams(
    game_id: int,
    directory: LeagueTeamDirectoryService = Depends(get_league_team_directory_service),
    planets: PlanetsNuClient = Depends(get_planets_client),
) -> LeagueTeamsResponse:
    """League team ids on this game's stored players, with cached Planets.nu group names."""
    return directory.teams_for_game(game_id, planets)


@router.get("/{game_id}/turns/load-all-status", response_model=LoadAllTurnsStatusResponse)
def get_load_all_turns_status(
    game_id: int,
    username: Annotated[str, Query()] = "",
    load_all: LoadAllTurnsService = Depends(get_load_all_turns_service),
) -> LoadAllTurnsStatusResponse:
    """Report whether storage already has every turn expected after a bulk load."""
    return load_all.load_all_turns_status_for_user(game_id, username)


@router.post("/{game_id}/turns/load-all/stream")
def post_load_all_turns_stream(
    game_id: int,
    body: LoadAllTurnsRequest,
    load_all: LoadAllTurnsService = Depends(get_load_all_turns_service),
    planets: PlanetsNuClient = Depends(get_planets_client),
) -> StreamingResponse:
    """Load all turns, streaming NDJSON progress events."""
    return StreamingResponse(
        stream_load_all_turns(lambda: load_all.iter_load_all_turns(game_id, body, planets)),
        media_type="application/x-ndjson",
    )


@router.post("/{game_id}/{perspective}/turns/{turn_number}/ensure")
def post_ensure_turn(
    game_id: int,
    perspective: int,
    turn_number: int,
    body: RefreshGameInfoParams,
    turns: TurnLoadService = Depends(get_turn_load_service),
    planets: PlanetsNuClient = Depends(get_planets_client),
) -> TurnInfo:
    """Load turn from Planets.nu when missing in storage; return stored turn data."""
    return turns.ensure_turn_loaded(game_id, perspective, turn_number, body, planets)


@router.get("/{game_id}/{perspective}/turns/{turn_number}")
def get_turn_info(
    game_id: int,
    perspective: int,
    turn_number: int,
    turns: TurnLoadService = Depends(get_turn_load_service),
) -> TurnInfo:
    """Return turn data for the given game, player perspective, and turn."""
    return turns.get_turn_info(game_id, perspective, turn_number)


@router.get(
    "/{game_id}/{perspective}/territory-movie",
    response_model=TerritoryMovieResponse,
)
def get_territory_movie(
    game_id: int,
    perspective: int,
    movies: TerritoryMovieService = Depends(get_territory_movie_service),
    planets: PlanetsNuClient = Depends(get_planets_client),
) -> TerritoryMovieResponse:
    """Packed Territory movie through the game's current host turn.

    Turns 1 through ``GameInfo.game.turn`` must already be stored. A missing
    turn fails the request. This route does not fetch turns from Planets.nu.
    """
    return movies.for_perspective(game_id, perspective, planets)


@router.get("/{game_id}/{perspective}/turns/{turn_number}/analytics/scores/inference")
def get_scores_row_inference(
    game_id: int,
    perspective: int,
    turn_number: int,
    player_id: int = Query(..., alias="playerId", ge=0),
    analytics: TurnAnalyticService = Depends(get_turn_analytic_service),
):
    """Return military score build inference for one scoreboard row."""
    return analytics.get_scores_row_inference(
        game_id,
        perspective,
        turn_number,
        player_id,
    )


@router.get("/{game_id}/{perspective}/turns/{turn_number}/analytics/scores/inference/table-stream")
def get_scores_table_inference_stream(
    game_id: int,
    perspective: int,
    turn_number: int,
    player_ids: str = Query(
        ...,
        alias="playerIds",
        description="Comma-separated scoreboard player ids",
    ),
    username: Annotated[
        str,
        Query(
            description=_auto_fetch_username_description("scores DAG planning"),
        ),
    ] = "",
    analytics: TurnAnalyticService = Depends(get_turn_analytic_service),
) -> StreamingResponse:
    """Stream military score build inference for all scoreboard rows (NDJSON)."""
    parsed_player_ids = tuple(int(part.strip()) for part in player_ids.split(",") if part.strip())
    return StreamingResponse(
        stream_inference_ndjson(
            lambda: analytics.iter_scores_table_inference_stream(
                game_id,
                perspective,
                turn_number,
                parsed_player_ids,
                username=username,
            )
        ),
        media_type="application/x-ndjson",
    )


@router.get("/{game_id}/{perspective}/turns/{turn_number}/analytics/fleet/table-stream")
def get_fleet_table_stream(
    game_id: int,
    perspective: int,
    turn_number: int,
    player_ids: str = Query(
        ...,
        alias="playerIds",
        description="Comma-separated fleet player ids",
    ),
    username: Annotated[
        str,
        Query(
            description=_auto_fetch_username_description("fleet DAG planning"),
        ),
    ] = "",
    analytics: TurnAnalyticService = Depends(get_turn_analytic_service),
) -> StreamingResponse:
    """Stream fleet table materialization for requested players (NDJSON)."""
    parsed_player_ids = tuple(int(part.strip()) for part in player_ids.split(",") if part.strip())
    return StreamingResponse(
        stream_fleet_table_ndjson(
            lambda: analytics.iter_fleet_table_stream(
                game_id,
                perspective,
                turn_number,
                parsed_player_ids,
                username=username,
            )
        ),
        media_type="application/x-ndjson",
    )


@router.get("/{game_id}/{perspective}/turns/{turn_number}/analytics/scores/inference/hull-catalog")
def get_inference_hull_catalog_mask(
    game_id: int,
    perspective: int,
    turn_number: int,
    player_id: int = Query(..., alias="playerId", ge=0),
    analytics: TurnAnalyticService = Depends(get_turn_analytic_service),
) -> dict[str, object]:
    """Return master hull catalog and effective mask for one inference target player."""
    return analytics.get_inference_hull_catalog_mask(
        game_id,
        perspective,
        turn_number,
        player_id,
    )


@router.put("/{game_id}/{perspective}/turns/{turn_number}/analytics/scores/inference/hull-catalog")
def put_inference_hull_catalog_mask(
    game_id: int,
    perspective: int,
    turn_number: int,
    body: InferenceHullCatalogMaskUpdateRequest,
    player_id: int = Query(..., alias="playerId", ge=0),
    analytics: TurnAnalyticService = Depends(get_turn_analytic_service),
) -> dict[str, object]:
    """Persist a user hull catalog mask override for one inference target player."""
    return analytics.put_inference_hull_catalog_mask(
        game_id,
        perspective,
        turn_number,
        player_id,
        body.enabled_hull_ids,
    )


@router.delete(
    "/{game_id}/{perspective}/turns/{turn_number}/analytics/scores/inference/hull-catalog"
)
def delete_inference_hull_catalog_mask(
    game_id: int,
    perspective: int,
    turn_number: int,
    player_id: int = Query(..., alias="playerId", ge=0),
    analytics: TurnAnalyticService = Depends(get_turn_analytic_service),
) -> dict[str, object]:
    """Clear a user hull catalog mask override, restoring game-type defaults."""
    return analytics.reset_inference_hull_catalog_mask(
        game_id,
        perspective,
        turn_number,
        player_id,
    )


@router.get("/{game_id}/{perspective}/turns/{turn_number}/analytics/scores/inference/global-pause")
def get_inference_global_pause_status(
    game_id: int,
    perspective: int,
    turn_number: int,
    analytics: TurnAnalyticService = Depends(get_turn_analytic_service),
) -> dict[str, object]:
    """Return whether scoreboard inference is globally paused for this turn scope."""
    return analytics.get_inference_global_pause_status(
        game_id,
        perspective,
        turn_number,
    )


@router.post("/{game_id}/{perspective}/turns/{turn_number}/analytics/scores/inference/global-pause")
def post_inference_global_pause(
    game_id: int,
    perspective: int,
    turn_number: int,
    analytics: TurnAnalyticService = Depends(get_turn_analytic_service),
) -> dict[str, object]:
    """Pause all scoreboard inference tier jobs for this turn scope, retaining ladder state."""
    return analytics.pause_inference_globally(
        game_id,
        perspective,
        turn_number,
    )


@router.delete(
    "/{game_id}/{perspective}/turns/{turn_number}/analytics/scores/inference/global-pause"
)
def delete_inference_global_pause(
    game_id: int,
    perspective: int,
    turn_number: int,
    analytics: TurnAnalyticService = Depends(get_turn_analytic_service),
) -> dict[str, object]:
    """Resume globally paused scoreboard inference for this turn scope."""
    return analytics.resume_inference_globally(
        game_id,
        perspective,
        turn_number,
    )


@router.post("/{game_id}/{perspective}/turns/{turn_number}/analytics/scores/inference/recompute")
def post_scores_inference_recompute(
    game_id: int,
    perspective: int,
    turn_number: int,
    analytics: TurnAnalyticService = Depends(get_turn_analytic_service),
) -> dict[str, object]:
    """Clear host-turn inference persistence and reschedule all scoreboard rows."""
    return analytics.recompute_scores_inference(
        game_id,
        perspective,
        turn_number,
    )


@router.post("/{game_id}/{perspective}/turns/{turn_number}/analytics/homeworld-locator/assertions")
def post_homeworld_locator_assertion(
    game_id: int,
    perspective: int,
    turn_number: int,
    body: HomeworldAssertionRequest,
    username: Annotated[
        str,
        Query(
            description=_auto_fetch_username_description("rematerialize"),
        ),
    ] = "",
    analytics: TurnAnalyticService = Depends(get_turn_analytic_service),
) -> dict:
    """Upsert or revoke a homeworld location or ownership assertion (#37)."""
    return analytics.apply_homeworld_assertion(
        game_id,
        perspective,
        turn_number,
        axis=body.axis,
        action=body.action,
        planet_id=body.planet_id,
        sector_index=body.sector_index,
        owner_slot=body.owner_slot,
        username=username,
    )


@router.post("/{game_id}/{perspective}/turns/{turn_number}/analytics/homeworld-locator/refresh")
def post_homeworld_locator_refresh(
    game_id: int,
    perspective: int,
    turn_number: int,
    username: Annotated[
        str,
        Query(
            description=_auto_fetch_username_description("rematerialize"),
        ),
    ] = "",
    analytics: TurnAnalyticService = Depends(get_turn_analytic_service),
) -> dict:
    """Wipe machine homeworld state and rebuild via ensure (asserts preserved)."""
    return analytics.refresh_homeworld_locator(
        game_id,
        perspective,
        turn_number,
        username=username,
    )


@router.get("/{game_id}/{perspective}/turns/{turn_number}/analytics/{analytic_id}")
def get_turn_analytics(
    game_id: int,
    perspective: int,
    turn_number: int,
    analytic_id: str,
    warp_speed: int | None = Query(None, ge=1, le=9, alias=WARP_SPEED_QUERY),
    gravitonic_movement: bool = Query(False, alias=GRAVITONIC_MOVEMENT_QUERY),
    flare_mode: FlareConnectionMode = Query(FlareConnectionMode.OFF, alias=FLARE_MODE_QUERY),
    flare_depth: int = Query(
        DEFAULT_FLARE_DEPTH,
        ge=1,
        le=3,
        alias=FLARE_DEPTH_QUERY,
        description=FLARE_DEPTH_DESCRIPTION,
    ),
    include_illustrative_routes: bool = Query(
        False,
        alias=INCLUDE_ILLUSTRATIVE_ROUTES_QUERY,
        description=INCLUDE_ILLUSTRATIVE_ROUTES_DESCRIPTION,
    ),
    username: Annotated[
        str,
        Query(
            description=(
                "Optional turn-load credential username for analytics that auto-ensure "
                "missing turns (uses the stored account API key)."
            ),
        ),
    ] = "",
    analytics: TurnAnalyticService = Depends(get_turn_analytic_service),
):
    """Return per-analytic map data derived from turn state."""
    return analytics.get_turn_analytics(
        game_id,
        perspective,
        turn_number,
        analytic_id,
        connection_warp_speed=warp_speed,
        connection_gravitonic_movement=gravitonic_movement,
        connection_flare_mode=flare_mode,
        connection_flare_depth=flare_depth,
        connection_include_illustrative_routes=include_illustrative_routes,
        username=username,
    )
