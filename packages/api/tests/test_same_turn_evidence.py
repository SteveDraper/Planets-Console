"""Which differences between two saved scores rows count as new evidence for later turns."""

from __future__ import annotations

from dataclasses import dataclass, fields, replace

import pytest
from api.analytics.military_score_inference.host_turn_targets import HostTurnFunctionalTarget
from api.analytics.military_score_inference.search_effort import RowSearchEffort
from api.analytics.military_score_inference.solver import (
    STATUS_EXACT,
    STATUS_MODERATE_RESIDUAL,
    STATUS_TIME_LIMITED,
)
from api.models.search_effort_level import SearchEffortLevel
from api.serialization.inference_row_persistence import (
    INFERENCE_ROW_PERSISTENCE_VERSION,
    PersistedInferenceRow,
    is_same_turn_evidence,
    persisted_inference_row_from_json,
    persisted_inference_row_to_json,
    upgrade_persisted_inference_row,
)

_TARGET = HostTurnFunctionalTarget(
    host_turn=2,
    status=STATUS_EXACT,
    solution_count=0,
    military_delta_2x=0,
    warship_delta=0,
    freighter_delta=0,
    solutions=[],
)

ROW = PersistedInferenceRow(
    status=STATUS_EXACT,
    summary="Best: one freighter",
    solution_count=1,
    is_complete=True,
    solutions=[{"objectiveValue": -10, "actions": [], "shipBuilds": []}],
    host_turn_targets=[_TARGET],
    fleet_torp_input_status="applied",
    tier_emissions=[{"policyStepId": "early", "timeLimited": True}],
    placeholders=[],
    evidence_generation=1,
    persistence_version=INFERENCE_ROW_PERSISTENCE_VERSION,
    search_effort=RowSearchEffort(SearchEffortLevel.BALANCED, is_cut_off=True),
)

BOOKKEEPING_CHANGES: dict[str, object] = {
    "summary": "Best: one freighter; 3 alternatives",
    "tier_emissions": [{"policyStepId": "early", "timeLimited": False}],
    "persistence_version": INFERENCE_ROW_PERSISTENCE_VERSION - 1,
    "evidence_generation": 2,
    "search_effort": RowSearchEffort(SearchEffortLevel.THOROUGH, is_cut_off=False),
}

EVIDENCE_CHANGES: dict[str, object] = {
    "status": STATUS_TIME_LIMITED,
    "solution_count": 2,
    "is_complete": False,
    "solutions": [{"objectiveValue": -9, "actions": [], "shipBuilds": []}],
    "host_turn_targets": [replace(_TARGET, status=STATUS_MODERATE_RESIDUAL)],
    "fleet_torp_input_status": "unavailable",
    "placeholders": [{"shipClass": "warship"}],
    "unexplained_military_delta_2x": 40,
    "leftover": {"kind": "point", "unexplainedMilitaryDelta2x": 40},
    "lattice_signatures": [{"warships": 1}],
    "departure_pins": [
        {
            "kind": "exact_set",
            "shipClass": "freighter",
            "records": [{"recordId": "ship-9", "disposition": "lost"}],
        }
    ],
    "departure_receivers": [],
    "donor_ledgers": [],
}


def _read(payload: dict) -> PersistedInferenceRow:
    """The row as a storage read gives it."""
    row, _ = upgrade_persisted_inference_row(persisted_inference_row_from_json(payload))
    return row


def test_a_row_is_the_same_evidence_as_itself_read_back_from_storage() -> None:
    assert is_same_turn_evidence(_read(persisted_inference_row_to_json(ROW)), ROW)


@pytest.mark.parametrize("field_name", BOOKKEEPING_CHANGES)
def test_a_changed_bookkeeping_field_is_the_same_evidence(field_name) -> None:
    new = replace(ROW, **{field_name: BOOKKEEPING_CHANGES[field_name]})

    assert new != ROW
    assert is_same_turn_evidence(ROW, new)


@pytest.mark.parametrize("field_name", EVIDENCE_CHANGES)
def test_a_changed_evidence_field_is_new_evidence(field_name) -> None:
    new = replace(ROW, **{field_name: EVIDENCE_CHANGES[field_name]})

    assert not is_same_turn_evidence(ROW, new)
    assert not is_same_turn_evidence(new, ROW)


def test_every_saved_field_is_covered_here() -> None:
    saved = {field.name for field in fields(PersistedInferenceRow)} - {"diagnostics"}

    assert saved == BOOKKEEPING_CHANGES.keys() | EVIDENCE_CHANGES.keys()


def test_a_field_nobody_listed_is_evidence() -> None:
    @dataclass
    class RowWithNewField(PersistedInferenceRow):
        new_finding: str | None = None

    row_fields = {field.name: getattr(ROW, field.name) for field in fields(ROW)}

    assert not is_same_turn_evidence(
        RowWithNewField(**row_fields),
        RowWithNewField(**row_fields, new_finding="a cloaked freighter"),
    )


@pytest.mark.parametrize(
    ("new_solutions", "is_same"),
    [(ROW.solutions, True), (EVIDENCE_CHANGES["solutions"], False)],
    ids=["same-answer", "new-answer"],
)
def test_a_row_saved_before_search_effort_compares_by_its_answer(new_solutions, is_same) -> None:
    old = persisted_inference_row_to_json(ROW)
    del old["searchEffort"]
    del old["evidenceGeneration"]
    old["persistence_version"] = 2

    assert is_same_turn_evidence(_read(old), replace(ROW, solutions=new_solutions)) is is_same
