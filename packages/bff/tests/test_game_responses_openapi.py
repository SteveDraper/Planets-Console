"""BFF OpenAPI documents the real properties of game and shell bodies."""

import pytest
from bff.app import app
from bff.routers.shell import ShellBootstrapResponse
from bff.transport.game_responses import (
    BffGameInfoResponse,
    BffTurnInfoResponse,
    StellarCartographyTurnSummaryResponse,
    StoredTurnPerspectivesResponse,
    ViewpointEligibilityResponse,
)
from bff.transport.optional_diagnostics_responses import OmitNullDiagnosticsBase

DIAGNOSTICS_RESPONSES: list[type[OmitNullDiagnosticsBase]] = [
    BffGameInfoResponse,
    BffTurnInfoResponse,
    StellarCartographyTurnSummaryResponse,
    StoredTurnPerspectivesResponse,
    ViewpointEligibilityResponse,
    ShellBootstrapResponse,
]


@pytest.mark.parametrize("model", DIAGNOSTICS_RESPONSES, ids=lambda model: model.__name__)
def test_diagnostics_response_documents_every_field(model: type[OmitNullDiagnosticsBase]) -> None:
    documented = app.openapi()["components"]["schemas"][model.__name__]
    wire_names = {field.serialization_alias or name for name, field in model.model_fields.items()}
    assert set(documented["properties"]) == wire_names


def test_game_info_documents_latest_turns() -> None:
    schemas = app.openapi()["components"]["schemas"]
    latest_turns = schemas["BffGameInfoResponse"]["properties"]["latest_turns"]
    assert latest_turns["items"]["$ref"].endswith("/PerspectiveLatestTurnResponse")
    assert set(schemas["PerspectiveLatestTurnResponse"]["properties"]) == {"perspective", "turn"}


def test_search_effort_level_documents_the_three_levels() -> None:
    schemas = app.openapi()["components"]["schemas"]
    level = schemas["SearchEffortLevelBody"]["properties"]["searchEffortLevel"]
    assert level["$ref"].endswith("/SearchEffortLevel")
    assert schemas["SearchEffortLevel"]["enum"] == ["fast", "balanced", "thorough"]


def test_null_diagnostics_is_omitted_and_set_diagnostics_is_kept() -> None:
    without = StoredTurnPerspectivesResponse(perspectives=[1])
    assert without.model_dump(mode="json") == {"perspectives": [1]}
    timed = StoredTurnPerspectivesResponse(perspectives=[1], diagnostics={"name": "x"})
    assert timed.model_dump(mode="json") == {"diagnostics": {"name": "x"}, "perspectives": [1]}
