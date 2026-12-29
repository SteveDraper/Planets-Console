"""MCP shell tools that read a per-game setting: the Core value, no write and no work."""

from __future__ import annotations

import json
from dataclasses import dataclass
from unittest.mock import MagicMock, patch

import pytest
from api.compute.orchestrator_submission import OrchestratorSubmissionMixin
from api.errors import NotFoundError
from api.models.enums import GameStatus
from api.serialization.per_game_settings import (
    BACKFILL_EARLIER_TURNS,
    SEARCH_EFFORT_LEVEL,
    PerGameSetting,
)
from api.services.game_service import GameService
from api.services.turn_load_service import TurnLoadService
from api.services.viewpoint_eligibility import ViewpointEligibilityService
from api.storage.memory_asset import MemoryAssetBackend
from api_test_support.game_info_test_helpers import load_game_info_sample_json
from mcp import Client
from mcp_adapter.server import (
    GET_BACKFILL_EARLIER_TURNS_TOOL,
    GET_GAME_INFO_TOOL,
    GET_SEARCH_EFFORT_LEVEL_TOOL,
)

from tests.mcp_test_support import build_test_mcp, call_tool, resolve_as, run_coro

_GAME_ID = 628580


@dataclass(frozen=True)
class SettingTool:
    """One read tool, its setting, and the JSON values it returns."""

    name: str
    setting: PerGameSetting
    default: bool | str
    chosen: bool | str
    starts_nothing: str


_SETTING_TOOLS = [
    SettingTool(
        name=GET_BACKFILL_EARLIER_TURNS_TOOL,
        setting=BACKFILL_EARLIER_TURNS,
        default=False,
        chosen=True,
        starts_nothing="does not start a walk",
    ),
    SettingTool(
        name=GET_SEARCH_EFFORT_LEVEL_TOOL,
        setting=SEARCH_EFFORT_LEVEL,
        default="balanced",
        chosen="thorough",
        starts_nothing="does not start a search",
    ),
]

pytestmark = pytest.mark.parametrize("tool", _SETTING_TOOLS, ids=lambda tool: tool.name)


@pytest.fixture
def storage() -> MemoryAssetBackend:
    """Storage that holds one running game and no setting record."""
    payload = load_game_info_sample_json()
    payload["game"]["status"] = GameStatus.RUNNING.value
    backend = MemoryAssetBackend(initial={})
    backend.put(f"games/{_GAME_ID}/info", payload)
    return backend


def test_tool_reads_the_stored_value_and_submits_nothing(storage, monkeypatch, tool: SettingTool):
    tool.setting.write(storage, _GAME_ID, tool.chosen)
    turns = MagicMock(spec=TurnLoadService)
    mcp = build_test_mcp(
        game_service=GameService(storage),
        turn_load_service=turns,
        resolve_login=resolve_as("not-a-player"),
    )
    submitted: list = []

    def submit(self, request):
        submitted.append(request)

    monkeypatch.setattr(OrchestratorSubmissionMixin, "submit", submit)
    with patch.object(ViewpointEligibilityService, "eligible_perspectives") as eligibility:
        result = call_tool(mcp, tool.name, {"game_id": _GAME_ID})

    assert result.is_error is False
    assert result.structured_content == {tool.setting.field: tool.chosen}
    eligibility.assert_not_called()
    assert turns.mock_calls == []
    assert submitted == []

    info = call_tool(mcp, GET_GAME_INFO_TOOL, {"game_id": _GAME_ID})
    assert info.is_error is False
    assert tool.setting.field not in json.dumps(info.structured_content)


def test_tool_reads_the_default_when_the_setting_record_is_absent(storage, tool: SettingTool):
    mcp = build_test_mcp(game_service=GameService(storage))

    result = call_tool(mcp, tool.name, {"game_id": _GAME_ID})

    assert result.is_error is False
    assert result.structured_content == {tool.setting.field: tool.default}
    with pytest.raises(NotFoundError):
        storage.get(tool.setting.store_key(_GAME_ID))


def test_missing_game_fails_like_get_game_info(storage, tool: SettingTool):
    mcp = build_test_mcp(game_service=GameService(storage))
    missing = {"game_id": 999999}

    info = call_tool(mcp, GET_GAME_INFO_TOOL, missing)
    setting = call_tool(mcp, tool.name, missing)

    assert info.is_error is True
    assert setting.is_error is True
    info_detail = info.content[0].text.split(": ", 1)[1]
    setting_detail = setting.content[0].text.split(": ", 1)[1]
    assert setting_detail == info_detail
    assert "games/999999/info" in setting_detail


def test_the_read_is_the_only_tool_for_the_setting(tool: SettingTool):
    mcp = build_test_mcp()

    async def body():
        async with Client(mcp) as client:
            return (await client.list_tools()).tools

    listed = run_coro(body())
    setting_name = tool.name.removeprefix("get_")
    [read_tool] = [listed_tool for listed_tool in listed if setting_name in listed_tool.name]
    assert read_tool.name == tool.name
    description = " ".join(read_tool.description.casefold().split())
    assert "does not change the setting" in description
    assert tool.starts_nothing in description
