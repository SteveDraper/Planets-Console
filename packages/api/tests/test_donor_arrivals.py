"""Which of a donor's prior-turn ships may have arrived with the receiver."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.fleet.types import FleetFieldKnown, FleetLastSeen, FleetShipRecord
from api.analytics.military_score_inference.donor_arrivals import (
    DonorShipCandidates,
    donor_ship_candidates,
)

from tests.fixtures.ship_transfer_families import (
    _class_only_freighter_record,
    _class_only_warship_record,
    _known_warship_record,
    _viewpoint_ship,
)

SHIP_ID = 41
DONOR_ID = 3
RECEIVER_ID = 8
THIRD_PLAYER_ID = 5

_NO_CANDIDATES = DonorShipCandidates(warships=(), unknown_class_count=0)


def _candidates(synthetic_catalog_context, records, ships=()) -> DonorShipCandidates:
    return donor_ship_candidates(
        records,
        ships,
        donor_player_id=DONOR_ID,
        receiver_player_id=RECEIVER_ID,
        hulls_by_id=synthetic_catalog_context["hulls_by_id"],
    )


@pytest.fixture
def sighted_warship(synthetic_catalog_context) -> FleetShipRecord:
    record, _ = _known_warship_record(synthetic_catalog_context)
    return replace(
        record,
        fields=replace(record.fields, ship_id=FleetFieldKnown(SHIP_ID)),
        last_seen=FleetLastSeen(turn=110, x=0, y=0),
    )


@pytest.mark.parametrize(
    "ships",
    [
        (),
        (_viewpoint_ship(ship_id=SHIP_ID, ownerid=RECEIVER_ID),),
        (_viewpoint_ship(ship_id=SHIP_ID + 1, ownerid=THIRD_PLAYER_ID),),
        (_viewpoint_ship(ship_id=SHIP_ID, ownerid=THIRD_PLAYER_ID, hullid=71),),
        (replace(_viewpoint_ship(ship_id=SHIP_ID, ownerid=THIRD_PLAYER_ID), turnkilled=111),),
    ],
    ids=["not-seen", "with-the-receiver", "another-ship", "a-recycled-ship-id", "killed"],
)
def test_a_warship_not_seen_elsewhere_is_a_candidate(
    synthetic_catalog_context, sighted_warship, ships
):
    candidates = _candidates(synthetic_catalog_context, (sighted_warship,), ships)
    assert candidates.warships == (sighted_warship,)


@pytest.mark.parametrize("owner_id", [DONOR_ID, THIRD_PLAYER_ID], ids=["donor", "third-player"])
def test_a_ship_seen_with_the_donor_or_a_third_player_is_dropped(
    synthetic_catalog_context, sighted_warship, owner_id
):
    ships = (_viewpoint_ship(ship_id=SHIP_ID, ownerid=owner_id),)
    assert _candidates(synthetic_catalog_context, (sighted_warship,), ships) == _NO_CANDIDATES


@pytest.mark.parametrize("disposition", ["lost", "traded"])
def test_a_retired_ship_is_dropped(synthetic_catalog_context, sighted_warship, disposition):
    record = replace(sighted_warship, disposition=disposition)
    assert _candidates(synthetic_catalog_context, (record,)) == _NO_CANDIDATES


def test_warships_keep_ledger_order_and_ships_of_unknown_class_are_counted(
    synthetic_catalog_context, sighted_warship
):
    warship = _class_only_warship_record()
    records = (
        warship,
        _class_only_freighter_record(),
        FleetShipRecord(record_id="class-unknown"),
        sighted_warship,
    )
    assert _candidates(synthetic_catalog_context, records) == DonorShipCandidates(
        warships=(warship, sighted_warship), unknown_class_count=1
    )
