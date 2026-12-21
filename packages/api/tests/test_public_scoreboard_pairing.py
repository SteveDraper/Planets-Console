"""Public scoreboard pairing fingerprints and the row lattice for ship transfer families."""

import pytest
from api.analytics.military_score_inference.public_scoreboard_pairing import (
    PairingMatch,
    PublicScoreboardPairing,
    PublicScoreboardRow,
    TransferFamily,
    classify_public_scoreboard_pairing,
    row_lattice,
    transfer_budget_for_row,
)
from api.analytics.military_score_inference.ship_transfer_families import (
    public_scoreboard_rows_from_scores,
)

from tests.fixtures.pp_gap_transfer import (
    BIRDS_PLAYER_ID,
    FEDERATION_PLAYER_ID,
    PRIVATEER_PLAYER_ID,
    birds_row,
    federation_row,
    mixed_residual_receiver_row,
    privateer_peer_rows,
    privateer_peer_scores,
    privateer_row,
)


def _row(
    player_id: int,
    *,
    warship: int = 0,
    freighter: int = 0,
    military_2x: int = 0,
    starbases: int = 0,
    priority_point_delta: int = 0,
) -> PublicScoreboardRow:
    return PublicScoreboardRow(
        player_id=player_id,
        warship_delta=warship,
        freighter_delta=freighter,
        military_delta_2x=military_2x,
        starbases=starbases,
        priority_point_delta=priority_point_delta,
    )


def _idle_dock_row(*, warship: int, freighter: int, built: int) -> PublicScoreboardRow:
    """Player 8 on the idle-dock PP lattice with ``built`` ships built this turn."""
    starbases = max(built, 1)
    return _row(
        8,
        warship=warship,
        freighter=freighter,
        military_2x=40 * warship,
        starbases=starbases,
        priority_point_delta=2 * (starbases - built),
    )


_HIDDEN_DEPARTURE_CASES = {
    "flat row, one build": (_idle_dock_row(warship=0, freighter=0, built=1), (), 1),
    "freighter drop covers the build": (_idle_dock_row(warship=1, freighter=-1, built=1), (), 0),
    "two-class drop, no build": (_idle_dock_row(warship=-1, freighter=-1, built=0), (), 0),
    "freighter drop covers one of three builds": (
        _idle_dock_row(warship=1, freighter=-1, built=3),
        (),
        2,
    ),
    "class-flip trade hides the arrival": (
        _idle_dock_row(warship=1, freighter=-1, built=1),
        (_row(3, warship=-1, freighter=1, military_2x=-40),),
        1,
    ),
    "warship-pinned PP-gap peer": (
        _idle_dock_row(warship=1, freighter=-1, built=1),
        (_row(3, warship=1, military_2x=40),),
        0,
    ),
    "freighter-pinned PP-gap peer": (
        _idle_dock_row(warship=1, freighter=-1, built=1),
        (_row(3, freighter=1),),
        0,
    ),
    "two warship gift peers": (
        _idle_dock_row(warship=-1, freighter=-1, built=1),
        (_row(3, warship=1, military_2x=40), _row(4, warship=1, military_2x=40)),
        1,
    ),
    "flat row with a PP-gap gift": (
        _idle_dock_row(warship=0, freighter=0, built=1),
        (_row(3, warship=1, military_2x=40),),
        1,
    ),
    "off-lattice PP": (_row(8, starbases=1, priority_point_delta=1), (), 0),
}


@pytest.mark.parametrize(
    ("row", "peers", "expected"),
    _HIDDEN_DEPARTURE_CASES.values(),
    ids=_HIDDEN_DEPARTURE_CASES.keys(),
)
def test_hidden_departures_are_budget_departures_the_class_columns_do_not_show(
    sample_turn, row, peers, expected
):
    pairing = classify_public_scoreboard_pairing(row, peers, settings=sample_turn.settings)
    lattice = _idle_dock_lattice(row, sample_turn.settings, has_trade=pairing.has_trade)
    assert lattice.hidden_departures == expected


def _idle_dock_lattice(row: PublicScoreboardRow, settings, *, has_trade: bool = False):
    budget = transfer_budget_for_row(row, settings=settings, is_after_ship_limit=False)
    return row_lattice(row, budget, has_trade=has_trade)


def _departure_splits(warship: int, freighter: int, built: int) -> list[tuple[int, int]]:
    """Every (warship, freighter) departure pair that closes both columns with no arrival."""
    splits = []
    for warships_built in range(built + 1):
        warships_departed = warships_built - warship
        freighters_departed = built - warships_built - freighter
        if warships_departed >= 0 and freighters_departed >= 0:
            splits.append((warships_departed, freighters_departed))
    return splits


