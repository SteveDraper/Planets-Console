"""HTTP transport for the homeworld fleet-age refetch check."""

from pydantic import BaseModel, ConfigDict, Field


class FleetAgeRefetchCheckResponse(BaseModel):
    """Whether the homeworld aggregate a map shows is fleet-age stale."""

    model_config = ConfigDict(populate_by_name=True)

    is_stale: bool = Field(
        alias="isStale",
        description=(
            "True when a turn on the shown turn's evidence chain changed after "
            "fleetAgeObservedGeneration. False when no generation was sent, or the "
            "turn has no homeworld aggregate to show."
        ),
    )
    generation: int = Field(
        description="Fleet-age change clock generation: count of build-turn identity changes.",
    )
