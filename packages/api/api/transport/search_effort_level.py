"""HTTP body for reading and writing the search effort level."""

from pydantic import BaseModel, Field

from api.models.search_effort_level import SearchEffortLevel
from api.serialization.per_game_settings import SEARCH_EFFORT_LEVEL


class SearchEffortLevelBody(BaseModel):
    """The only field on a search effort level read or write."""

    model_config = {"populate_by_name": True, "extra": "forbid"}

    search_effort_level: SearchEffortLevel = Field(
        alias=SEARCH_EFFORT_LEVEL.field,
        title="Search effort level",
    )