@pytest.mark.parametrize("built", range(5))
@pytest.mark.parametrize("freighter", range(-3, 4))
@pytest.mark.parametrize("warship", range(-3, 4))
def test_hidden_departures_match_every_split_of_the_builds(sample_turn, warship, freighter, built):
    splits = _departure_splits(warship, freighter, built)
    if not splits:
        assert built < max(0, warship) + max(0, freighter)
        return
    lattice = _idle_dock_lattice(
        _idle_dock_row(warship=warship, freighter=freighter, built=built), sample_turn.settings
    )
    visible_departures = max(0, -warship) + max(0, -freighter)
    assert {sum(split) - visible_departures for split in splits} == {lattice.hidden_departures}
    assert (len(splits) > 1) is lattice.has_unknown_class_departure


@pytest.mark.parametrize(
    ("warship", "freighter", "expected"),
    [
        (2, 0, "warship"),
        (0, 2, "freighter"),
        (2, 1, None),
        (3, -1, None),
        (-1, 3, None),
    ],
)
def test_arrival_class_is_the_one_rising_class_beside_a_flat_column(
    sample_turn, warship, freighter, expected
):
    row = _idle_dock_row(warship=warship, freighter=freighter, built=1)
    lattice = _idle_dock_lattice(row, sample_turn.settings)
    assert lattice.budget.excess_in > 0
    assert lattice.arrival_class() == expected
    assert lattice.has_unknown_class_arrival is (expected is None)


def test_row_without_an_arrival_has_no_unknown_class_arrival(sample_turn):
    lattice = _idle_dock_lattice(
        _idle_dock_row(warship=1, freighter=1, built=2), sample_turn.settings
    )
    assert lattice.arrival_class() is None
    assert not lattice.has_unknown_class_arrival


def test_trade_leaves_the_column_drop_but_no_visible_departure(sample_turn):
    row = _idle_dock_row(warship=1, freighter=-1, built=1)
    lattice = _idle_dock_lattice(row, sample_turn.settings, has_trade=True)
    assert lattice.column_drop("freighter") == 1
    assert lattice.untraded_departures("freighter") == 0
    assert lattice.column_drop("warship") == 0


def test_unmatched_warship_drop_is_ship_loss_fingerprint():
    pairing = classify_public_scoreboard_pairing(
        _row(8, warship=-1, military_2x=-40),
        (_row(3, freighter=1),),
    )
    assert pairing.matches == ()
    assert pairing.unmatched_warship_drop == 1
    assert pairing.unmatched_freighter_drop == 0


def test_compatible_counter_delta_is_gift_not_loss():
    pairing = classify_public_scoreboard_pairing(
        _row(8, warship=-1, military_2x=-40),
        (_row(3, warship=1, military_2x=40),),
    )
    assert len(pairing.matches) == 1
    match = pairing.matches[0]
    assert match.family == "gift"
    assert match.counterparty_player_id == 3
    assert match.warship_delta == -1
    assert pairing.unmatched_warship_drop == 0


def test_several_gift_counterparties_are_distinct_matches():
    pairing = classify_public_scoreboard_pairing(
        _row(8, warship=-2, military_2x=-80),
        (
            _row(3, warship=1, military_2x=40),
            _row(4, warship=1, military_2x=40),
        ),
    )
    counterparties = {match.counterparty_player_id for match in pairing.matches}
    assert counterparties == {3, 4}
    assert all(match.family == "gift" for match in pairing.matches)
    assert all(match.warship_delta == -1 for match in pairing.matches)
    assert pairing.unmatched_warship_drop == 0


def test_count_flat_class_flip_is_trade():
    pairing = classify_public_scoreboard_pairing(
        _row(8, warship=-1, freighter=1, military_2x=-40),
        (_row(3, warship=1, freighter=-1, military_2x=40),),
    )
    assert len(pairing.matches) == 1
    match = pairing.matches[0]
    assert match.family == "trade"
    assert match.counterparty_player_id == 3
    assert match.warship_delta == -1
    assert match.freighter_delta == 1
    assert pairing.unmatched_warship_drop == 0
    assert pairing.unmatched_freighter_drop == 0


def test_count_flat_military_swap_is_trade():
    pairing = classify_public_scoreboard_pairing(
        _row(8, military_2x=-40),
        (_row(3, military_2x=40),),
    )
    assert len(pairing.matches) == 1
    assert pairing.matches[0].family == "trade"
    assert pairing.matches[0].counterparty_player_id == 3


