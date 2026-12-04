"""BFF response models for game and turn payloads."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import fields
from typing import Any, Literal, get_type_hints

from api.models.game import GameInfo, TurnInfo
from api.transport.game_info_update import RefreshGameInfoParams
from api.transport.load_all_turns import LoadAllProgressUpdate as CoreLoadAllProgressUpdate
from api.transport.load_all_turns import LoadAllTurnsResponse as CoreLoadAllTurnsResponse
from api.transport.load_all_turns import (
    LoadAllTurnsStatusResponse as CoreLoadAllTurnsStatusResponse,
)
from pydantic import BaseModel, ConfigDict, Field, create_model, model_serializer
from pydantic.fields import FieldInfo


class OmitNullDiagnosticsBase(BaseModel):
    """Optional BFF request diagnostics; omitted from JSON when null."""

    diagnostics: dict[str, Any] | None = Field(
        default=None,
        description="Request timing tree; present when includeDiagnostics=true.",
    )

    @model_serializer(mode="wrap")
    def _omit_diagnostics_when_none(self, handler: Callable[[BaseModel], Any]) -> Any:
        data = handler(self)
        if isinstance(data, dict) and data.get("diagnostics") is None:
            out = dict(data)
            out.pop("diagnostics", None)
            return out
        return data


def bff_dataclass_response_with_diagnostics(
    pydantic_model_name: str,
    dataclass_type: type,
    **extra_fields: tuple[Any, FieldInfo],
) -> type[BaseModel]:
    """Pydantic model mirroring ``dataclass_type`` with optional BFF ``diagnostics`` (OpenAPI).

    ``extra_fields`` adds BFF fields after the mirrored ones, as ``(annotation, Field(...))``.
    """
    hints = get_type_hints(dataclass_type, include_extras=True)
    field_defs: dict = {f.name: (hints[f.name], Field()) for f in fields(dataclass_type)}

    return create_model(
        pydantic_model_name,
        __base__=OmitNullDiagnosticsBase,
        __config__=ConfigDict(),
        __module__=__name__,
        **field_defs,
        **extra_fields,
    )


def bff_pydantic_mirror(
    pydantic_model_name: str,
    source_model: type[BaseModel],
) -> type[BaseModel]:
    """Pydantic model mirroring ``source_model`` field-for-field (OpenAPI components)."""
    field_defs = {
        name: (field_info.annotation, field_info)
        for name, field_info in source_model.model_fields.items()
    }
    return create_model(
        pydantic_model_name,
        __config__=ConfigDict(),
        __module__=__name__,
        **field_defs,
    )


class PerspectiveLatestTurnResponse(BaseModel):
    """The latest turn one perspective of a game can load."""

    perspective: int = Field(description="Perspective slot; 0 is the spectator.")
    turn: int


BffGameInfoResponse = bff_dataclass_response_with_diagnostics(
    "BffGameInfoResponse",
    GameInfo,
    latest_turns=(
        list[PerspectiveLatestTurnResponse],
        Field(
            description=(
                "Latest loadable turn of the spectator and of every player slot, in slot "
                "order. During an accelerated start a player's latest turn is its own turn, "
                "ahead of game.turn."
            )
        ),
    ),
)
BffTurnInfoResponse = bff_dataclass_response_with_diagnostics("BffTurnInfoResponse", TurnInfo)

LoadAllTurnsRequest = bff_pydantic_mirror("LoadAllTurnsRequest", RefreshGameInfoParams)

LoadAllTurnsStatusResponse = bff_pydantic_mirror(
    "LoadAllTurnsStatusResponse",
    CoreLoadAllTurnsStatusResponse,
)

LoadAllProgressUpdate = bff_pydantic_mirror(
    "LoadAllProgressUpdate",
    CoreLoadAllProgressUpdate,
)

LoadAllTurnsResponse = bff_pydantic_mirror(
    "LoadAllTurnsResponse",
    CoreLoadAllTurnsResponse,
)


class LoadAllStreamProgressEvent(LoadAllProgressUpdate):
    """One NDJSON line while bulk-loading turns (``type: progress``)."""

    type: Literal["progress"]


class LoadAllStreamCompleteEvent(BaseModel):
    """Final NDJSON line after bulk load (``type: complete``)."""

    type: Literal["complete"]
    result: LoadAllTurnsResponse


class LoadAllStreamErrorEvent(BaseModel):
    """NDJSON line when bulk load fails (``type: error``)."""

    type: Literal["error"]
    detail: str
    http_error: int = Field(
        description="HTTP status that would apply for an equivalent non-stream failure."
    )


class StoredTurnPerspectivesResponse(OmitNullDiagnosticsBase):
    """1-based perspective slots that already have turn data in storage."""

    perspectives: list[int] = Field(default_factory=list)


class ViewpointEligibilityResponse(OmitNullDiagnosticsBase):
    """Allowed **perspective** slots for the given **login identity** (ADR 0019)."""

    perspectives: list[int] = Field(
        description="Allowed perspective slots; includes spectator 0 when that slot is eligible.",
    )


class StellarCartographyTurnSummaryResponse(OmitNullDiagnosticsBase):
    """Lightweight turn facts for Stellar Cartography sidebar state."""

    ionStormCount: int
    nuIonStorms: bool


__all__ = [
    "BffGameInfoResponse",
    "BffTurnInfoResponse",
    "LoadAllProgressUpdate",
    "LoadAllStreamCompleteEvent",
    "LoadAllStreamErrorEvent",
    "LoadAllStreamProgressEvent",
    "LoadAllTurnsRequest",
    "LoadAllTurnsResponse",
    "LoadAllTurnsStatusResponse",
    "OmitNullDiagnosticsBase",
    "PerspectiveLatestTurnResponse",
    "StoredTurnPerspectivesResponse",
    "StellarCartographyTurnSummaryResponse",
    "ViewpointEligibilityResponse",
]
