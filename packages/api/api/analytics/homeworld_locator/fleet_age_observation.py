"""Fleet-age reads behind every homeworld evidence aggregate write.

A writer reads the change clock, then the roster ledger stamps, in that order
(``read_fleet_age_observation``), so any identity change the stamps miss is
newer than the generation the aggregate stores. ``stored_observed_generation``
decides that stored generation for all three writers (refine step, floor
rewrite, baseline floor write).
"""

from __future__ import annotations

from dataclasses import dataclass

from api.analytics.homeworld_locator.compute_services import HomeworldLocatorComputeServices
from api.analytics.homeworld_locator.evidence_chain import HomeworldEvidenceChain
from api.analytics.homeworld_locator.fleet_age_input import (
    FleetAgeInputStamp,
    read_fleet_age_input_stamp,
)
from api.analytics.homeworld_locator.types import FleetAgeChangeClock, HomeworldEvidenceAggregate
from api.models.game import TurnInfo


@dataclass(frozen=True)
class EvidencePrior:
    """The prior aggregate a refine reads, with the chain that judges its staleness."""

    aggregate: HomeworldEvidenceAggregate
    chain: HomeworldEvidenceChain


@dataclass(frozen=True)
class FleetAgeObservation:
    """The change clock read before the ledger stamps of one refine turn."""

    clock: FleetAgeChangeClock
    stamp: FleetAgeInputStamp


def read_fleet_age_observation(
    services: HomeworldLocatorComputeServices,
    *,
    turn: TurnInfo,
) -> FleetAgeObservation:
    """Read the change clock, then every roster player's ledger at ``turn``."""
    clock = services.persistence.get_fleet_age_change_clock(
        services.game_id,
        services.perspective,
    )
    stamp = read_fleet_age_input_stamp(
        services.fleet_persistence,
        game_id=services.game_id,
        perspective=services.perspective,
        turn=turn,
    )
    return FleetAgeObservation(clock=clock, stamp=stamp)


def is_fleet_age_stale(
    aggregate: HomeworldEvidenceAggregate,
    *,
    clock: FleetAgeChangeClock,
    chain: HomeworldEvidenceChain,
) -> bool:
    """True when a turn on ``aggregate``'s evidence chain changed after its observation."""
    return clock.is_stale(
        aggregate.fleet_age_observed_generation,
        chain.turns_read(aggregate.turn),
    )


def stored_observed_generation(
    observation: FleetAgeObservation,
    prior: EvidencePrior | None,
) -> int:
    """The observed generation an aggregate refined from ``prior`` stores.

    The observation's generation when the prior is fleet-age current or absent
    (a floor write). A stale prior's own generation otherwise: the prior's chain
    is inside the new aggregate's, so the result is stale until both are refined
    again.
    """
    if prior is not None and is_fleet_age_stale(
        prior.aggregate,
        clock=observation.clock,
        chain=prior.chain,
    ):
        return prior.aggregate.fleet_age_observed_generation
    return observation.clock.generation
