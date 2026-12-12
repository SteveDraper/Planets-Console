"""Chain-exact fleet-age refetch check for the homeworld locator map.

The map payload carries the ``fleetAgeObservedGeneration`` of the aggregate it
shows. ``fleet_age_refetch_check`` asks ``FleetAgeChangeClock.is_stale``, the
rule satisfaction uses, whether that aggregate is stale along the shown turn's
evidence chain. It reads only local documents and never ensures homeworld or
fleet.

``wire_fleet_age_identity_changed`` installs the production callback on fleet
persistence. The callback records the change on the durable change clock. It
does not ensure homeworld or fleet.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from api.analytics.fleet.ledger_persisted_event import FleetAgeIdentityChanged
from api.analytics.homeworld_locator.evidence_chain import HomeworldEvidenceChain
from api.concepts.homeworld_layout import homeworld_locator_inactive_reason
from api.errors import NotFoundError

if TYPE_CHECKING:
    from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
    from api.analytics.homeworld_locator.persistence import HomeworldLocatorPersistenceService
    from api.services.stored_turn_info_reader import TurnSettingsReader


@dataclass(frozen=True)
class FleetAgeRefetchCheck:
    """Whether the shown aggregate is fleet-age stale, and the clock generation read."""

    is_stale: bool
    generation: int


def fleet_age_refetch_check(
    persistence: HomeworldLocatorPersistenceService,
    turn_settings: TurnSettingsReader,
    *,
    game_id: int,
    perspective: int,
    turn: int,
    observed_generation: int | None,
) -> FleetAgeRefetchCheck:
    """Judge the aggregate shown at ``turn`` that observed ``observed_generation``.

    ``is_stale`` is False when no generation was served, the game state is
    missing, the shown or baseline turn is not stored, or the locator is
    inactive for the shown turn. ``generation`` is always the clock's, so a
    caller without a served generation can wait for it to move.
    """
    clock = persistence.get_fleet_age_change_clock(game_id, perspective)
    if observed_generation is None:
        return FleetAgeRefetchCheck(is_stale=False, generation=clock.generation)
    chain = _shown_evidence_chain(
        persistence,
        turn_settings,
        game_id=game_id,
        perspective=perspective,
        turn=turn,
    )
    return FleetAgeRefetchCheck(
        is_stale=chain is not None and clock.is_stale(observed_generation, chain.turns_read(turn)),
        generation=clock.generation,
    )


def _shown_evidence_chain(
    persistence: HomeworldLocatorPersistenceService,
    turn_settings: TurnSettingsReader,
    *,
    game_id: int,
    perspective: int,
    turn: int,
) -> HomeworldEvidenceChain | None:
    """The chain behind the map shown at ``turn``, or None when it shows no aggregate."""
    state = persistence.get_game_state(game_id)
    if state is None:
        return None
    try:
        if homeworld_locator_inactive_reason(turn_settings(game_id, perspective, turn)) is not None:
            return None
        return HomeworldEvidenceChain.from_baseline(
            turn_settings,
            game_id=game_id,
            perspective=perspective,
            baseline_turn=state.baseline_turn,
        )
    except NotFoundError:
        return None


def wire_fleet_age_identity_changed(
    fleet_persistence: FleetSnapshotPersistenceService,
    homeworld_persistence: HomeworldLocatorPersistenceService,
) -> None:
    """Point fleet build-turn identity changes at this homeworld store."""

    def on_changed(event: FleetAgeIdentityChanged) -> None:
        homeworld_persistence.record_fleet_age_identity_changed(event)

    fleet_persistence.on_fleet_age_identity_changed = on_changed
