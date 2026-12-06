"""Fleet ledger evidence gaps, and ensure-final derived from them."""

from __future__ import annotations

from itertools import product

import pytest
from api.analytics.evidence_gap import EvidenceGapKind
from api.analytics.fleet.constants import FLEET_MATERIALIZATION_VERSION
from api.analytics.fleet.evidence import fleet_ledger_evidence_gaps, fleet_ledger_is_ensure_final
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetEvidenceMark,
    FleetMaterializationProvenance,
    PersistedFleetLedger,
)

BEHIND = EvidenceGapKind.FLEET_HISTORY_BEHIND_MARK
THIS_TURN = EvidenceGapKind.THIS_TURN_SCOREBOARD
PRIOR = EvidenceGapKind.PRIOR_FLEET_INCOMPLETE

MARK_GENERATION = 5
APPLIES_FROM_TURN = 40

# Turn and mark for each position of a ledger's turn relative to ``appliesFromTurn``.
_POSITIONS = {
    "before": (APPLIES_FROM_TURN - 1, FleetEvidenceMark(MARK_GENERATION, APPLIES_FROM_TURN)),
    "at": (APPLIES_FROM_TURN, FleetEvidenceMark(MARK_GENERATION, APPLIES_FROM_TURN)),
    "after": (APPLIES_FROM_TURN + 1, FleetEvidenceMark(MARK_GENERATION, APPLIES_FROM_TURN)),
    "unset": (APPLIES_FROM_TURN, FleetEvidenceMark(MARK_GENERATION, None)),
}

# The ensure-final predicate the gaps replace, frozen as the rows it held true for:
# (eliminated, turn evidence at N, prior ledger at N-1, current version,
# generation equals the mark, turn position).
_PREVIOUS_ENSURE_FINAL_ROWS = frozenset(
    {
        (False, True, True, True, False, "before"),
        (False, True, True, True, True, "before"),
        (False, True, True, True, True, "at"),
        (False, True, True, True, True, "after"),
        (False, True, True, True, True, "unset"),
        (True, False, False, True, False, "before"),
        (True, False, False, True, True, "before"),
        (True, False, False, True, True, "at"),
        (True, False, False, True, True, "after"),
        (True, False, False, True, True, "unset"),
        (True, False, True, True, False, "before"),
        (True, False, True, True, True, "before"),
        (True, False, True, True, True, "at"),
        (True, False, True, True, True, "after"),
        (True, False, True, True, True, "unset"),
        (True, True, False, True, False, "before"),
        (True, True, False, True, True, "before"),
        (True, True, False, True, True, "at"),
        (True, True, False, True, True, "after"),
        (True, True, False, True, True, "unset"),
        (True, True, True, True, False, "before"),
        (True, True, True, True, True, "before"),
        (True, True, True, True, True, "at"),
        (True, True, True, True, True, "after"),
        (True, True, True, True, True, "unset"),
    }
)


def _ledger(
    *,
    eliminated: bool = False,
    turn_evidence: bool = True,
    prior_ledger: bool = True,
    version: int = FLEET_MATERIALIZATION_VERSION,
    generation: int = MARK_GENERATION,
) -> PersistedFleetLedger:
    return PersistedFleetLedger(
        ledger=FleetAcquisitionLedger(player_id=1),
        provenance=FleetMaterializationProvenance(
            turn_evidence_at_n=turn_evidence,
            prior_ledger_at_n_minus_1=prior_ledger,
            eliminated_at_turn=eliminated,
        ),
        materialization_version=version,
        evidence_generation=generation,
    )


def test_ensure_final_matches_the_previous_predicate_on_every_row():
    """Parity: ensure-final as "current version and no gaps" keeps the old truth table."""
    for (
        eliminated,
        turn_evidence,
        prior_ledger,
        is_current_version,
        is_mark_generation,
        position,
    ) in product(
        (False, True), (False, True), (False, True), (False, True), (False, True), _POSITIONS
    ):
        turn_number, mark = _POSITIONS[position]
        persisted = _ledger(
            eliminated=eliminated,
            turn_evidence=turn_evidence,
            prior_ledger=prior_ledger,
            version=FLEET_MATERIALIZATION_VERSION if is_current_version else 0,
            generation=MARK_GENERATION if is_mark_generation else MARK_GENERATION - 1,
        )
        row = (
            eliminated,
            turn_evidence,
            prior_ledger,
            is_current_version,
            is_mark_generation,
            position,
        )
        assert fleet_ledger_is_ensure_final(persisted, turn_number=turn_number, mark=mark) is (
            row in _PREVIOUS_ENSURE_FINAL_ROWS
        ), row


@pytest.mark.parametrize(
    ("turn_evidence", "prior_ledger", "expected"),
    [
        (True, True, frozenset()),
        (False, True, frozenset({THIS_TURN})),
        (True, False, frozenset({PRIOR})),
        (False, False, frozenset({THIS_TURN, PRIOR})),
    ],
)
def test_each_open_provenance_flag_is_its_own_gap(turn_evidence, prior_ledger, expected):
    turn_number, mark = _POSITIONS["after"]
    persisted = _ledger(turn_evidence=turn_evidence, prior_ledger=prior_ledger)

    assert fleet_ledger_evidence_gaps(persisted, turn_number=turn_number, mark=mark) == expected


@pytest.mark.parametrize(
    ("position", "generation", "expected"),
    [
        ("before", MARK_GENERATION - 1, frozenset()),
        ("at", MARK_GENERATION - 1, frozenset({BEHIND})),
        ("after", MARK_GENERATION - 1, frozenset({BEHIND})),
        ("unset", MARK_GENERATION - 1, frozenset({BEHIND})),
        ("after", MARK_GENERATION, frozenset()),
    ],
)
def test_a_final_ledger_off_the_mark_is_behind_it(position, generation, expected):
    turn_number, mark = _POSITIONS[position]
    persisted = _ledger(generation=generation)

    assert fleet_ledger_evidence_gaps(persisted, turn_number=turn_number, mark=mark) == expected


@pytest.mark.parametrize(
    ("generation", "expected"),
    [(MARK_GENERATION, frozenset()), (MARK_GENERATION - 1, frozenset({BEHIND}))],
)
def test_an_eliminated_ledger_has_only_the_mark_gap(generation, expected):
    """Eliminated ledgers claim neither flag, so only the mark check applies."""
    turn_number, mark = _POSITIONS["after"]
    persisted = _ledger(
        eliminated=True, turn_evidence=False, prior_ledger=False, generation=generation
    )

    assert fleet_ledger_evidence_gaps(persisted, turn_number=turn_number, mark=mark) == expected


def test_an_approximate_ledger_names_its_scoreboard_not_the_placeholder_generation():
    """The open turn's merge keeps a placeholder generation until its scoreboard is stored."""
    turn_number, mark = _POSITIONS["after"]
    approximate = _ledger(turn_evidence=False, generation=0)

    assert fleet_ledger_evidence_gaps(approximate, turn_number=turn_number, mark=mark) == {
        THIS_TURN
    }


def test_a_stale_materialization_version_is_not_ensure_final_and_has_no_gap():
    turn_number, mark = _POSITIONS["after"]
    stale = _ledger(version=0)

    assert fleet_ledger_evidence_gaps(stale, turn_number=turn_number, mark=mark) == frozenset()
    assert fleet_ledger_is_ensure_final(stale, turn_number=turn_number, mark=mark) is False
