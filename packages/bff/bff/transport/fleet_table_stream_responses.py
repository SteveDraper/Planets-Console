"""BFF OpenAPI models for fleet table NDJSON stream events."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from bff.transport.evidence_gaps import EvidenceGapKindWire


class FleetTableStreamLedgerUpdatedEvent(BaseModel):
    type: Literal["ledger_updated"]
    playerId: int | None = None
    ledger: dict[str, Any]
    replacesTurnLoad: bool = Field(
        description=(
            "True when this is the host turn's own saved ledger, which replaces the "
            "turn-load rows; false for an earlier-turn leg of the walk."
        ),
    )
    evidenceGaps: list[EvidenceGapKindWire] | None = Field(
        default=None,
        description=(
            "Evidence the saved ledger lacks. Present exactly when replacesTurnLoad is "
            "true; an empty list means the evidence is complete."
        ),
    )


class FleetTableStreamRosterPaintEvent(BaseModel):
    type: Literal["roster_paint"]
    playerId: int | None = None
    paint: Literal["sightings", "ledger"]
    ledger: dict[str, Any]
    evidenceGaps: list[EvidenceGapKindWire] | None = Field(
        default=None,
        description=(
            "Evidence the stored ledger lacks. Present exactly when paint is "
            '"ledger"; absent on "sightings", where nothing is stored.'
        ),
    )


class FleetTableStreamWorkAcceptedEvent(BaseModel):
    type: Literal["work_accepted"]
    playerId: int | None = None


class FleetTableStreamLedgerWriteEvent(BaseModel):
    type: Literal["ledger_write"]
    playerId: int | None = None
    writing: bool


class FleetTableStreamRecordRefinedEvent(BaseModel):
    type: Literal["record_refined"]
    playerId: int | None = None
    record: dict[str, Any]


class FleetTableStreamProvenanceEvent(BaseModel):
    type: Literal["provenance"]
    playerId: int | None = None
    turnEvidenceAtN: bool
    priorLedgerAtNMinus1: bool
    isFinal: bool


class FleetTableStreamCompleteEvent(BaseModel):
    type: Literal["complete"]
    playerId: int | None = None
    isFinal: bool
    summary: str


class FleetTableStreamErrorEvent(BaseModel):
    type: Literal["error"]
    playerId: int | None = None
    detail: str


__all__ = [
    "FleetTableStreamCompleteEvent",
    "FleetTableStreamErrorEvent",
    "FleetTableStreamLedgerUpdatedEvent",
    "FleetTableStreamLedgerWriteEvent",
    "FleetTableStreamProvenanceEvent",
    "FleetTableStreamRecordRefinedEvent",
    "FleetTableStreamRosterPaintEvent",
    "FleetTableStreamWorkAcceptedEvent",
]
