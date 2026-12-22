"""Load scores held solutions for fleet inference ingest."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from api.analytics.export_context import (
    backfill_earlier_turns_disabled,
    make_analytic_query_context,
)
from api.analytics.export_types import ExportScope
from api.analytics.military_score_inference.accelerated_start import scoreboard_host_turn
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
from api.analytics.scores.host_turn_export import payload_for_host_turn_from_row
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.concepts.accelerated_scoreboard import is_first_reliable_scoreboard_turn
from api.models.game import TurnInfo
from api.serialization.inference_row_persistence import PersistedInferenceRow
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
class FleetTurnInference:
    """What one scores row holds for the fleet ledger at its turn.

    ``row`` is the row's own result: pins, receivers and the builds of the segment
    the row's turn reports. ``window`` is the accelerated window's, set only at the
    first reliable turn; None there means the row holds no result for the window.
    """

    row: FleetHeldInference
    window: FleetHeldInference | None


@dataclass(frozen=True)
class FleetInferenceMaterialization:
    """Scores inference refinement inputs; load_turn serves the scores export's turn reads."""

    inference: FleetInferenceSupport
    load_turn: Callable[[int], TurnInfo | None]


@dataclass(frozen=True)
class FleetInferenceSupport:
    """Read-only scores inference access for fleet materialization."""

    scores_services: ScoresExportContext

    def held_inference_for_turn(
        self,
        *,
        game_id: int,
        perspective: int,
        player_id: int,
        turn: TurnInfo,
        load_turn: Callable[[int], TurnInfo | None],
    ) -> FleetTurnInference:
        """What the player's scores row at ``turn`` holds, read once.

        Fleet at a turn refines only from that turn's row, so the window comes
        from the same stored row as the rest and never from the backfill row.
        """
        if self.scores_services.persistence is None:
            return FleetTurnInference(
                row=FleetHeldInference(search_status="not_started", solutions=()),
                window=None,
            )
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
            turn=turn.settings.turn,
            player_id=player_id,
        )
        resolved = held_scores_for_scope(ctx, scope, turn=turn)
        return FleetTurnInference(
            row=FleetHeldInference.from_product(
                resolved.decision.search_status,
                resolved.payload.solutions,
                resolved.payload.product,
            ),
            window=_window_inference(resolved.snapshot.persisted_row, turn),
        )


def _window_inference(
    persisted_row: PersistedInferenceRow | None, turn: TurnInfo
) -> FleetHeldInference | None:
    """The accelerated window's result on the first reliable turn's stored row."""
    turn_number = turn.settings.turn
    if persisted_row is None or not is_first_reliable_scoreboard_turn(turn_number, turn.settings):
        return None
    window_host_turn = scoreboard_host_turn(turn_number - 1)
    if window_host_turn is None:
        return None
    payload = payload_for_host_turn_from_row(
        persisted_row, scoreboard_turn=turn_number, target_host_turn=window_host_turn
    )
    if payload is None:
        return None
    return FleetHeldInference.from_product(
        payload.search_status, payload.solutions, payload.product
    )
