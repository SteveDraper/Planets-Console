"""Resolve homeworld locator services from AnalyticQueryContext."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from api.analytics.export_context import AnalyticQueryContext
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.homeworld_locator.constants import ANALYTIC_ID
from api.analytics.homeworld_locator.evidence_chain import HomeworldEvidenceChain
from api.analytics.homeworld_locator.persistence import HomeworldLocatorPersistenceService
from api.errors import ValidationError
from api.models.game import GameInfo, TurnInfo
from api.services.stored_turn_info_reader import TurnSettingsReader


@dataclass(frozen=True)
class HomeworldLocatorComputeServices:
    """Injected services for homeworld locator ensure and compute."""

    persistence: HomeworldLocatorPersistenceService
    game_id: int
    perspective: int
    load_turn: Callable[[int], TurnInfo | None]
    list_stored_turns: Callable[[], list[int]]
    fleet_persistence: FleetSnapshotPersistenceService
    """Fleet ledgers read for build-turn stamps. Callers share this with fleet compute services."""
    turn_settings: TurnSettingsReader
    """Stored turn settings; the evidence chain is built from the baseline turn's."""
    game_info: GameInfo | None = None
    """Optional roster for Player.id ↔ perspective slot mapping via GameService."""

    def invalidation_generation(self) -> int:
        """This perspective's evidence generation. Read it before the inputs of a save."""
        return self.persistence.invalidation_generation(self.game_id, self.perspective)

    def evidence_chain(self, baseline_turn: int) -> HomeworldEvidenceChain:
        """This perspective's evidence chain, rooted at ``baseline_turn``.

        Raises ``NotFoundError`` when the baseline turn is not stored.
        """
        return HomeworldEvidenceChain.from_baseline(
            self.turn_settings,
            game_id=self.game_id,
            perspective=self.perspective,
            baseline_turn=baseline_turn,
        )


def resolve_homeworld_services(ctx: AnalyticQueryContext) -> HomeworldLocatorComputeServices:
    injected = ctx.export_services.get(ANALYTIC_ID)
    if injected is None:
        raise ValidationError(f"Homeworld locator requires {ANALYTIC_ID!r} in ctx.export_services")
    if not isinstance(injected, HomeworldLocatorComputeServices):
        raise ValidationError(
            f"export_services[{ANALYTIC_ID!r}] must be HomeworldLocatorComputeServices, "
            f"got {type(injected).__name__}"
        )
    return injected


def build_ephemeral_homeworld_services(
    *,
    persistence: HomeworldLocatorPersistenceService,
    fleet_persistence: FleetSnapshotPersistenceService,
    game_id: int,
    perspective: int,
    load_turn: Callable[[int], TurnInfo | None],
    turn_settings: TurnSettingsReader,
    list_stored_turns: Callable[[], list[int]] | None = None,
    game_info: GameInfo | None = None,
) -> HomeworldLocatorComputeServices:
    def _list_stored() -> list[int]:
        if list_stored_turns is not None:
            return list_stored_turns()
        # Fallback: probe common early turns when tests only wire load_turn.
        found: list[int] = []
        for turn_number in range(1, 512):
            if load_turn(turn_number) is not None:
                found.append(turn_number)
            elif found:
                break
        return found

    return HomeworldLocatorComputeServices(
        persistence=persistence,
        game_id=game_id,
        perspective=perspective,
        load_turn=load_turn,
        list_stored_turns=_list_stored,
        fleet_persistence=fleet_persistence,
        turn_settings=turn_settings,
        game_info=game_info,
    )
