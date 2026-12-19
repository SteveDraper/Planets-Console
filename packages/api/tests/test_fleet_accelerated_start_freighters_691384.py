"""Game 691384's Evil Empire freighters keep their identities on turn 12.

Entering turn 12 the Evil Empire (player 8) holds five freighter rows: its starting
freighter, ship 8, the accelerated window's and the reported host turn's freighter
placeholders, and the turn 5 and turn 10 builds. On turn 12 ship 8 is owned by
player 3, and the perspective sees Evil Empire freighters 30, 44 and 80.
"""

from __future__ import annotations

import uuid

from api.analytics.fleet.observation_ingest import apply_id_bounds_then_observations
from api.analytics.fleet.scoreboard_counts import accelerated_start_ship_id_bound
from api.analytics.fleet.turn_context import FleetTurnContext
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetBuildOptionSet,
    FleetEvidenceEvent,
    FleetFieldBounded,
    FleetFieldKnown,
    FleetLastSeen,
    FleetRetiredTraded,
    FleetShipRecord,
    FleetShipRecordFields,
)
from api.analytics.military_score_inference.ship_build_combos import (
    GENERIC_FREIGHTER_COMBO_ID,
    GENERIC_ZERO_MILITARY_SCORE_LABEL,
)
from api.concepts.accelerated_scoreboard import HOMEBASE_STARTING_FREIGHTER_HULL_ID
from api.concepts.hulls import GENERIC_FREIGHTER_SENTINEL_HULL_ID

from tests import scoreboard_691384_fixtures as game_691384
from tests.fleet_fixtures import unobserved_placeholder

PLAYER_ID = game_691384.FREIGHTER_HANDOVER_PLAYER_ID
STARTING_FREIGHTER_SHIP_ID = 8
# The id bounds the turn 5 and turn 10 scoreboards gave their freighter builds.
TURN_5_FREIGHTER_ID_BOUND = 46
TURN_10_FREIGHTER_ID_BOUND = 88
SIGHTED_FREIGHTER_IDS = (30, 44, 80)
PLACEHOLDER_RECORD_IDS = ("accelerated-window", "reported-host-turn", "turn-5", "turn-10")


def _starting_freighter() -> FleetShipRecord:
    """Ship 8, matched to the homeworld's starting freighter on turn 11."""
    return FleetShipRecord(
        record_id="starting-freighter",
        fields=FleetShipRecordFields(
            ship_id=FleetFieldKnown(STARTING_FREIGHTER_SHIP_ID),
            hull=FleetFieldKnown(HOMEBASE_STARTING_FREIGHTER_HULL_ID),
            built_turn=FleetFieldKnown(1),
        ),
        build_option_sets=[FleetBuildOptionSet(hull_id=HOMEBASE_STARTING_FREIGHTER_HULL_ID)],
        last_seen=FleetLastSeen(turn=game_691384.FREIGHTER_HANDOVER_TURN - 1, x=2182, y=2339),
        events=[
            FleetEvidenceEvent(
                event_id=str(uuid.uuid4()),
                kind="scoreboard_delta",
                turn=game_691384.PRIOR_TURN,
                source="scoreboard",
                payload={
                    "shipClass": "freighter",
                    "warshipDelta": 0,
                    "freighterDelta": 0,
                    "homeworldStartingInventory": True,
                },
            )
        ],
    )


def _freighter_placeholder(
    record_id: str,
    *,
    scoreboard_turn: int,
    built_turn: int,
    max_ship_id: int,
) -> FleetShipRecord:
    """An unsighted freighter build whose inference solved to the generic freighter."""
    record = unobserved_placeholder(record_id, "freighter", built_scoreboard_turn=scoreboard_turn)
    record.fields = FleetShipRecordFields(
        ship_id=FleetFieldBounded(operator="lte", value=max_ship_id),
        built_turn=FleetFieldKnown(built_turn),
    )
    record.build_option_sets = [
        FleetBuildOptionSet(
            combo_id=GENERIC_FREIGHTER_COMBO_ID,
            label=GENERIC_ZERO_MILITARY_SCORE_LABEL,
            hull_id=GENERIC_FREIGHTER_SENTINEL_HULL_ID,
            beam_count=0,
            launcher_count=0,
        )
    ]
    return record


def _ledger_entering_turn_12() -> FleetAcquisitionLedger:
    accelerated_bound = accelerated_start_ship_id_bound(
        game_691384.raw_turn_691384(game_691384.PRIOR_TURN)
    )
    assert accelerated_bound is not None
    window_scoreboard_turn = game_691384.PRIOR_TURN - 1
    return FleetAcquisitionLedger(
        player_id=PLAYER_ID,
        records=[
            _starting_freighter(),
            _freighter_placeholder(
                "accelerated-window",
                scoreboard_turn=window_scoreboard_turn,
                built_turn=window_scoreboard_turn,
                max_ship_id=accelerated_bound,
            ),
            _freighter_placeholder(
                "reported-host-turn",
                scoreboard_turn=game_691384.PRIOR_TURN,
                built_turn=game_691384.PRIOR_TURN,
                max_ship_id=accelerated_bound,
            ),
            _freighter_placeholder(
                "turn-5", scoreboard_turn=5, built_turn=5, max_ship_id=TURN_5_FREIGHTER_ID_BOUND
            ),
            _freighter_placeholder(
                "turn-10", scoreboard_turn=10, built_turn=10, max_ship_id=TURN_10_FREIGHTER_ID_BOUND
            ),
        ],
    )


def _ingested_turn_12_ledger() -> FleetAcquisitionLedger:
    ledger = _ledger_entering_turn_12()
    turn = game_691384.raw_turn_691384(game_691384.FREIGHTER_HANDOVER_TURN)
    apply_id_bounds_then_observations(
        ledger, FleetTurnContext.from_turn(turn), perspective=game_691384.PERSPECTIVE
    )
    return ledger


def _record(ledger: FleetAcquisitionLedger, record_id: str) -> FleetShipRecord:
    return next(record for record in ledger.records if record.record_id == record_id)


def test_every_sighted_freighter_matches_an_inferred_build():
    ledger = _ingested_turn_12_ledger()

    matched = {
        record.fields.ship_id.value: record.record_id
        for record in ledger.records
        if record.record_id in PLACEHOLDER_RECORD_IDS
        and isinstance(record.fields.ship_id, FleetFieldKnown)
    }
    assert set(matched) == set(SIGHTED_FREIGHTER_IDS)
    assert any(event.kind == "option_set_match" for event in _record(ledger, matched[80]).events)


def test_the_handed_over_starting_freighter_retires_traded_without_absorbing_a_placeholder():
    ledger = _ingested_turn_12_ledger()

    starting_freighter = _record(ledger, "starting-freighter")
    assert starting_freighter.retirement is not None
    assert starting_freighter.retirement.outcome == FleetRetiredTraded(
        counterparty_player_id=game_691384.FREIGHTER_HANDOVER_RECIPIENT_ID
    )
    collapses = [
        event
        for record in ledger.records
        for event in record.events
        if event.kind == "count_collapse"
    ]
    assert not any(event.payload.get("shipId") == STARTING_FREIGHTER_SHIP_ID for event in collapses)
    assert all(
        _record(ledger, record_id).disposition == "active" for record_id in PLACEHOLDER_RECORD_IDS
    )
