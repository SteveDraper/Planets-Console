"""Evidence gap kinds on stream events and on the fleet result wire."""

from __future__ import annotations

import pytest
from api.analytics.evidence_gap import EvidenceGapKind
from api.analytics.fleet.serialization import (
    persisted_fleet_ledger_to_json,
    persisted_ledger_paint_from_result_wire,
    persisted_ledger_paint_to_result_wire,
)
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetMaterializationProvenance,
    PersistedFleetLedger,
    PersistedLedgerPaint,
)
from api.exceptions import ValidationError
from api.serialization.evidence_gaps import evidence_gaps_from_wire, evidence_gaps_to_wire


def _stored() -> PersistedFleetLedger:
    return PersistedFleetLedger(
        ledger=FleetAcquisitionLedger(player_id=3),
        provenance=FleetMaterializationProvenance(turn_evidence_at_n=True),
        materialization_version=1,
        evidence_generation=2,
    )


def test_gaps_go_on_the_wire_in_declaration_order() -> None:
    gaps = frozenset(
        {EvidenceGapKind.PRIOR_FLEET_INCOMPLETE, EvidenceGapKind.FLEET_HISTORY_BEHIND_MARK}
    )
    wire = evidence_gaps_to_wire(gaps)
    assert wire == ["fleet_history_behind_mark", "prior_fleet_incomplete"]
    assert evidence_gaps_from_wire(wire) == gaps
    assert evidence_gaps_to_wire(frozenset()) == []


@pytest.mark.parametrize("raw", [None, "prior_fleet_incomplete", [1], ["not_a_gap"]])
def test_malformed_gaps_are_invalid(raw: object) -> None:
    with pytest.raises(ValidationError):
        evidence_gaps_from_wire(raw)


def test_persisted_ledger_paint_round_trips_through_the_result_wire() -> None:
    paint = PersistedLedgerPaint(
        stored=_stored(),
        evidence_gaps=frozenset({EvidenceGapKind.PRIOR_FLEET_INCOMPLETE}),
    )
    wire = persisted_ledger_paint_to_result_wire(paint)
    assert wire["persistedLedgerEvidenceGaps"] == ["prior_fleet_incomplete"]
    assert persisted_ledger_paint_from_result_wire({"other": 1, **wire}) == paint


@pytest.mark.parametrize("result_wire", [None, {}, {"persistedLedgerWire": None}])
def test_a_result_wire_without_a_ledger_has_no_paint(result_wire: object) -> None:
    assert persisted_ledger_paint_from_result_wire(result_wire) is None


def test_a_result_wire_ledger_without_its_gaps_is_invalid() -> None:
    with pytest.raises(ValidationError):
        persisted_ledger_paint_from_result_wire(
            {"persistedLedgerWire": persisted_fleet_ledger_to_json(_stored())}
        )
