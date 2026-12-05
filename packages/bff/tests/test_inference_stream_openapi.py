"""BFF OpenAPI documents scores and fleet stream event variants and their evidence gaps."""

import json
from pathlib import Path
from typing import get_args

from api.analytics.evidence_gap import EvidenceGapKind
from bff.app import app
from bff.transport.evidence_gaps import EvidenceGapKindWire
from bff.transport.inference_stream_responses import (
    InferenceStreamNoStoredRowEvent,
    InferenceStreamStoredRowEvent,
)

# The frontend Zod parity test reads the same pinned list.
_EVIDENCE_GAP_KINDS_FIXTURE = (
    Path(__file__).resolve().parents[2] / "frontend/src/api/evidenceGapKinds.fixture.json"
)


def _documented(name: str) -> dict:
    return app.openapi()["components"]["schemas"][name]


def _gap_enum(field_schema: dict) -> list[str]:
    for branch in field_schema.get("anyOf", [field_schema]):
        if branch.get("type") == "array":
            return branch["items"]["enum"]
    raise AssertionError(f"no array branch in {field_schema}")


def test_no_stored_row_stream_event_is_documented() -> None:
    schema = InferenceStreamNoStoredRowEvent.model_json_schema()
    assert schema["properties"]["type"]["const"] == "no_stored_row"
    documented = _documented("InferenceStreamNoStoredRowEvent")
    assert documented["properties"]["type"]["const"] == "no_stored_row"


def test_stored_row_stream_event_is_documented_and_not_complete() -> None:
    schema = InferenceStreamStoredRowEvent.model_json_schema()
    assert schema["properties"]["type"]["const"] == "stored_row"
    documented = _documented("InferenceStreamStoredRowEvent")
    assert documented["properties"]["type"]["const"] == "stored_row"
    assert "status" in documented["properties"]
    assert "evidenceGaps" in documented["required"]
    assert "evidenceGeneration" not in documented["properties"]
    assert "evidenceMark" not in documented["properties"]


def test_evidence_gaps_are_documented_on_every_paint_event() -> None:
    kinds = list(get_args(EvidenceGapKindWire))
    for name in (
        "InferenceStreamCompleteEvent",
        "InferenceStreamStoredRowEvent",
        "FleetTableStreamLedgerUpdatedEvent",
        "FleetTableStreamRosterPaintEvent",
    ):
        properties = _documented(name)["properties"]
        assert _gap_enum(properties["evidenceGaps"]) == kinds, name
        assert "evidenceGeneration" not in properties, name
        assert "evidenceMark" not in properties, name
    assert "replacesTurnLoad" in _documented("FleetTableStreamLedgerUpdatedEvent")["required"]


def test_evidence_gap_kinds_match_core_and_the_pinned_frontend_list() -> None:
    core = [kind.value for kind in EvidenceGapKind]
    assert list(get_args(EvidenceGapKindWire)) == core
    assert json.loads(_EVIDENCE_GAP_KINDS_FIXTURE.read_text()) == core