def _match(family: TransferFamily) -> PairingMatch:
    return PairingMatch(
        family=family,
        counterparty_player_id=3,
        warship_delta=0,
        freighter_delta=0,
        counterparty_military_delta_2x=0,
    )


def test_pairing_has_trade_only_when_a_match_is_a_trade():
    with_trade = PublicScoreboardPairing(
        matches=(_match("gift"), _match("trade")),
        unmatched_warship_drop=0,
        unmatched_freighter_drop=0,
    )
    without_trade = PublicScoreboardPairing(
        matches=(_match("gift"), _match("acquired")),
        unmatched_warship_drop=0,
        unmatched_freighter_drop=0,
    )
    assert with_trade.has_trade
    assert not without_trade.has_trade


def test_matched_incoming_hull_is_acquired_ship():
    pairing = classify_public_scoreboard_pairing(
        _row(8, warship=1, military_2x=40),
        (_row(3, warship=-1, military_2x=-40),),
    )
    assert len(pairing.matches) == 1
    match = pairing.matches[0]
    assert match.family == "acquired"
    assert match.counterparty_player_id == 3
    assert match.warship_delta == 1
    assert pairing.unmatched_warship_drop == 0


def test_military_swap_trade_tolerates_rounding_offset():
    pairing = classify_public_scoreboard_pairing(
        _row(8, military_2x=-40),
        (_row(3, military_2x=39),),
    )
    assert len(pairing.matches) == 1
    assert pairing.matches[0].family == "trade"
    assert pairing.matches[0].counterparty_player_id == 3


def test_gift_tolerates_counterparty_military_rounding():
    pairing = classify_public_scoreboard_pairing(
        _row(8, warship=-1, military_2x=-40),
        (_row(3, warship=1, military_2x=39),),
    )
    assert len(pairing.matches) == 1
    assert pairing.matches[0].family == "gift"
    assert pairing.matches[0].warship_delta == -1
    assert pairing.unmatched_warship_drop == 0


def test_zero_noise_rows_do_not_match_as_trade():
    pairing = classify_public_scoreboard_pairing(
        _row(8),
        (_row(3),),
    )
    assert pairing.matches == ()
    assert pairing.unmatched_warship_drop == 0
    assert pairing.unmatched_freighter_drop == 0


def test_beyond_tolerance_military_mismatch_is_not_a_trade():
    pairing = classify_public_scoreboard_pairing(
        _row(8, military_2x=-40),
        (_row(3, military_2x=30),),
    )
    assert pairing.matches == ()


def test_partial_gift_leaves_unmatched_loss():
    pairing = classify_public_scoreboard_pairing(
        _row(8, warship=-2, military_2x=-80),
        (_row(3, warship=1, military_2x=40),),
    )
    assert pairing.matches[0].family == "gift"
    assert pairing.matches[0].warship_delta == -1
    assert pairing.unmatched_warship_drop == 1


def test_raw_drop_gift_still_requires_opposite_military_signs():
    pairing = classify_public_scoreboard_pairing(
        _row(8, warship=-1, military_2x=40),
        (_row(3, warship=1, military_2x=40),),
    )
    assert pairing.matches == ()
    assert pairing.unmatched_warship_drop == 1


def test_privateer_idle_dock_budget_is_one_arrival(sample_turn):
    budget = transfer_budget_for_row(
        privateer_row(),
        settings=sample_turn.settings,
        is_after_ship_limit=False,
    )
    assert budget.implied_ships_built == 2
    assert budget.net == 3
    assert budget.excess_in == 1
    assert budget.excess_out == 0


def test_federation_idle_dock_budget_is_one_departure(sample_turn):
    budget = transfer_budget_for_row(
        federation_row(),
        settings=sample_turn.settings,
        is_after_ship_limit=False,
    )
    assert budget.implied_ships_built == 2
    assert budget.net == 1
    assert budget.excess_out == 1
    assert budget.excess_in == 0


def test_excess_out_without_raw_drop_is_pp_only():
    budget = transfer_budget_for_row(federation_row(), settings=None, is_after_ship_limit=False)
    assert budget.implied_ships_built is None
    assert budget.excess_out == 0
    assert budget.excess_in == 0


def test_dock_cap_floor_sees_net_above_starbases():
    budget = transfer_budget_for_row(privateer_row(), settings=None, is_after_ship_limit=False)
    assert budget.implied_ships_built is None
    assert budget.excess_in == 1
    assert budget.excess_out == 0


