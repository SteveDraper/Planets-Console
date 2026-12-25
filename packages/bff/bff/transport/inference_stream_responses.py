"""BFF OpenAPI models for scores inference NDJSON stream events."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from bff.transport.evidence_gaps import EvidenceGapKindWire


class InferenceStreamSolutionEvent(BaseModel):
    type: Literal["solution"]
    solutions: list[dict[str, Any]]
    segmentId: str | None = None
    scoreboardDeltaSource: str | None = None
    fleetTorpInputStatus: str | None = None


class InferenceStreamProgressEvent(BaseModel):
    type: Literal["progress"]
    policyStepId: str | None = None
    comboCount: int | None = None
    heldCount: int | None = None
    solverStatus: str | None = None
    elapsedSeconds: float | None = None


class InferenceStreamCompleteEvent(BaseModel):
    type: Literal["complete"]
    status: str
    displayStatus: Literal[
        "success",
        "pending",
        "paused",
        "failure",
        "stopped",
        "skipped",
        "moderate_residual",
        "mine_score_residual",
        "uncharacterized_roster",
    ]
    summary: str
    solutionCount: int
    isComplete: bool = True
    solutions: list[dict[str, Any]] | None = None
    placeholders: list[dict[str, Any]] | None = None
    leftover: dict[str, Any] | None = None
    latticeSignatures: list[dict[str, Any]] | None = None
    departureReceivers: list[dict[str, Any]] | None = None
    donorLedgers: list[dict[str, Any]] | None = None
    unexplainedMilitaryDelta2x: int | None = None
    diagnostics: dict[str, Any] | None = None
    fleetTorpInputStatus: str | None = None
    fleetTorpOverlayBeliefSetTorpIds: list[int] | None = None
    evidenceGaps: list[EvidenceGapKindWire] | None = Field(
        default=None,
        description=(
            "Evidence the stored scoreboard row lacks. Present exactly when a row is "
            "stored for this player and turn; an empty list means the evidence is complete."
        ),
    )


class InferenceStreamWorkAcceptedEvent(BaseModel):
    type: Literal["work_accepted"]
    playerId: int | None = None


class InferenceStreamNoStoredRowEvent(BaseModel):
    type: Literal["no_stored_row"]
    playerId: int | None = None


class InferenceStreamStoredRowEvent(InferenceStreamCompleteEvent):
    """Non-terminal paint of a stored scoreboard row before accept."""

    type: Literal["stored_row"] = "stored_row"
    playerId: int | None = None
    evidenceGaps: list[EvidenceGapKindWire] = Field(
        description="Evidence the stored row lacks; an empty list means the evidence is complete.",
    )


class InferenceStreamErrorEvent(BaseModel):
    type: Literal["error"]
    detail: str


__all__ = [
    "InferenceStreamCompleteEvent",
    "InferenceStreamErrorEvent",
    "InferenceStreamNoStoredRowEvent",
    "InferenceStreamProgressEvent",
    "InferenceStreamSolutionEvent",
    "InferenceStreamStoredRowEvent",
    "InferenceStreamWorkAcceptedEvent",
]
