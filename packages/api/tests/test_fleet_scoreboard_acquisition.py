"""Decoding the acquisition a ``scoreboard_delta`` evidence event records."""

from __future__ import annotations

import pytest
from api.analytics.fleet.inferred_acquisition_ingest import (
    BuildPlaceholderAcquisition,
    MalformedScoreboardAcquisitionError,
    StartingInventoryAcquisition,
    scoreboard_acquisition,
)
from api.analytics.fleet.types import FleetEvidenceEvent, FleetShipRecord, FleetShipRecordFields

_SHELL_TURN = 4


def _record_with_payload(payload: dict[str, object], *, turn: int = _SHELL_TURN):
    return FleetShipRecord(
        record_id="record",
        fields=FleetShipRecordFields(),
        events=[
            FleetEvidenceEvent(
                event_id="event",
                kind="scoreboard_delta",
                turn=turn,
                source="scoreboard",
                payload=payload,
            )
        ],
    )


def test_build_delta_decodes_as_a_build_placeholder():
    record = _record_with_payload(
        {"shipClass": "freighter", "warshipDelta": 0, "freighterDelta": 2}
    )

    assert scoreboard_acquisition(record, _SHELL_TURN) == BuildPlaceholderAcquisition(
        ship_class="freighter", segment_scoreboard_turn=None
    )


def test_build_delta_carries_its_segment_scoreboard_turn():
    record = _record_with_payload(
        {
            "shipClass": "warship",
            "warshipDelta": 1,
            "freighterDelta": 0,
            "segmentScoreboardTurn": 3,
        }
    )

    assert scoreboard_acquisition(record, _SHELL_TURN) == BuildPlaceholderAcquisition(
        ship_class="warship", segment_scoreboard_turn=3
    )


def test_starting_inventory_decodes_as_starting_inventory():
    record = _record_with_payload(
        {
            "shipClass": "freighter",
            "warshipDelta": 0,
            "freighterDelta": 0,
            "homeworldStartingInventory": True,
        }
    )

    assert scoreboard_acquisition(record, _SHELL_TURN) == StartingInventoryAcquisition("freighter")


@pytest.mark.parametrize(
    "payload",
    [
        {"shipClass": "warship", "warshipDelta": 0, "freighterDelta": 0},
        {"shipClass": "warship", "warshipDelta": -1, "freighterDelta": 0},
    ],
)
def test_delta_without_a_build_is_no_acquisition(payload):
    assert scoreboard_acquisition(_record_with_payload(payload), _SHELL_TURN) is None


def test_event_on_another_shell_turn_is_no_acquisition():
    record = _record_with_payload(
        {"shipClass": "warship", "warshipDelta": 1, "freighterDelta": 0},
        turn=_SHELL_TURN - 1,
    )

    assert scoreboard_acquisition(record, _SHELL_TURN) is None


@pytest.mark.parametrize(
    "payload",
    [
        {"shipClass": "warship", "warshipDelta": "1", "freighterDelta": 0},
        {"shipClass": "warship", "warshipDelta": True, "freighterDelta": 0},
        {"warshipDelta": 1, "freighterDelta": 0},
        {"shipClass": "starbase", "warshipDelta": 1, "freighterDelta": 0},
        {"shipClass": "warship", "warshipDelta": 1, "segmentScoreboardTurn": "3"},
        {"shipClass": "carrier", "homeworldStartingInventory": True},
    ],
)
def test_malformed_payload_raises(payload):
    with pytest.raises(MalformedScoreboardAcquisitionError):
        scoreboard_acquisition(_record_with_payload(payload), _SHELL_TURN)
