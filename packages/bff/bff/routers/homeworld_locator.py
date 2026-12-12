"""BFF homeworld locator assertion and refresh routes (#37).

Included from the analytics router at prefix ``/homeworld-locator`` so paths match
``/analytics/homeworld-locator/assertions`` and ``.../refresh``.
"""

from api.transport.fleet_age_refetch import FleetAgeRefetchCheckResponse
from api.transport.homeworld_assertions import HomeworldAssertionRequest
from fastapi import APIRouter, Query

from bff.core_client import get_core_client

router = APIRouter()


@router.post("/assertions")
def post_homeworld_locator_assertion(
    body: HomeworldAssertionRequest,
    game_id: int = Query(..., alias="gameId"),
    turn: int = Query(..., ge=1),
    perspective: int = Query(..., ge=0),
    username: str = Query(""),
):
    """Upsert or revoke a homeworld location or ownership assertion."""
    return get_core_client().apply_homeworld_assertion(
        game_id,
        perspective,
        turn,
        axis=body.axis,
        action=body.action,
        planet_id=body.planet_id,
        sector_index=body.sector_index,
        owner_slot=body.owner_slot,
        username=username,
    )


@router.get("/fleet-age-refetch", response_model=FleetAgeRefetchCheckResponse)
def get_homeworld_fleet_age_refetch(
    game_id: int = Query(..., alias="gameId"),
    turn: int = Query(..., ge=1),
    perspective: int = Query(..., ge=0),
    fleet_age_observed_generation: int | None = Query(
        None,
        alias="fleetAgeObservedGeneration",
        ge=0,
    ),
) -> FleetAgeRefetchCheckResponse:
    """Whether the homeworld aggregate the map shows at ``turn`` is fleet-age stale.

    ``fleetAgeObservedGeneration`` is the value the map payload carried; without
    it ``isStale`` is false and only the clock ``generation`` is answered. Does
    not ensure homeworld or fleet.
    """
    return get_core_client().fleet_age_refetch_check(
        game_id,
        perspective,
        turn,
        observed_generation=fleet_age_observed_generation,
    )


@router.post("/refresh")
def post_homeworld_locator_refresh(
    game_id: int = Query(..., alias="gameId"),
    turn: int = Query(..., ge=1),
    perspective: int = Query(..., ge=0),
    username: str = Query(""),
):
    """Wipe machine homeworld state and rebuild via ensure (asserts preserved)."""
    return get_core_client().refresh_homeworld_locator(
        game_id,
        perspective,
        turn,
        username=username,
    )
