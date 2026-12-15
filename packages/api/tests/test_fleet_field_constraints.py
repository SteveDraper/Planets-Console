"""Tests for fleet builtTurn constraint helpers."""

from __future__ import annotations

import pytest
from api.analytics.fleet.field_constraints import built_turn_constraint, built_turn_upper_bound
from api.analytics.fleet.types import (
    FleetFieldConstraint,
    FleetFieldKnown,
    FleetFieldOptions,
    FleetFieldUnknown,
    FleetShipRecord,
    FleetShipRecordFields,
)
from api.concepts.accelerated_scoreboard import AppearanceTurns


def _record_built(built_turn: FleetFieldConstraint) -> FleetShipRecord:
    return FleetShipRecord(
        record_id="row",
        fields=FleetShipRecordFields(built_turn=built_turn),
    )


@pytest.mark.parametrize(
    ("built_turn", "expected"),
    [
        (FleetFieldKnown(3), 3),
        (FleetFieldOptions(values=(2, 3, 4)), 4),
        (FleetFieldOptions(values=(4, 2)), 4),
        (FleetFieldUnknown(), None),
    ],
)
def test_built_turn_upper_bound(built_turn: FleetFieldConstraint, expected: int | None) -> None:
    assert built_turn_upper_bound(_record_built(built_turn)) == expected


def test_single_turn_appearance_is_a_known_built_turn() -> None:
    assert built_turn_constraint(AppearanceTurns.single(3)) == FleetFieldKnown(3)


def test_multi_turn_appearance_lists_every_turn_as_options() -> None:
    assert built_turn_constraint(AppearanceTurns(first=2, last=4)) == FleetFieldOptions(
        values=(2, 3, 4)
    )
