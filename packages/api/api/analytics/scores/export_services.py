"""Per-analytic export service bundles for scores."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Protocol

from api.analytics.export_context import AnalyticQueryContext, export_service_for
from api.analytics.military_score_inference.inference_scheduler import (
    InferenceRowScheduler,
    get_inference_row_scheduler,
)
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.military_score_inference.inference_table_stream_registry import (
    controller_for_scope,
)
from api.analytics.military_score_inference.search_effort import SearchEffortLevel
from api.analytics.scores.hull_mask_overrides import HullMaskOverrides
from api.analytics.scores_assets import ANALYTIC_ID
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.services.stored_turn_info_reader import TurnSettingsReader


def _default_stream_token_resolver(scope: InferenceStreamScope) -> str | None:
    controller = controller_for_scope(scope)
    return controller.stream_token if controller is not None else None


class ScoresFleetTermReader(Protocol):
    """Holds one fleet turn's turn-scoped generation current for a block.

    Production passes fleet's ``held_turn_generation``, so its caller contract
    applies. Which fleet turn a scores scope reads is decided by the caller.
    """

    def __call__(
        self, game_id: int, perspective: int, player_id: int, fleet_turn: int, /
    ) -> AbstractContextManager[int]: ...


@dataclass(frozen=True)
class ScoresExportContext:
    """Inference services used by scores export ensure and materialization.

    ``mask_overrides`` is the service stack's one hull mask override store and
    ``fleet_term`` reads the stack's fleet ledger generations. They are the two
    terms of the scores epoch, so every bundle a stack builds carries the same
    instances, and every epoch reader (wire build, persist guard, orchestrator,
    exports and fleet's held read) forms the epoch from this bundle alone.

    ``turn_settings`` reads a stored turn's settings through the stack's one
    stored-turn reader, the same reader ``InferenceInvalidationService``
    holds, so both see a turn write's settings as soon as it is stored.

    ``search_effort_level`` reads a game's level. A scoreboard stream reads it once,
    when it opens; an export ensure reads it for each row it admits.
    """

    mask_overrides: HullMaskOverrides = field(kw_only=True)
    fleet_term: ScoresFleetTermReader = field(kw_only=True)
    turn_settings: TurnSettingsReader = field(kw_only=True)
    search_effort_level: Callable[[int], SearchEffortLevel] = field(kw_only=True)
    scheduler: InferenceRowScheduler = field(default_factory=get_inference_row_scheduler)
    resolve_stream_token: Callable[[InferenceStreamScope], str | None] = field(
        default_factory=lambda: _default_stream_token_resolver
    )
    persistence: InferenceRowPersistenceService | None = None


def resolve_scores_services(ctx: AnalyticQueryContext) -> ScoresExportContext:
    services = export_service_for(ctx, ANALYTIC_ID, ScoresExportContext)
    if services is not None:
        return services

    injected = ctx.export_services.get(ANALYTIC_ID)
    if injected is None:
        raise RuntimeError(
            f"Scores export requires {ANALYTIC_ID!r} in ctx.export_services; "
            "inject ScoresExportContext via TurnAnalyticService or test helpers."
        )
    raise RuntimeError(
        f"Scores export_services[{ANALYTIC_ID!r}] must be ScoresExportContext, "
        f"got {type(injected).__name__}."
    )