def test_pp_gap_pairs_privateer_with_fed_or_birds_as_alternative_donors(sample_turn):
    pairing = classify_public_scoreboard_pairing(
        privateer_row(),
        privateer_peer_rows(),
        settings=sample_turn.settings,
        is_after_ship_limit=False,
    )
    counterparties = {match.counterparty_player_id for match in pairing.matches}
    assert counterparties == {FEDERATION_PLAYER_ID, BIRDS_PLAYER_ID}
    assert all(match.family == "acquired" for match in pairing.matches)
    assert all(match.source == "pp_gap" for match in pairing.matches)
    assert all(match.warship_delta == 1 for match in pairing.matches)
    assert all(match.freighter_delta == 0 for match in pairing.matches)
    assert all(match.transfer_count == 1 for match in pairing.matches)
    assert all(match.pinned_class == "warship" for match in pairing.matches)


def test_pp_gap_acquired_does_not_require_opposite_class_or_military_signs(sample_turn):
    pairing = classify_public_scoreboard_pairing(
        privateer_row(),
        (federation_row(),),
        settings=sample_turn.settings,
        is_after_ship_limit=False,
    )
    assert len(pairing.matches) == 1
    match = pairing.matches[0]
    assert match.family == "acquired"
    assert federation_row().warship_delta == 0
    assert privateer_row().military_delta_2x > 0
    assert federation_row().military_delta_2x > 0
    assert match.warship_delta == 1


def test_pp_gap_gift_is_symmetric_to_acquired(sample_turn):
    pairing = classify_public_scoreboard_pairing(
        federation_row(),
        (privateer_row(), birds_row()),
        settings=sample_turn.settings,
        is_after_ship_limit=False,
    )
    privateer_match = next(
        match for match in pairing.matches if match.counterparty_player_id == PRIVATEER_PLAYER_ID
    )
    assert privateer_match.family == "gift"
    assert privateer_match.source == "pp_gap"
    assert privateer_match.warship_delta == -1
    assert privateer_match.freighter_delta == 0
    assert privateer_match.transfer_count == 1
    assert privateer_match.pinned_class == "warship"


def test_pp_gap_unknown_class_is_one_transfer_not_two_columns(sample_turn):
    receiver = mixed_residual_receiver_row()
    pairing = classify_public_scoreboard_pairing(
        receiver,
        (federation_row(),),
        settings=sample_turn.settings,
        is_after_ship_limit=False,
    )
    assert receiver.warship_delta != 0 and receiver.freighter_delta != 0
    assert len(pairing.matches) == 1
    match = pairing.matches[0]
    assert match.family == "acquired"
    assert match.source == "pp_gap"
    assert match.transfer_count == 1
    assert match.pinned_class is None
    assert match.warship_delta == 0
    assert match.freighter_delta == 0
    assert match.is_unpinned_class_choice()


def test_pp_gap_does_not_admit_unpaired_acquired(sample_turn):
    pairing = classify_public_scoreboard_pairing(
        privateer_row(),
        (_zeroed_excess_out(birds_row()),),
        settings=sample_turn.settings,
        is_after_ship_limit=False,
    )
    assert pairing.matches == ()


def _zeroed_excess_out(row: PublicScoreboardRow) -> PublicScoreboardRow:
    """Force k == net so idle-dock excess_out is 0 (PP-gap giver disappears)."""
    net = row.warship_delta + row.freighter_delta
    return PublicScoreboardRow(
        player_id=row.player_id,
        warship_delta=row.warship_delta,
        freighter_delta=row.freighter_delta,
        military_delta_2x=row.military_delta_2x,
        starbases=max(net, 0),
        priority_point_delta=0,
        planet_delta=row.planet_delta,
        starbase_delta=row.starbase_delta,
    )


def test_peer_rows_include_viewpoint_federation_when_solving_privateer(sample_turn):
    peers = public_scoreboard_rows_from_scores(
        privateer_peer_scores(),
        this_player_id=PRIVATEER_PLAYER_ID,
        turn=sample_turn,
    )
    peer_ids = {row.player_id for row in peers}
    assert FEDERATION_PLAYER_ID in peer_ids
    assert BIRDS_PLAYER_ID in peer_ids
    assert PRIVATEER_PLAYER_ID not in peer_ids
    fed = next(row for row in peers if row.player_id == FEDERATION_PLAYER_ID)
    assert fed.warship_delta == 0
    assert fed.freighter_delta == 1
    assert fed.starbases == 3
    assert fed.priority_point_delta == 2
