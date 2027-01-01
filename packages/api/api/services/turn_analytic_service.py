"""Turn analytic dispatch via the Core analytics registry."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import partial
from typing import TYPE_CHECKING, NamedTuple

from api.analytics import TurnAnalyticsOptions
from api.analytics.compute_context import AnalyticComputeContext
from api.analytics.export_context import (
    AnalyticQueryContext,
    EnsureTurn,
    TurnFetchOutcome,
    make_analytic_query_context,
)
from api.analytics.fleet import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.fleet.counterparty_ledger import counterparty_fleet_loader
from api.analytics.fleet.held_solutions import FleetInferenceMaterialization, FleetInferenceSupport
from api.analytics.fleet.injected_services import FleetComputeServices
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.homeworld_locator.compute_services import HomeworldLocatorComputeServices
from api.analytics.homeworld_locator.constants import ANALYTIC_ID as HOMEWORLD_ANALYTIC_ID
from api.analytics.homeworld_locator.fleet_age_refetch import fleet_age_refetch_check
from api.analytics.homeworld_locator.persistence import HomeworldLocatorPersistenceService
from api.analytics.registry import dispatch_turn_analytic
from api.analytics.scores.export_services import ScoresExportContext
from api.analytics.scores.hull_mask_overrides import HullMaskOverrides
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.analytics.visibility.compute_services import VisibilityComputeServices
from api.analytics.visibility.constants import ANALYTIC_ID as VISIBILITY_ANALYTIC_ID
from api.analytics.visibility.persistence import VisibilityPersistenceService
from api.compute.batch_compute import ensure_table_map_compute
from api.compute.diagnostics import ShellContextKey, get_compute_diagnostics_controller
from api.diagnostics import NOOP_DIAGNOSTICS, Diagnostics
from api.errors import LoginCredentialsRequiredError, NotFoundError, UpstreamPlanetsError
from api.models.game import TurnInfo
from api.planets_nu import PlanetsNuClient
from api.serialization.per_game_settings import SEARCH_EFFORT_LEVEL
from api.services.homeworld_assertion_service import HomeworldAssertionService
from api.services.in_flight_orchestrator import OrchestratorResolver, ResolvingScopeNodeViews
from api.services.inference_hull_catalog_service import InferenceHullCatalogService
from api.services.inference_invalidation_service import InferenceInvalidationService
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.services.stored_turn_info_reader import TurnSettingsReader
from api.services.turn_load_service import TurnLoadService
from api.storage.base import StorageBackend
from api.transport.connections_options import FlareConnectionMode
from api.transport.fleet_age_refetch import FleetAgeRefetchCheckResponse
from api.transport.game_info_update import RefreshGameInfoParams
from api.transport.homeworld_assertions import (
    HomeworldAssertionAction,
    HomeworldAssertionAxis,
)

if TYPE_CHECKING:
    from api.analytics.exports.catalog import AnalyticExportCatalog
    from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler


class AnalyticStateServices(NamedTuple):
    """The analytic state owners over one storage backend that a ``TurnAnalyticService`` reads.

    Built wired by ``api.services.stack.build_analytic_state_services``.
    """

    storage: StorageBackend
    mask_overrides: HullMaskOverrides
    inference_persistence: InferenceRowPersistenceService
    inference_invalidation: InferenceInvalidationService
    inference_scheduler: InferenceRowScheduler
    fleet_persistence: FleetSnapshotPersistenceService
    homeworld_persistence: HomeworldLocatorPersistenceService
    visibility_persistence: VisibilityPersistenceService
    turn_settings: TurnSettingsReader


class TurnAnalyticService:
    """Compute registered turn analytics for a game, perspective, and turn."""

    def __init__(
        self,
        turns: TurnLoadService,
        state: AnalyticStateServices,
        *,
        orchestrator: OrchestratorResolver,
        planets_client_factory: Callable[[], PlanetsNuClient] | None = None,
    ) -> None:
        self._turns = turns
        self._scope_views = ResolvingScopeNodeViews(orchestrator)
        self._planets_client_factory = planets_client_factory or PlanetsNuClient.from_config
        self._storage = state.storage
        self._mask_overrides = state.mask_overrides
        self._hull_catalog_masks = InferenceHullCatalogService(turns, state.mask_overrides)
        self._inference_persistence = state.inference_persistence
        self._inference_invalidation = state.inference_invalidation
        self._inference_scheduler = state.inference_scheduler
        self._fleet_persistence = state.fleet_persistence
        self._homeworld_persistence = state.homeworld_persistence
        self._visibility_persistence = state.visibility_persistence
        self._turn_settings = state.turn_settings

    def _load_scoreboard_turn(
        self,
        game_id: int,
        perspective: int,
    ) -> Callable[[int], TurnInfo | None]:
        def load_scoreboard_turn(stored_turn_number: int) -> TurnInfo | None:
            try:
                return self._turns.get_turn_info(
                    game_id,
                    perspective,
                    stored_turn_number,
                )
            except OSError, ValueError, KeyError, NotFoundError:
                return None

        return load_scoreboard_turn

    def _open_table_stream_query_context(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        *,
        username: str,
    ) -> tuple[TurnInfo, AnalyticQueryContext]:
        """Build a table stream's query context and make its shell the operator shell.

        Every table-stream open notifies, whoever the caller is (the BFF for the
        SPA, or a direct Core stream request), so compute diagnostics scope
        freeze to that shell before the stream submits anything. A turn that
        cannot be loaded raises before the notify, so it moves nothing. Other
        entry points (table and map batches, agents, exports) do not notify:
        they must not move the operator shell.
        """
        turn, query_ctx = self._build_analytic_query_context(
            game_id,
            perspective,
            turn_number,
            username=username,
        )
        get_compute_diagnostics_controller().on_shell_context(
            ShellContextKey(game_id=game_id, perspective=perspective, turn=turn_number)
        )
        return turn, query_ctx

    def _build_analytic_query_context(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        *,
        username: str = "",
        options: TurnAnalyticsOptions | None = None,
        export_registry: Mapping[str, AnalyticExportCatalog] | None = None,
    ) -> tuple[TurnInfo, AnalyticQueryContext]:
        """Build the shared query context for all in-process compute callers.

        ``username`` wires ``ctx.ensure_turn`` (login-backed loadturn). Empty
        skips auto-fetch, the opening-turn fetch included. Compute-service
        bundles do not carry this hook.
        """
        turn = self._turns.get_turn_info(game_id, perspective, turn_number)
        ctx = make_analytic_query_context(
            turn,
            options or TurnAnalyticsOptions(),
            game_id=game_id,
            perspective=perspective,
            load_turn=self._load_scoreboard_turn(game_id, perspective),
            export_registry=export_registry,
            export_services=self._turn_export_services(game_id, perspective),
            ensure_turn=self._ensure_turn_loader(game_id, perspective, username),
            opening_turn_attempts=self._turns.opening_turn_attempts,
            storage=self._storage,
        )
        return turn, ctx

    def get_turn_analytics(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        analytic_id: str,
        *,
        connection_warp_speed: int | None = None,
        connection_gravitonic_movement: bool = False,
        connection_flare_mode: FlareConnectionMode | str = FlareConnectionMode.OFF,
        connection_flare_depth: int = 1,
        connection_include_illustrative_routes: bool = False,
        diagnostics: Diagnostics = NOOP_DIAGNOSTICS,
        username: str = "",
    ) -> dict:
        """Dispatch a registered turn analytic.

        Analytics with a compute profile and ``route_table_map=True`` are
        ensured through the orchestrator first (batch fan-out, cache-hit
        inline short-circuit). ``compute()`` then shapes the table/map wire.

        ``username`` is an optional turn-load credential for analytics that may
        auto-ensure missing turns (stored account API key lookup). Empty skips
        turn-load ensure.
        """
        options = TurnAnalyticsOptions(
            connection_warp_speed=connection_warp_speed,
            connection_gravitonic_movement=connection_gravitonic_movement,
            connection_flare_mode=connection_flare_mode,
            connection_flare_depth=connection_flare_depth,
            connection_include_illustrative_routes=connection_include_illustrative_routes,
            diagnostics=diagnostics,
        )
        turn, exports = self._build_analytic_query_context(
            game_id,
            perspective,
            turn_number,
            username=username,
            options=options,
        )
        ensure_table_map_compute(exports, analytic_id, turn)
        # The ensure can store the prior turn, which re-normalizes this one.
        compute_ctx = AnalyticComputeContext(
            turn=self._turns.get_turn_info(game_id, perspective, turn_number),
            options=options,
            exports=exports,
            diagnostics=options.diagnostics,
        )
        return dispatch_turn_analytic(analytic_id, compute_ctx)

    def export_query_context(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        *,
        username: str = "",
        export_registry: Mapping[str, AnalyticExportCatalog] | None = None,
    ) -> AnalyticQueryContext:
        """Build an analytic query context for in-process hatch-read / probe / admit.

        Does not dispatch table/map compute. ``username`` enables login-backed
        dependency-turn fill on live ensure; hatch-read does not auto-load turns.
        """
        _turn, ctx = self._build_analytic_query_context(
            game_id,
            perspective,
            turn_number,
            username=username,
            export_registry=export_registry,
        )
        return ctx

    def _turn_export_services(
        self,
        game_id: int,
        perspective: int,
    ) -> dict[str, object]:
        scores_services = self._scores_export_context()
        return {
            SCORES_ANALYTIC_ID: scores_services,
            FLEET_ANALYTIC_ID: self._fleet_compute_services(
                game_id,
                perspective,
                scores_services=scores_services,
            ),
            HOMEWORLD_ANALYTIC_ID: self._homeworld_compute_services(
                game_id,
                perspective,
            ),
            VISIBILITY_ANALYTIC_ID: VisibilityComputeServices(self._visibility_persistence),
        }

    def _ensure_turn_loader(
        self,
        game_id: int,
        perspective: int,
        username: str,
    ) -> EnsureTurn | None:
        """Build a turn-ensure hook when a turn-load username credential is present."""
        trimmed = username.strip()
        if not trimmed:
            return None

        def ensure_turn(turn_number: int) -> TurnFetchOutcome:
            """Store a missing turn via the login's stored account API key, decoding nothing."""
            try:
                self._turns.ensure_turn_stored(
                    game_id,
                    perspective,
                    turn_number,
                    RefreshGameInfoParams(username=trimmed),
                    self._planets_client_factory(),
                )
            except LoginCredentialsRequiredError:
                return TurnFetchOutcome.MISSING_LOGIN
            except UpstreamPlanetsError, NotFoundError, OSError:
                return TurnFetchOutcome.FAILED
            return TurnFetchOutcome.STORED

        return ensure_turn

    def _homeworld_compute_services(
        self,
        game_id: int,
        perspective: int,
    ) -> HomeworldLocatorComputeServices:
        load_turn = self._load_scoreboard_turn(game_id, perspective)

        def list_stored_turns() -> list[int]:
            return self._turns.list_stored_turn_numbers(game_id, perspective)

        return HomeworldLocatorComputeServices(
            persistence=self._homeworld_persistence,
            game_id=game_id,
            perspective=perspective,
            load_turn=load_turn,
            list_stored_turns=list_stored_turns,
            fleet_persistence=self._fleet_persistence,
            turn_settings=self._turn_settings,
        )

    def _fleet_compute_services(
        self,
        game_id: int,
        perspective: int,
        *,
        scores_services: ScoresExportContext,
    ) -> FleetComputeServices:
        load_turn = self._load_scoreboard_turn(game_id, perspective)
        return FleetComputeServices(
            persistence=self._fleet_persistence,
            game_id=game_id,
            perspective=perspective,
            load_turn=load_turn,
            scope_views=self._scope_views,
            ship_id_census=partial(self._turns.ship_id_census, game_id, perspective),
            opening_starter_evidence=partial(
                self._turns.opening_starter_evidence, game_id, perspective
            ),
            inference_materialization=FleetInferenceMaterialization(
                inference=FleetInferenceSupport(scores_services=scores_services),
                load_turn=load_turn,
            ),
        )

    def _scores_export_context(self) -> ScoresExportContext:
        return ScoresExportContext(
            mask_overrides=self._mask_overrides,
            fleet_term=self._fleet_persistence.held_turn_generation,
            turn_settings=self._turn_settings,
            search_effort_level=SEARCH_EFFORT_LEVEL.reader(self._storage),
            persistence=self._inference_persistence,
            scheduler=self._inference_scheduler,
        )

    def get_scores_row_inference(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_id: int,
    ) -> dict[str, object]:
        from api.analytics.military_score_inference.prior_turn_fleet_torp_overlay import (
            resolve_prior_turn_fleet_torp_overlay,
        )
        from api.analytics.scores import get_scores_row_inference

        resolved_mask = self._hull_catalog_masks.resolve_mask_for_player(
            game_id,
            perspective,
            turn_number,
            player_id,
        )
        turn, query_ctx = self._build_analytic_query_context(game_id, perspective, turn_number)
        fleet_resolution = resolve_prior_turn_fleet_torp_overlay(
            turn=turn,
            player_id=player_id,
            load_turn=query_ctx.load_turn,
            export_services=query_ctx.export_services,
            ensure=True,
        )
        # The ensure can store the prior turn, which re-normalizes this one.
        return get_scores_row_inference(
            self._turns.get_turn_info(game_id, perspective, turn_number),
            player_id,
            perspective=perspective,
            load_scoreboard_turn=query_ctx.load_turn,
            resolved_mask=resolved_mask,
            prior_fleet=fleet_resolution,
            load_counterparty_fleet=counterparty_fleet_loader(
                query_ctx,
                game_id=game_id,
                perspective=perspective,
                settings=turn.settings,
                turn_number=turn_number,
            ),
        )

    def iter_scores_table_inference_stream(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_ids: tuple[int, ...],
        username: str = "",
    ):
        from api.analytics.military_score_inference.prior_turn_fleet_resolution import (
            PriorTurnFleetTorpResolution,
        )
        from api.analytics.military_score_inference.prior_turn_fleet_torp_overlay import (
            resolve_prior_turn_fleet_torp_overlay,
            schedule_background_prior_turn_fleet_warm,
        )
        from api.analytics.scores import iter_scores_table_inference_stream

        turn, query_ctx = self._open_table_stream_query_context(
            game_id,
            perspective,
            turn_number,
            username=username,
        )
        from api.analytics.military_score_inference.inference_admission import (
            is_build_inference_available,
        )

        if not is_build_inference_available(turn):
            return iter(())

        # Read before anything is scheduled, so an unreadable record starts no work.
        search_effort_level = SEARCH_EFFORT_LEVEL.read(self._storage, game_id)
        export_services = query_ctx.export_services
        load_turn = query_ctx.load_turn

        schedule_background_prior_turn_fleet_warm(
            query_context=query_ctx,
            player_ids=player_ids,
        )

        def resolve_fleet_torp_resolution_for_player(
            player_id: int,
        ) -> PriorTurnFleetTorpResolution:
            return resolve_prior_turn_fleet_torp_overlay(
                turn=turn,
                player_id=player_id,
                load_turn=load_turn,
                export_services=export_services,
            )

        return iter_scores_table_inference_stream(
            turn,
            player_ids,
            game_id=game_id,
            perspective=perspective,
            reload_host_turn=partial(self._turns.get_turn_info, game_id, perspective, turn_number),
            search_effort_level=search_effort_level,
            load_scoreboard_turn=load_turn,
            resolve_fleet_torp_resolution_for_player=resolve_fleet_torp_resolution_for_player,
            export_services=export_services,
            persistence=self._inference_persistence,
            scheduler=self._inference_scheduler,
            query_context=query_ctx,
        )

    def iter_fleet_table_stream(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_ids: tuple[int, ...],
        username: str = "",
    ):
        from api.analytics.fleet import iter_fleet_table_stream
        from api.analytics.fleet.fleet_table_stream_scheduler import (
            get_fleet_table_stream_scheduler,
        )

        turn, query_ctx = self._open_table_stream_query_context(
            game_id,
            perspective,
            turn_number,
            username=username,
        )
        fleet_services = query_ctx.export_services[FLEET_ANALYTIC_ID]
        return iter_fleet_table_stream(
            turn,
            player_ids,
            game_id=game_id,
            perspective=perspective,
            reload_host_turn=partial(self._turns.get_turn_info, game_id, perspective, turn_number),
            fleet_services=fleet_services,
            persistence=self._fleet_persistence,
            scheduler=get_fleet_table_stream_scheduler(),
            query_context=query_ctx,
        )

    def shutdown_background_workers(self) -> None:
        self._inference_scheduler.shutdown()

    def _inference_scheduler_scope(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
    ):
        from api.analytics.military_score_inference.inference_stream_scope import (
            InferenceStreamScope,
        )

        scope = InferenceStreamScope(
            game_id=game_id,
            perspective=perspective,
            turn_number=turn_number,
        )
        return scope, self._inference_scheduler

    def get_inference_global_pause_status(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
    ) -> dict[str, object]:
        scope, scheduler = self._inference_scheduler_scope(
            game_id,
            perspective,
            turn_number,
        )
        return scheduler.global_pause_status(scope)

    def pause_inference_globally(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
    ) -> dict[str, object]:
        scope, scheduler = self._inference_scheduler_scope(
            game_id,
            perspective,
            turn_number,
        )
        return scheduler.pause_globally(scope)

    def resume_inference_globally(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
    ) -> dict[str, object]:
        scope, scheduler = self._inference_scheduler_scope(
            game_id,
            perspective,
            turn_number,
        )
        return scheduler.resume_globally(scope)

    def get_inference_hull_catalog_mask(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_id: int,
    ) -> dict[str, object]:
        return self._hull_catalog_masks.hull_catalog_mask_payload(
            game_id,
            perspective,
            turn_number,
            player_id,
        )

    def put_inference_hull_catalog_mask(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_id: int,
        enabled_hull_ids: list[int],
    ) -> dict[str, object]:
        change = self._hull_catalog_masks.put_user_mask(
            game_id,
            perspective,
            turn_number,
            player_id,
            enabled_hull_ids,
        )
        self._inference_invalidation.on_hull_mask_changed(
            game_id,
            perspective,
            turn_number,
            player_id,
            deleted=change.deleted,
        )
        return change.payload

    def reset_inference_hull_catalog_mask(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        player_id: int,
    ) -> dict[str, object]:
        change = self._hull_catalog_masks.reset_user_mask(
            game_id,
            perspective,
            turn_number,
            player_id,
        )
        self._inference_invalidation.on_hull_mask_changed(
            game_id,
            perspective,
            turn_number,
            player_id,
            deleted=change.deleted,
        )
        return change.payload

    def recompute_scores_inference(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
    ) -> dict[str, object]:
        self._inference_invalidation.recompute_host_turn(
            game_id,
            perspective,
            turn_number,
        )
        scope, scheduler = self._inference_scheduler_scope(
            game_id,
            perspective,
            turn_number,
        )
        return scheduler.global_pause_status(scope)

    def _homeworld_assertion_service(
        self,
        game_id: int,
        perspective: int,
        *,
        username: str = "",
    ):
        load_turn = self._load_scoreboard_turn(game_id, perspective)

        def rematerialize(turn_number: int) -> dict:
            return self.get_turn_analytics(
                game_id,
                perspective,
                turn_number,
                HOMEWORLD_ANALYTIC_ID,
                username=username,
            )

        return HomeworldAssertionService(
            persistence=self._homeworld_persistence,
            load_turn=load_turn,
            game_id=game_id,
            perspective=perspective,
            rematerialize=rematerialize,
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
        return self._homeworld_assertion_service(
            game_id,
            perspective,
            username=username,
        ).apply_assertion(
            axis=axis,
            action=action,
            turn_number=turn_number,
            planet_id=planet_id,
            sector_index=sector_index,
            owner_slot=owner_slot,
        )

    def fleet_age_refetch_check(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        *,
        observed_generation: int | None,
    ) -> FleetAgeRefetchCheckResponse:
        """Whether the homeworld aggregate shown at ``turn_number`` is fleet-age stale.

        Reads local documents only. Does not ensure homeworld or wake fleet.
        """
        check = fleet_age_refetch_check(
            self._homeworld_persistence,
            self._turn_settings,
            game_id=game_id,
            perspective=perspective,
            turn=turn_number,
            observed_generation=observed_generation,
        )
        return FleetAgeRefetchCheckResponse(is_stale=check.is_stale, generation=check.generation)

    def refresh_homeworld_locator(
        self,
        game_id: int,
        perspective: int,
        turn_number: int,
        *,
        username: str = "",
    ) -> dict:
        return self._homeworld_assertion_service(
            game_id,
            perspective,
            username=username,
        ).refresh(
            turn_number=turn_number,
        )
