"""Load scores held solutions for fleet inference ingest."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from api.analytics.export_context import (
    backfill_earlier_turns_disabled,
    make_analytic_query_context,
)
from api.analytics.export_types import ExportScope
from api.analytics.military_score_inference.inference_api_payload import (
    InferenceProductPayload,
)
from api.analytics.military_score_inference.uncharacterized_roster_types import (
    DepartureReceiver,
    ExactSetDeparturePin,
)
from api.analytics.options import TurnAnalyticsOptions
from api.analytics.scores.export_precedence import SearchStatus
from api.analytics.scores.export_services import ScoresExportContext
from api.analytics.scores.exports import held_scores_for_scope
from api.analytics.scores.host_turn_export import accelerated_backfill_host_turn_payload
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.models.game import TurnInfo
from api.serialization.uncharacterized_roster import (
    departure_pins_from_json,
    departure_receivers_from_json,
)


def _placeholders_from_product(
    product: InferenceProductPayload,
) -> tuple[dict[str, object], ...]:
    if product.placeholders is None:
        return ()
    return tuple(product.placeholders)


def _departure_pins_from_product(
    product: InferenceProductPayload,
) -> tuple[ExactSetDeparturePin, ...]:
    if not product.departure_pins:
        return ()
    return departure_pins_from_json(product.departure_pins)


def _departure_receivers_from_product(
    product: InferenceProductPayload,
) -> tuple[DepartureReceiver, ...] | None:
    if product.departure_receivers is None:
        return None
    return departure_receivers_from_json(product.departure_receivers)


@dataclass(frozen=True)
class FleetHeldInference:
    """Resolved scores held solutions, persist placeholders, exact-set pins and receivers.

    ``departure_receivers`` is empty when the row found none and None when it did
    not record them.
    """

    search_status: SearchStatus
    solutions: tuple[dict[str, object], ...]
    placeholders: tuple[dict[str, object], ...] = ()
    departure_pins: tuple[ExactSetDeparturePin, ...] = ()
    departure_receivers: tuple[DepartureReceiver, ...] | None = None

    @classmethod
    def from_product(
        cls,
        search_status: SearchStatus,
        solutions: Iterable[dict[str, object]],
        product: InferenceProductPayload,
    ) -> FleetHeldInference:
        """Held solutions with the fields decoded from the row's product payload."""
        return cls(
            search_status=search_status,
            solutions=tuple(solutions),
            placeholders=_placeholders_from_product(product),
            departure_pins=_departure_pins_from_product(product),
            departure_receivers=_departure_receivers_from_product(product),
        )


@dataclass(frozen=True)
class FleetInferenceMaterialization:
    """Scores inference refinement inputs; load_turn is required for held-solution lookup."""

    inference: FleetInferenceSupport
    load_turn: Callable[[int], TurnInfo | None]


@dataclass(frozen=True)
class FleetInferenceSupport:
    """Read-only scores inference access for fleet materialization."""

    scores_services: ScoresExportContext

    def held_inference_for_scoreboard_turn(
        self,
        *,
        game_id: int,
        perspective: int,
        scoreboard_turn: int,
        player_id: int,
        turn: TurnInfo,
        load_turn,
    ) -> FleetHeldInference:
        if self.scores_services.persistence is None:
            return FleetHeldInference(search_status="not_started", solutions=())

        query_turn = load_turn(scoreboard_turn)
        if query_turn is not None:
            ctx = make_analytic_query_context(
                turn,
                TurnAnalyticsOptions(),
                load_turn=load_turn,
                export_services={SCORES_ANALYTIC_ID: self.scores_services},
                game_id=game_id,
                perspective=perspective,
                read_backfill_earlier_turns=backfill_earlier_turns_disabled,
            )
            scope = ExportScope(
                game_id=game_id,
                perspective=perspective,
                turn=scoreboard_turn,
                player_id=player_id,
            )
            resolved = held_scores_for_scope(ctx, scope, turn=query_turn)
            payload = resolved.payload
            return FleetHeldInference.from_product(
                resolved.decision.search_status, payload.solutions, payload.product
            )

        persistence = self.scores_services.persistence

        def get_persisted_row(row_turn: int, row_player_id: int):
            return persistence.get_row(game_id, perspective, row_turn, row_player_id)

        backfill = accelerated_backfill_host_turn_payload(
            scoreboard_turn=scoreboard_turn,
            settings=turn.settings,
            get_persisted_row=get_persisted_row,
            player_id=player_id,
        )
        if backfill is None:
            return FleetHeldInference(search_status="not_started", solutions=())
        return FleetHeldInference.from_product(
            backfill.search_status, backfill.solutions, backfill.product
        )
