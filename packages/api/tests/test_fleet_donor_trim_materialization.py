"""Donor trim through the approximate and terminal fleet materializations."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.fleet.approximate_fleet import approximate_fleet_ledger, terminal_fleet_ledger
from api.analytics.fleet.field_constraints import known_ship_id_value
from api.analytics.fleet.held_solutions import FleetInferenceMaterialization
from api.analytics.fleet.types import (
    DONOR_TRIM_EVENT_SOURCE,
    FleetAcquisitionLedger,
    FleetCountDiscrepancy,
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
from api.analytics.military_score_inference.solver import STATUS_EXACT
from api.concepts.hulls import GENERIC_FREIGHTER_SENTINEL_HULL_ID
from api.models.game import TurnInfo
from api.models.player import ScoreChangeSource
from api.models.ship import Ship
from api.serialization.inference_row_persistence import PersistedInferenceRow
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.storage.memory_asset import MemoryAssetBackend
from api_test_support.export_chain_test_fixtures import stored_rows_inference_materialization

from tests.fleet_fixtures import fleet_turn_context, single_ship_turn
from tests.scores_exports_helpers import ship_build_wire

DONOR_ID = 8
RECIPIENT_ID = 3
GIFT_TURN = 12
RETURN_TURN = GIFT_TURN + 1
GIVEN_SHIP_ID = 8
KEPT_SHIP_ID = 9
FREIGHTER_HULL_ID = 15
WARSHIP_HULL_ID = 1
GIVEN_BUILT_TURN = 5
FREIGHTER_ENGINE_ID = 9
# A third player whose fleet keeps the scoreboard's max ship-id bound above the ids used here.
BYSTANDER_ID = 4
BYSTANDER_WARSHIPS = 20


def _sighting(
    ship_id: int,
    *,
    owner_id: int,
    turn_number: int,
    hull_id: int = FREIGHTER_HULL_ID,
    built_turn: int = GIVEN_BUILT_TURN,
) -> Ship:
    ship = single_ship_turn(
        turn_number=turn_number,
        ship_id=ship_id,
        owner_id=owner_id,
        x=1000,
        y=2000,
        hull_id=hull_id,
        engine_id=FREIGHTER_ENGINE_ID,
    ).ships[0]
    return replace(ship, turn=built_turn, beams=0, torps=0, bays=0)


def _turn(
    turn_number: int,
    *,
    freighters: dict[int, tuple[int, int]],
    ships: list[Ship],
) -> TurnInfo:
    """A shell turn whose rows give each player (implied freighters, freighter change).

    A bystander row with a steady warship fleet is always present.
    """
    turn = single_ship_turn(turn_number=turn_number, ship_id=1, owner_id=DONOR_ID, x=0, y=0)
    template = replace(
        turn.scores[0],
        turn=turn_number,
        change_source=ScoreChangeSource.REPORTED,
        capitalships=0,
        shipchange=0,
        freighters=0,
        freighterchange=0,
    )
    scores = [
        replace(template, ownerid=player_id, freighters=implied, freighterchange=change)
        for player_id, (implied, change) in freighters.items()
    ]
    scores.append(replace(template, ownerid=BYSTANDER_ID, capitalships=BYSTANDER_WARSHIPS))
    return replace(
        turn,
        ships=ships,
        scores=scores,
        settings=replace(turn.settings, acceleratedturns=0),
    )


def _known_freighter(record_id: str, ship_id: int) -> FleetShipRecord:
    return FleetShipRecord(
        record_id=record_id,
        fields=FleetShipRecordFields(
            ship_id=FleetFieldKnown(ship_id),
            hull=FleetFieldKnown(FREIGHTER_HULL_ID),
            built_turn=FleetFieldKnown(GIVEN_BUILT_TURN),
        ),
        last_seen=FleetLastSeen(turn=GIFT_TURN - 1, x=1000, y=2000),
    )


def _donor_prior() -> FleetAcquisitionLedger:
    return FleetAcquisitionLedger(
        player_id=DONOR_ID,
        records=[
            _known_freighter("given", GIVEN_SHIP_ID),
            _known_freighter("kept", KEPT_SHIP_ID),
        ],
    )


def _gift_sighting(turn_number: int = GIFT_TURN) -> Ship:
    return _sighting(GIVEN_SHIP_ID, owner_id=RECIPIENT_ID, turn_number=turn_number)


def _terminal(
    prior: FleetAcquisitionLedger,
    turn: TurnInfo,
    *,
    perspective: int = RECIPIENT_ID,
) -> FleetAcquisitionLedger:
    return terminal_fleet_ledger(
        prior,
        fleet_turn_context(turn),
        game_id=turn.game.id,
        perspective=perspective,
        inference_materialization=None,
    )


def _by_id(ledger: FleetAcquisitionLedger) -> dict[str, FleetShipRecord]:
    return {record.record_id: record for record in ledger.records}


def _active_count(ledger: FleetAcquisitionLedger) -> int:
    return sum(1 for record in ledger.records if record.disposition == "active")


def _disposition_changes(record: FleetShipRecord) -> int:
    return sum(1 for event in record.events if event.kind == "disposition_change")


def _assert_traded_on(record: FleetShipRecord, *, turn: int, charged: int | None) -> None:
    assert record.disposition == "traded"
    assert record.retirement is not None
    assert record.retirement.outcome == FleetRetiredTraded(counterparty_player_id=RECIPIENT_ID)
    assert record.retirement.source == DONOR_TRIM_EVENT_SOURCE
    assert record.retirement.turn == turn
    assert record.retirement.charged_departure_turn == charged
    assert _disposition_changes(record) == 1


def test_gift_seen_under_the_recipient_on_the_gift_turn_is_traded() -> None:
    turn = _turn(
        GIFT_TURN,
        freighters={DONOR_ID: (1, -1), RECIPIENT_ID: (1, 1)},
        ships=[_gift_sighting()],
    )

    donor = _terminal(_donor_prior(), turn)
    recipient = _terminal(FleetAcquisitionLedger(player_id=RECIPIENT_ID), turn)

    _assert_traded_on(_by_id(donor)["given"], turn=GIFT_TURN, charged=GIFT_TURN)
    assert _by_id(donor)["kept"].disposition == "active"
    assert donor.discrepancy is None
    assert _active_count(donor) == 1
    recipient_active = [record for record in recipient.records if record.disposition == "active"]
    assert [known_ship_id_value(record) for record in recipient_active] == [GIVEN_SHIP_ID]
    assert all(record.retirement is None for record in recipient.records)


def test_gift_first_seen_turns_later_is_culled_then_and_charged_to_the_gift_turn() -> None:
    gift_turn = _turn(GIFT_TURN, freighters={DONOR_ID: (1, -1)}, ships=[])
    sighting_turn = _turn(
        GIFT_TURN + 2,
        freighters={DONOR_ID: (1, 0)},
        ships=[_gift_sighting(GIFT_TURN + 2)],
    )

    after_gift = _terminal(_donor_prior(), gift_turn)
    quiet = _terminal(after_gift, _turn(GIFT_TURN + 1, freighters={DONOR_ID: (1, 0)}, ships=[]))
    after_sighting = _terminal(quiet, sighting_turn)

    assert {record.disposition for record in after_gift.records} == {"active"}
    assert {record.disposition for record in quiet.records} == {"active"}
    _assert_traded_on(_by_id(after_sighting)["given"], turn=GIFT_TURN + 2, charged=GIFT_TURN)
    assert _active_count(after_sighting) == 1
    assert after_sighting.discrepancy is None


@pytest.mark.parametrize(
    "sighting",
    [
        _sighting(
            GIVEN_SHIP_ID,
            owner_id=RECIPIENT_ID,
            turn_number=GIFT_TURN,
            hull_id=WARSHIP_HULL_ID,
            built_turn=0,
        ),
        _sighting(
            GIVEN_SHIP_ID,
            owner_id=RECIPIENT_ID,
            turn_number=GIFT_TURN,
            built_turn=GIFT_TURN,
        ),
    ],
    ids=["different-hull", "built-after-last-seen"],
)
def test_recycled_id_is_not_trimmed(sighting: Ship) -> None:
    turn = _turn(GIFT_TURN, freighters={DONOR_ID: (1, -1)}, ships=[sighting])

    donor = _terminal(_donor_prior(), turn)

    assert all(record.retirement is None for record in donor.records)
    assert _by_id(donor)["given"].disposition == "active"


def test_approximate_ledger_trims_and_its_discrepancy_clears() -> None:
    turn = _turn(GIFT_TURN, freighters={DONOR_ID: (1, -1)}, ships=[_gift_sighting()])

    donor = approximate_fleet_ledger(
        _donor_prior(), fleet_turn_context(turn), perspective=RECIPIENT_ID
    )

    _assert_traded_on(_by_id(donor)["given"], turn=GIFT_TURN, charged=GIFT_TURN)
    assert donor.discrepancy is None


def test_terminal_replacement_of_an_approximate_turn_retires_once() -> None:
    turn = _turn(GIFT_TURN, freighters={DONOR_ID: (1, -1)}, ships=[_gift_sighting()])
    prior = _donor_prior()

    approximate_fleet_ledger(prior, fleet_turn_context(turn), perspective=RECIPIENT_ID)
    given_in_prior = _by_id(prior)["given"]
    assert given_in_prior.disposition == "active"
    assert given_in_prior.retirement is None

    terminal = _terminal(prior, turn)

    _assert_traded_on(_by_id(terminal)["given"], turn=GIFT_TURN, charged=GIFT_TURN)


def test_next_turn_does_not_trim_again() -> None:
    gift_turn = _turn(GIFT_TURN, freighters={DONOR_ID: (1, -1)}, ships=[_gift_sighting()])
    next_turn = _turn(
        GIFT_TURN + 1,
        freighters={DONOR_ID: (1, 0)},
        ships=[_gift_sighting(GIFT_TURN + 1)],
    )

    after_next = _terminal(_terminal(_donor_prior(), gift_turn), next_turn)

    _assert_traded_on(_by_id(after_next)["given"], turn=GIFT_TURN, charged=GIFT_TURN)
    assert _active_count(after_next) == 1
    assert after_next.discrepancy is None


def _return_turn_build_inference(turn: TurnInfo) -> FleetInferenceMaterialization:
    """Held scores for the return turn: one generic freighter build."""
    persistence = InferenceRowPersistenceService(MemoryAssetBackend(initial={}))
    persistence.put_row_without_notify(
        turn.game.id,
        DONOR_ID,
        RETURN_TURN,
        DONOR_ID,
        PersistedInferenceRow(
            status=STATUS_EXACT,
            summary=STATUS_EXACT,
            solution_count=1,
            is_complete=True,
            solutions=[
                {
                    "objectiveValue": 1,
                    "actions": [],
                    "shipBuilds": [
                        ship_build_wire(
                            combo_id=GENERIC_FREIGHTER_COMBO_ID,
                            label=GENERIC_ZERO_MILITARY_SCORE_LABEL,
                            hull_id=GENERIC_FREIGHTER_SENTINEL_HULL_ID,
                            engine_id=FREIGHTER_ENGINE_ID,
                        )
                    ],
                }
            ],
        ),
    )
    return stored_rows_inference_materialization(turn, persistence)


@pytest.mark.parametrize(
    ("has_build_inference", "returned_built_turn"),
    [(False, GIVEN_BUILT_TURN), (True, RETURN_TURN)],
    ids=["unrefined-placeholder", "refined-placeholder"],
)
def test_gift_back_adds_an_active_row_and_leaves_the_traded_row(
    has_build_inference: bool, returned_built_turn: int
) -> None:
    """The returning sighting no longer exact-matches the traded row.

    With no held scores the return turn's placeholder has no option set: the
    sighting opens a new row with its observed built turn and count collapse
    merges the placeholder into it. With held scores the sighting option-set
    matches the placeholder, whose segment-turn built turn is kept over the
    observed one.
    """
    gift_turn = _turn(GIFT_TURN, freighters={DONOR_ID: (1, -1)}, ships=[_gift_sighting()])
    return_turn = _turn(
        RETURN_TURN,
        freighters={DONOR_ID: (2, 1)},
        ships=[_sighting(GIVEN_SHIP_ID, owner_id=DONOR_ID, turn_number=RETURN_TURN)],
    )

    after_gift = _terminal(_donor_prior(), gift_turn)
    after_return = terminal_fleet_ledger(
        after_gift,
        fleet_turn_context(return_turn),
        game_id=return_turn.game.id,
        perspective=DONOR_ID,
        inference_materialization=(
            _return_turn_build_inference(return_turn) if has_build_inference else None
        ),
    )

    _assert_traded_on(_by_id(after_return)["given"], turn=GIFT_TURN, charged=GIFT_TURN)
    returned = [
        record
        for record in after_return.records
        if record.disposition == "active" and known_ship_id_value(record) == GIVEN_SHIP_ID
    ]
    assert len(returned) == 1
    is_option_set_matched = any(event.kind == "option_set_match" for event in returned[0].events)
    assert is_option_set_matched == has_build_inference
    assert returned[0].fields.built_turn == FleetFieldKnown(returned_built_turn)
    assert _active_count(after_return) == 2
    assert after_return.discrepancy is None


def test_swap_that_nets_to_zero_retires_unbacked_and_leaves_the_ledger_one_short() -> None:
    turn = _turn(GIFT_TURN, freighters={DONOR_ID: (2, 0)}, ships=[_gift_sighting()])

    donor = _terminal(_donor_prior(), turn)

    _assert_traded_on(_by_id(donor)["given"], turn=GIFT_TURN, charged=None)
    assert _active_count(donor) == 1
    assert donor.discrepancy is None


def test_untrimmed_gift_turn_shows_a_surplus() -> None:
    turn = _turn(GIFT_TURN, freighters={DONOR_ID: (1, -1)}, ships=[])

    donor = approximate_fleet_ledger(
        _donor_prior(), fleet_turn_context(turn), perspective=RECIPIENT_ID
    )

    assert donor.discrepancy == FleetCountDiscrepancy(
        host_turn=GIFT_TURN, active_row_count=2, scoreboard_implied_count=1
    )
