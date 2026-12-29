"""Per-row inference NDJSON stream session state."""

from __future__ import annotations

import queue
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from api.analytics.export_context import AnalyticQueryContext
from api.analytics.military_score_inference.hull_catalog_mask import ResolvedHullCatalogMask
from api.analytics.military_score_inference.inference_cancel import InferenceCancelToken
from api.analytics.military_score_inference.inference_stream_domain_events import (
    InferenceStreamDomainEvent,
)
from api.analytics.military_score_inference.models import InferenceObservation
from api.analytics.military_score_inference.prior_turn_fleet_resolution import (
    FleetTorpInputStatus,
    PriorTurnFleetTorpResolution,
)
from api.analytics.military_score_inference.search_effort import (
    DEFAULT_SEARCH_EFFORT_LEVEL,
    SearchEffortLevel,
)
from api.models.game import TurnInfo

if TYPE_CHECKING:
    from api.services.inference_row_persistence_service import InferenceRowPersistenceService


@dataclass
class InferenceRowStreamSession:
    """Per-row NDJSON stream state shared between the request thread and workers.

    ``prior_fleet`` is frozen and replaced whole by each tier wire build, so a
    worker never reads parts of two resolutions. None means none was resolved.

    ``search_effort_level`` sets the limits of a ladder built from this session. A
    ladder keeps the limits it was built with.

    ``improves_stored_row`` marks a re-run: this run solves again, at a higher
    level, a row whose limits cut its search off. The stored row stays, and stays
    the turn's evidence, until this run saves its own.
    """

    player_id: int
    observation: InferenceObservation
    turn: TurnInfo
    game_id: int
    perspective: int
    turn_number: int
    load_scoreboard_turn: Callable[[int], TurnInfo | None] | None = None
    export_services: Mapping[str, object] = field(default_factory=dict)
    query_context: AnalyticQueryContext | None = None
    resolved_mask: ResolvedHullCatalogMask | None = None
    prior_fleet: PriorTurnFleetTorpResolution | None = None
    search_effort_level: SearchEffortLevel = DEFAULT_SEARCH_EFFORT_LEVEL
    improves_stored_row: bool = False
    persistence: InferenceRowPersistenceService | None = None
    cancel_token: InferenceCancelToken = field(default_factory=InferenceCancelToken)
    event_queue: queue.Queue[InferenceStreamDomainEvent] = field(default_factory=queue.Queue)
    run_id: str = field(default_factory=lambda: str(uuid.uuid4()))

    def is_stored_row_still_evidence(self) -> bool:
        """Whether this is a re-run whose old row is still stored, so later turns read that row."""
        return (
            self.improves_stored_row
            and self.persistence is not None
            and self.persistence.has_row(
                self.game_id, self.perspective, self.turn_number, self.player_id
            )
        )

    @property
    def fleet_torp_input_status(self) -> FleetTorpInputStatus | None:
        """Input status of the resolved prior fleet; None before one is resolved."""
        prior_fleet = self.prior_fleet
        return None if prior_fleet is None else prior_fleet.input_status
