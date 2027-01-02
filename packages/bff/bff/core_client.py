"""In-process facade to Core services for BFF routers."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from dataclasses import asdict
from typing import TypeVar

from api.diagnostics import NOOP_DIAGNOSTICS, Diagnostics
from api.errors import (
    INTERNAL_ERROR_DETAIL,
    NotFoundError,
    PlanetsConsoleError,
    client_error_detail,
    log_withheld_error,
)
from api.handlers.stellar_cartography import (
    sample_at as stellar_cartography_sample_at,
)
from api.handlers.stellar_cartography import (
    turn_summary as stellar_cartography_turn_summary_handler,
)
from api.handlers.warp_well import coordinate_in_well, warp_well_cells
from api.models.console_update import ConsoleUpdateCheck, ConsoleUpdateState
from api.models.game import GameInfo, TurnInfo
from api.models.search_effort_level import SearchEffortLevel
from api.planets_nu import PlanetsNuClient
from api.services.backfill_walk_stop import WalkStopFollowUp, stop_backfill_walks
from api.services.console_update_service import get_console_updater
from api.services.credential_service import CredentialService
from api.services.game_service import GameService
from api.services.in_flight_orchestrator import process_in_flight_orchestrator
from api.services.league_team_directory import LeagueTeamDirectoryService
from api.services.load_all_turns import LoadAllTurnsService
from api.services.territory_movie import TerritoryMovieService
from api.services.turn_analytic_service import TurnAnalyticService
from api.services.turn_concept_service import TurnConceptService
from api.services.turn_load_service import TurnLoadService
from api.services.viewpoint_eligibility import ViewpointEligibilityService
from api.storage_factory import get_process_service_stack
from api.transport.backfill_earlier_turns import BackfillEarlierTurnsBody
from api.transport.concept_stellar_cartography import (
    StellarCartographySampleResponse,
    StellarCartographyTurnSummaryResponse,
)
from api.transport.concept_warp_well import (
    CoordinateInWarpWellRequest,
    CoordinateInWarpWellResponse,
    WarpWellCellsResponse,
    WarpWellTypeParam,
)
from api.transport.console_update import StartConsoleUpdateBody
from api.transport.fleet_age_refetch import FleetAgeRefetchCheckResponse
from api.transport.game_info_update import GameInfoUpdateRequest, RefreshGameInfoParams
from api.transport.homeworld_assertions import (
    HomeworldAssertionAction,
    HomeworldAssertionAxis,
)
from api.transport.league_teams import LeagueTeamsResponse
from api.transport.load_all_turns import LoadAllStreamItem
from api.transport.search_effort_level import SearchEffortLevelBody
from api.transport.territory_movie import TerritoryMovieResponse
from api.transport.turn_ensure import TurnEnsureRequest
from fastapi import HTTPException

from bff.transport.game_responses import (
    BffGameInfoResponse,
    PerspectiveLatestTurnResponse,
    StoredTurnPerspectivesResponse,
    ViewpointEligibilityResponse,
)
from bff.transport.game_responses import (
    LoadAllTurnsStatusResponse as BffLoadAllTurnsStatusResponse,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")


class CoreClient:
    """Allowed Core surface for BFF routers: services only, no direct storage in routes."""

    def __init__(
        self,
        *,
        game_service: GameService,
        turn_load_service: TurnLoadService,
        load_all_turns_service: LoadAllTurnsService,
        turn_concept_service: TurnConceptService,
        turn_analytic_service: TurnAnalyticService,
        credential_service: CredentialService,
        league_team_directory_service: LeagueTeamDirectoryService,
        planets_client_factory: Callable[[], PlanetsNuClient] | None = None,
    ) -> None:
        self._games = game_service
        self._turns = turn_load_service
        self._load_all = load_all_turns_service
        self._concepts = turn_concept_service
        self._analytics = turn_analytic_service
        self._credentials = credential_service
        self._league_teams = league_team_directory_service
        self._planets_client_factory = planets_client_factory or PlanetsNuClient.from_config

    def _invoke(self, fn: Callable[[], T]) -> T:
        try:
            return fn()
        except PlanetsConsoleError as exc:
            detail = client_error_detail(exc, INTERNAL_ERROR_DETAIL)
            log_withheld_error(logger, exc, detail, context="Core call failed")
            raise HTTPException(status_code=exc.http_error, detail=detail) from exc

    def probe_credentials(self, username: str) -> bool:
        return self._invoke(lambda: self._credentials.probe(username))

    def exchange_credentials(self, username: str, password: str) -> None:
        planets = self._planets_client_factory()

        def work() -> None:
            self._credentials.exchange(username, password, planets)

        self._invoke(work)

    def drop_credentials(self, username: str) -> None:
        self._invoke(lambda: self._credentials.drop(username))

    def check_for_console_update(self) -> ConsoleUpdateCheck:
        return self._invoke(lambda: get_console_updater().check())

    def get_console_update_state(self) -> ConsoleUpdateState:
        return self._invoke(lambda: get_console_updater().state)

    def start_console_update(self, body: StartConsoleUpdateBody) -> ConsoleUpdateState:
        return self._invoke(lambda: get_console_updater().start(body.version))

    def cancel_console_update(self) -> ConsoleUpdateState:
        return self._invoke(lambda: get_console_updater().cancel())

    def dismiss_console_update_failure(self) -> ConsoleUpdateState:
        return self._invoke(lambda: get_console_updater().dismiss())

    def restart_into_console_update(self) -> ConsoleUpdateState:
        return self._invoke(lambda: get_console_updater().restart())

    def list_stored_games(self) -> dict[str, list[dict[str, str]]]:
        return self._invoke(self._games.list_stored_games)

    def list_stored_turn_perspectives(
        self,
        game_id: int,
        turn_number: int,
    ) -> StoredTurnPerspectivesResponse:
        perspectives = self._invoke(
            lambda: self._turns.list_stored_turn_perspectives(game_id, turn_number)
        )
        return StoredTurnPerspectivesResponse(perspectives=perspectives)

    def _game_info_response(self, info: GameInfo) -> BffGameInfoResponse:
        """``info`` plus Core's latest turn for the spectator and every player slot."""
        latest_turns = [
            PerspectiveLatestTurnResponse(perspective=latest.perspective, turn=latest.turn)
            for latest in self._games.latest_turns_by_perspective(info)
        ]
        return BffGameInfoResponse.model_validate({**asdict(info), "latest_turns": latest_turns})

    def get_stored_game_info(self, game_id: int) -> BffGameInfoResponse:
        return self._invoke(lambda: self._game_info_response(self._games.get_game_info(game_id)))

    def get_backfill_earlier_turns(self, game_id: int) -> BackfillEarlierTurnsBody:
        enabled = self._invoke(lambda: self._games.get_backfill_earlier_turns(game_id))
        return BackfillEarlierTurnsBody(backfillEarlierTurns=enabled)

    def set_backfill_earlier_turns(self, game_id: int, enabled: bool) -> BackfillEarlierTurnsBody:
        stored = self._invoke(lambda: self._games.set_backfill_earlier_turns(game_id, enabled))
        return BackfillEarlierTurnsBody(backfillEarlierTurns=stored)

    def get_search_effort_level(self, game_id: int) -> SearchEffortLevelBody:
        level = self._invoke(lambda: self._games.get_search_effort_level(game_id))
        return SearchEffortLevelBody(searchEffortLevel=level)

    def set_search_effort_level(
        self, game_id: int, level: SearchEffortLevel
    ) -> SearchEffortLevelBody:
        stored = self._invoke(lambda: self._games.set_search_effort_level(game_id, level))
        return SearchEffortLevelBody(searchEffortLevel=stored)

    def stop_backfill_walks(self, game_id: int) -> WalkStopFollowUp:
        """Stop the game's accepted walks and return Core's follow-up for the route to run later.

        Only the stop goes through ``_invoke``. The follow-up runs in a
        background task, where an ``HTTPException`` has no response to reach;
        it logs rather than raises.
        """
        return self._invoke(lambda: stop_backfill_walks(process_in_flight_orchestrator(), game_id))

    def league_teams_for_game(self, game_id: int) -> LeagueTeamsResponse:
        """Forward the league team directory read. Planets.nu is called inside Core."""
        planets = self._planets_client_factory()
        return self._invoke(lambda: self._league_teams.teams_for_game(game_id, planets))

    def territory_movie(self, game_id: int, perspective: int) -> TerritoryMovieResponse:
        """Forward the packed Territory movie. Core packs it; this method does not."""
        planets = self._planets_client_factory()
        movies = TerritoryMovieService(self._games, self._turns, self._league_teams)
        return self._invoke(lambda: movies.for_perspective(game_id, perspective, planets))

    def viewpoint_eligibility(self, game_id: int, username: str) -> ViewpointEligibilityResponse:
        def work() -> ViewpointEligibilityResponse:
            info = self._games.get_game_info(game_id)
            allowed = ViewpointEligibilityService.eligible_perspectives(info, username)
            return ViewpointEligibilityResponse(perspectives=sorted(allowed))

        return self._invoke(work)

    def refresh_game_info(self, game_id: int, body: GameInfoUpdateRequest) -> BffGameInfoResponse:
        planets = self._planets_client_factory()

        def work() -> BffGameInfoResponse:
            return self._game_info_response(self._games.update_game_info(game_id, body, planets))

        return self._invoke(work)

    def load_all_turns_status(self, game_id: int, username: str) -> BffLoadAllTurnsStatusResponse:
        def work() -> BffLoadAllTurnsStatusResponse:
            core_status = self._load_all.load_all_turns_status_for_user(game_id, username)
            return BffLoadAllTurnsStatusResponse.model_validate(core_status.model_dump())

        return self._invoke(work)

    def iter_load_all_turns(
        self, game_id: int, username: str, password: str | None
    ) -> Iterator[LoadAllStreamItem]:
        params = RefreshGameInfoParams(username=username, password=password)
        planets = self._planets_client_factory()
        yield from self._load_all.iter_load_all_turns(game_id, params, planets)

    def ensure_turn(self, game_id: int, body: TurnEnsureRequest) -> TurnInfo:
        params = RefreshGameInfoParams(username=body.username, password=body.password)

        def work() -> TurnInfo:
            try:
                return self._turns.get_turn_info(game_id, body.perspective, body.turn)
            except NotFoundError:
                planets = self._planets_client_factory()
                return self._turns.ensure_turn_loaded(
                    game_id,
                    body.perspective,
                    body.turn,
                    params,
                    planets,
                )

        return self._invoke(work)

    def warp_well_coordinate_in_well(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        body: CoordinateInWarpWellRequest,
    ) -> CoordinateInWarpWellResponse:
        return self._invoke(
            lambda: coordinate_in_well(self._concepts, game_id, perspective, turn_number, body)
        )

    def warp_well_cells(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        planet_id: int,
        well_type: WarpWellTypeParam,
    ) -> WarpWellCellsResponse:
        return self._invoke(
            lambda: warp_well_cells(
                self._concepts,
                game_id,
                perspective,
                turn_number,
                planet_id,
                well_type,
            )
        )

    def stellar_cartography_sample(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        x: int,
        y: int,
    ) -> StellarCartographySampleResponse:
        return self._invoke(
            lambda: stellar_cartography_sample_at(
                self._concepts,
                game_id,
                perspective,
                turn_number,
                x,
                y,
            )
        )

    def stellar_cartography_turn_summary(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
    ) -> StellarCartographyTurnSummaryResponse:
        return self._invoke(
            lambda: stellar_cartography_turn_summary_handler(
                self._concepts,
                game_id,
                perspective,
                turn_number,
            )
        )

    def get_turn_info(self, game_id: int, perspective: int, turn_number: int) -> TurnInfo:
        return self._invoke(lambda: self._turns.get_turn_info(game_id, perspective, turn_number))

    def get_turn_analytics(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        analytic_id: str,
        *,
        diagnostics: Diagnostics = NOOP_DIAGNOSTICS,
        **kwargs: object,
    ) -> dict:
        return self._invoke(
            lambda: self._analytics.get_turn_analytics(
                game_id,
                perspective,
                turn_number,
                analytic_id,
                diagnostics=diagnostics,
                **kwargs,
            )
        )

    def get_scores_row_inference(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_id: int,
        *,
        diagnostics: Diagnostics = NOOP_DIAGNOSTICS,
    ) -> dict[str, object]:
        _ = diagnostics
        return self._invoke(
            lambda: self._analytics.get_scores_row_inference(
                game_id,
                perspective,
                turn_number,
                player_id,
            )
        )

    def iter_scores_table_inference_stream(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_ids: tuple[int, ...],
        *,
        username: str = "",
    ):
        yield from self._analytics.iter_scores_table_inference_stream(
            game_id,
            perspective,
            turn_number,
            player_ids,
            username=username,
        )

    def iter_fleet_table_stream(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_ids: tuple[int, ...],
        *,
        username: str = "",
    ):
        yield from self._analytics.iter_fleet_table_stream(
            game_id,
            perspective,
            turn_number,
            player_ids,
            username=username,
        )

    def get_inference_hull_catalog_mask(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_id: int,
    ) -> dict[str, object]:
        return self._invoke(
            lambda: self._analytics.get_inference_hull_catalog_mask(
                game_id,
                perspective,
                turn_number,
                player_id,
            )
        )

    def put_inference_hull_catalog_mask(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_id: int,
        enabled_hull_ids: list[int],
    ) -> dict[str, object]:
        return self._invoke(
            lambda: self._analytics.put_inference_hull_catalog_mask(
                game_id,
                perspective,
                turn_number,
                player_id,
                enabled_hull_ids,
            )
        )

    def reset_inference_hull_catalog_mask(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_id: int,
    ) -> dict[str, object]:
        return self._invoke(
            lambda: self._analytics.reset_inference_hull_catalog_mask(
                game_id,
                perspective,
                turn_number,
                player_id,
            )
        )

    def get_inference_global_pause_status(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
    ) -> dict[str, object]:
        return self._invoke(
            lambda: self._analytics.get_inference_global_pause_status(
                game_id,
                perspective,
                turn_number,
            )
        )

    def pause_inference_globally(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
    ) -> dict[str, object]:
        return self._invoke(
            lambda: self._analytics.pause_inference_globally(
                game_id,
                perspective,
                turn_number,
            )
        )

    def resume_inference_globally(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
    ) -> dict[str, object]:
        return self._invoke(
            lambda: self._analytics.resume_inference_globally(
                game_id,
                perspective,
                turn_number,
            )
        )

    def recompute_scores_inference(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
    ) -> dict[str, object]:
        return self._invoke(
            lambda: self._analytics.recompute_scores_inference(
                game_id,
                perspective,
                turn_number,
            )
        )

    def apply_homeworld_assertion(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        *,
        axis: HomeworldAssertionAxis,
        action: HomeworldAssertionAction,
        planet_id: int | None = None,
        sector_index: int | None = None,
        owner_slot: int | None = None,
        username: str = "",
    ) -> dict:
        return self._invoke(
            lambda: self._analytics.apply_homeworld_assertion(
                game_id,
                perspective,
                turn_number,
                axis=axis,
                action=action,
                planet_id=planet_id,
                sector_index=sector_index,
                owner_slot=owner_slot,
                username=username,
            )
        )

    def fleet_age_refetch_check(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        *,
        observed_generation: int | None,
    ) -> FleetAgeRefetchCheckResponse:
        return self._invoke(
            lambda: self._analytics.fleet_age_refetch_check(
                game_id,
                perspective,
                turn_number,
                observed_generation=observed_generation,
            )
        )

    def refresh_homeworld_locator(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        *,
        username: str = "",
    ) -> dict:
        return self._invoke(
            lambda: self._analytics.refresh_homeworld_locator(
                game_id,
                perspective,
                turn_number,
                username=username,
            )
        )


def get_core_client() -> CoreClient:
    """Build a Core facade over the live process service stack.

    Built on each call, so the facade never outlives a stack dropped by
    ``clear_backend_cache``. All state lives in the stack's services.
    """
    stack = get_process_service_stack()
    return CoreClient(
        game_service=stack.games,
        turn_load_service=stack.turns,
        load_all_turns_service=stack.load_all,
        turn_concept_service=stack.concepts,
        turn_analytic_service=stack.analytics,
        credential_service=stack.credentials,
        league_team_directory_service=stack.league_teams,
    )
