"""Public scoreboard pairing fingerprints and the row lattice for ship transfer families."""

from dataclasses import replace

import pytest
from api.analytics.military_score_inference.public_scoreboard_pairing import (
    PublicScoreboardPairing,
    PublicScoreboardRow,
    TradeMatch,
    TransferFamily,
    TransferLimits,
    TransferMatch,
    classify_public_scoreboard_pairing,
    public_scoreboard_row_from_observation,
    row_lattice,
    transfer_budget_for_row,
)
from api.analytics.military_score_inference.ship_transfer_families import (
    public_scoreboard_rows_from_scores,
)

from tests import scoreboard_691384_fixtures as game_691384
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
from tests.inference_observation_helpers import reported_row_observation

_ONE_WARSHIP = TransferLimits(warship_max=1, freighter_max=0, total=1)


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
    lattice = _idle_dock_lattice(row, sample_turn.settings, trades=pairing.trades)
    assert lattice.hidden_departures == expected


def _idle_dock_lattice(row: PublicScoreboardRow, settings, *, trades: tuple[TradeMatch, ...] = ()):
    budget = transfer_budget_for_row(row, settings=settings, is_after_ship_limit=False)
    return row_lattice(row, budget, trades=trades)


def _trade_of(row: PublicScoreboardRow) -> TradeMatch:
    return TradeMatch(
        counterparty_player_id=3,
        warship_delta=row.warship_delta,
        freighter_delta=row.freighter_delta,
    )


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


def _fewest_arrival_splits(
    warship: int, freighter: int, build_counts: range
) -> set[tuple[int, int]]:
    """Every (warship, freighter) arrival pair of the build splits that need fewest arrivals."""
    splits = {
        (max(0, warship - warships_built), max(0, freighter - (built - warships_built)))
        for built in build_counts
        for warships_built in range(built + 1)
    }
    fewest = min(sum(split) for split in splits)
    return {split for split in splits if sum(split) == fewest}


@pytest.mark.parametrize("is_build_count_known", [True, False], ids=["known", "unknown"])
@pytest.mark.parametrize("built", range(4))
@pytest.mark.parametrize("freighter", range(-2, 4))
@pytest.mark.parametrize("warship", range(-2, 4))
def test_forced_arrivals_match_every_split_of_the_builds(
    sample_turn, warship, freighter, built, is_build_count_known
):
    """``built`` is the build count when known, else the starbases that bound it."""
    if is_build_count_known:
        row = _idle_dock_row(warship=warship, freighter=freighter, built=built)
        build_counts = range(built, built + 1)
    else:
        row = _row(8, warship=warship, freighter=freighter, starbases=built, priority_point_delta=1)
        build_counts = range(built + 1)
    lattice = _idle_dock_lattice(row, sample_turn.settings)
    assert (lattice.budget.implied_ships_built is not None) is is_build_count_known
    splits = _fewest_arrival_splits(warship, freighter, build_counts)
    warships, freighters = zip(*splits, strict=True)
    arrivals = lattice.forced_arrivals
    assert {sum(split) for split in splits} == {arrivals.total}
    assert (min(warships), max(warships)) == (
        arrivals.min_transfer("warship"),
        arrivals.max_transfer("warship"),
    )
    assert (min(freighters), max(freighters)) == (
        arrivals.min_transfer("freighter"),
        arrivals.max_transfer("freighter"),
    )
    assert (len(splits) > 1) is lattice.has_unknown_class_arrival


def test_trade_leaves_the_column_drop_but_no_visible_departure(sample_turn):
    row = _idle_dock_row(warship=1, freighter=-1, built=1)
    lattice = _idle_dock_lattice(row, sample_turn.settings, trades=(_trade_of(row),))
    assert lattice.has_trade
    assert lattice.column_drop("freighter") == 1
    assert lattice.required_departures("freighter") == 1
    assert lattice.untraded_departures("freighter") == 0
    assert lattice.column_drop("warship") == 0


def test_drop_without_a_compatible_counter_delta_has_no_match():
    pairing = classify_public_scoreboard_pairing(
        _row(8, warship=-1, military_2x=-40),
        (_row(3, freighter=1),),
    )
    assert pairing.matches == ()


def test_compatible_counter_delta_is_gift():
    pairing = classify_public_scoreboard_pairing(
        _row(8, warship=-1, military_2x=-40),
        (_row(3, warship=1, military_2x=40),),
    )
    assert len(pairing.matches) == 1
    match = pairing.matches[0]
    assert match.family == "gift"
    assert match.counterparty_player_id == 3
    assert match.limits == _ONE_WARSHIP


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
    assert all(match.limits.max_transfer("warship") == 1 for match in pairing.matches)


def test_count_flat_class_flip_is_trade():
    pairing = classify_public_scoreboard_pairing(
        _row(8, warship=-1, freighter=1, military_2x=-40),
        (_row(3, warship=1, freighter=-1, military_2x=40),),
    )
    assert pairing.matches == (
        TradeMatch(counterparty_player_id=3, warship_delta=-1, freighter_delta=1),
    )
    assert not pairing.trades[0].is_same_class_swap


def test_count_flat_military_swap_is_trade():
    pairing = classify_public_scoreboard_pairing(
        _row(8, military_2x=-40),
        (_row(3, military_2x=40),),
    )
    assert pairing.matches == (
        TradeMatch(counterparty_player_id=3, warship_delta=0, freighter_delta=0),
    )
    assert pairing.trades[0].is_same_class_swap


def test_same_class_swap_requires_one_warship_departure_no_column_shows(sample_turn):
    row = _row(8, military_2x=-40)
    lattice = _idle_dock_lattice(row, sample_turn.settings, trades=(_trade_of(row),))
    assert lattice.column_drop("warship") == 0
    assert lattice.required_departures("warship") == 1
    assert lattice.required_departures("freighter") == 0


def _transfer_match(family: TransferFamily) -> TransferMatch:
    return TransferMatch(
        family=family,
        source="raw_drop",
        counterparty_player_id=3,
        counterparty_military_delta_2x=0,
        limits=_ONE_WARSHIP,
    )


def test_pairing_separates_trades_from_transfers_of_each_family():
    trade = TradeMatch(counterparty_player_id=4, warship_delta=0, freighter_delta=0)
    gift = _transfer_match("gift")
    acquired = _transfer_match("acquired")
    pairing = PublicScoreboardPairing(
        matches=(gift, trade, acquired),
    )
    assert pairing.trades == (trade,)
    assert pairing.transfers("gift") == (gift,)
    assert pairing.transfers("acquired") == (acquired,)
    assert replace(pairing, matches=(gift, acquired)).trades == ()


def test_matched_incoming_hull_is_acquired_ship():
    pairing = classify_public_scoreboard_pairing(
        _row(8, warship=1, military_2x=40),
        (_row(3, warship=-1, military_2x=-40),),
    )
    assert len(pairing.matches) == 1
    match = pairing.matches[0]
    assert match.family == "acquired"
    assert match.counterparty_player_id == 3
    assert match.limits == _ONE_WARSHIP


def test_military_swap_trade_tolerates_rounding_offset():
    pairing = classify_public_scoreboard_pairing(
        _row(8, military_2x=-40),
        (_row(3, military_2x=39),),
    )
    assert pairing.matches == (
        TradeMatch(counterparty_player_id=3, warship_delta=0, freighter_delta=0),
    )


def test_gift_tolerates_counterparty_military_rounding():
    pairing = classify_public_scoreboard_pairing(
        _row(8, warship=-1, military_2x=-40),
        (_row(3, warship=1, military_2x=39),),
    )
    assert len(pairing.matches) == 1
    assert pairing.matches[0].family == "gift"
    assert pairing.matches[0].limits.max_transfer("warship") == 1


def test_zero_noise_rows_do_not_match_as_trade():
    pairing = classify_public_scoreboard_pairing(
        _row(8),
        (_row(3),),
    )
    assert pairing.matches == ()


def test_beyond_tolerance_military_mismatch_is_not_a_trade():
    pairing = classify_public_scoreboard_pairing(
        _row(8, military_2x=-40),
        (_row(3, military_2x=30),),
    )
    assert pairing.matches == ()


def test_gift_is_limited_to_the_ships_the_peer_gained():
    pairing = classify_public_scoreboard_pairing(
        _row(8, warship=-2, military_2x=-80),
        (_row(3, warship=1, military_2x=40),),
    )
    assert pairing.matches[0].family == "gift"
    assert pairing.matches[0].limits.max_transfer("warship") == 1


def test_raw_drop_gift_still_requires_opposite_military_signs():
    pairing = classify_public_scoreboard_pairing(
        _row(8, warship=-1, military_2x=40),
        (_row(3, warship=1, military_2x=40),),
    )
    assert pairing.matches == ()


def test_privateer_idle_dock_budget_is_one_arrival(sample_turn):
    lattice = _idle_dock_lattice(privateer_row(), sample_turn.settings)
    assert lattice.forced_arrivals.total == 1
    budget = lattice.budget
    assert budget.implied_ships_built == 2
    assert budget.net == 3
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


def test_excess_out_without_raw_drop_is_pp_only():
    budget = transfer_budget_for_row(federation_row(), settings=None, is_after_ship_limit=False)
    assert budget.implied_ships_built is None
    assert budget.excess_out == 0


def test_dock_cap_forces_the_rise_above_the_starbases():
    lattice = _idle_dock_lattice(privateer_row(), settings=None)
    assert lattice.budget.implied_ships_built is None
    assert lattice.budget.excess_out == 0
    assert lattice.forced_arrivals.total == 1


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
    assert all(match.limits == _ONE_WARSHIP for match in pairing.matches)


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
    assert match.limits == _ONE_WARSHIP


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
    assert privateer_match.limits == _ONE_WARSHIP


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
    assert match.limits == TransferLimits(warship_max=1, freighter_max=1, total=1)
    assert match.limits.is_total_shared


def test_pp_gap_does_not_admit_unpaired_acquired(sample_turn):
    pairing = classify_public_scoreboard_pairing(
        privateer_row(),
        (_zeroed_excess_out(birds_row()),),
        settings=sample_turn.settings,
        is_after_ship_limit=False,
    )
    assert pairing.matches == ()


def test_pp_gap_needs_a_forced_arrival_not_only_a_possible_one(sample_turn):
    receiver = _row(8, warship=1, military_2x=40, starbases=3, priority_point_delta=1)
    lattice = _idle_dock_lattice(receiver, sample_turn.settings)
    assert lattice.budget.implied_ships_built is None
    assert (lattice.possible_arrivals.total, lattice.forced_arrivals.total) == (1, 0)
    donor = birds_row()
    assert _idle_dock_lattice(donor, sample_turn.settings).budget.excess_out == 1
    pairing = classify_public_scoreboard_pairing(receiver, (donor,), settings=sample_turn.settings)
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


def _turn_18_pairing(player_id: int) -> PublicScoreboardPairing:
    turn = game_691384.raw_turn_691384(game_691384.WARSHIP_ARRIVAL_TURN)
    score = next(score for score in turn.scores if score.ownerid == player_id)
    return classify_public_scoreboard_pairing(
        public_scoreboard_row_from_observation(reported_row_observation(score, turn)),
        public_scoreboard_rows_from_scores(turn.scores, this_player_id=player_id, turn=turn),
        settings=turn.settings,
    )


def test_row_that_can_only_lose_a_freighter_is_not_a_warship_donor():
    pairing = _turn_18_pairing(game_691384.WARSHIP_ARRIVAL_PLAYER_ID)
    assert [
        (match.family, match.source, match.counterparty_player_id) for match in pairing.matches
    ] == [("acquired", "pp_gap", game_691384.WARSHIP_ARRIVAL_DONOR_ID)]


def test_row_whose_own_builds_explain_its_rise_is_not_a_receiver():
    pairing = _turn_18_pairing(game_691384.FREIGHTER_DEPARTURE_PLAYER_ID)
    assert game_691384.FREIGHTER_BUILDER_PLAYER_ID not in {
        match.counterparty_player_id for match in pairing.matches
    }


def test_pp_gap_pair_with_conflicting_classes_is_no_match_from_either_side(sample_turn):
    freighter_donor = _idle_dock_row(warship=1, freighter=-1, built=1)
    warship_receiver = _row(3, warship=1, military_2x=40)
    for this_row, other in (
        (freighter_donor, warship_receiver),
        (warship_receiver, freighter_donor),
    ):
        pairing = classify_public_scoreboard_pairing(
            this_row, (other,), settings=sample_turn.settings
        )
        assert pairing.matches == ()


_WARSHIP_SIDE_OF_TRADE = _row(3, warship=1, freighter=-1, military_2x=40)


def test_drop_traded_with_a_third_row_is_not_a_donor(sample_turn):
    traded_warship = _row(4, warship=-1, freighter=1, military_2x=-40)
    pairing = classify_public_scoreboard_pairing(
        _row(8, warship=1, military_2x=40),
        (_WARSHIP_SIDE_OF_TRADE, traded_warship),
        settings=sample_turn.settings,
    )
    assert pairing.matches == ()


def test_trade_row_with_a_hidden_departure_is_still_a_donor(sample_turn):
    traded_warship_and_one_build = _row(
        4, warship=-1, freighter=1, military_2x=-40, starbases=1, priority_point_delta=0
    )
    pairing = classify_public_scoreboard_pairing(
        _row(8, warship=1, military_2x=40),
        (_WARSHIP_SIDE_OF_TRADE, traded_warship_and_one_build),
        settings=sample_turn.settings,
    )
    assert [(match.family, match.counterparty_player_id) for match in pairing.matches] == [
        ("acquired", 4)
    ]


def test_hidden_departures_that_fill_both_rising_columns_have_known_classes(sample_turn):
    pairing = classify_public_scoreboard_pairing(
        _idle_dock_row(warship=0, freighter=0, built=2),
        (_row(3, warship=1, freighter=1, military_2x=40),),
        settings=sample_turn.settings,
    )
    limits = pairing.matches[0].limits
    assert limits == TransferLimits(warship_max=1, freighter_max=1, total=2)
    assert not limits.is_total_shared


def test_receiver_build_count_limits_a_raw_gift_of_both_classes(sample_turn):
    pairing = classify_public_scoreboard_pairing(
        _row(8, warship=-1, freighter=-1, military_2x=-40),
        (_row(3, warship=1, freighter=1, military_2x=40, starbases=1),),
        settings=sample_turn.settings,
    )
    match = pairing.matches[0]
    assert (match.family, match.source) == ("gift", "raw_drop")
    assert match.limits == TransferLimits(warship_max=1, freighter_max=1, total=1)


@pytest.mark.parametrize(
    ("warship", "freighter", "built", "has_trade", "departures", "arrivals"),
    [
        # departures and arrivals are (warship max, freighter max, total)
        (1, -1, 1, False, (0, 1, 1), (0, 0, 0)),
        (0, -1, 1, False, (1, 2, 2), (0, 0, 0)),
        (0, 0, 2, False, (2, 2, 2), (0, 0, 0)),
        (2, 1, 1, False, (0, 0, 0), (2, 1, 2)),
        (2, -1, 0, False, (0, 1, 1), (2, 0, 2)),
        (2, -2, 1, True, (1, 1, 1), (0, 0, 0)),
    ],
)
def test_lattice_bounds_departures_and_arrivals_per_class(
    sample_turn, warship, freighter, built, has_trade, departures, arrivals
):
    row = _idle_dock_row(warship=warship, freighter=freighter, built=built)
    lattice = _idle_dock_lattice(
        row, sample_turn.settings, trades=(_trade_of(row),) if has_trade else ()
    )
    assert (
        lattice.max_departures("warship"),
        lattice.max_departures("freighter"),
        lattice.total_departures,
    ) == departures
    limits = TransferLimits(*arrivals)
    assert lattice.possible_arrivals == limits
    assert lattice.forced_arrivals == limits


def test_unknown_build_count_makes_every_rise_possible_but_only_the_dock_excess_forced(sample_turn):
    lattice = _idle_dock_lattice(
        _row(8, warship=1, freighter=2, starbases=2, priority_point_delta=1),
        sample_turn.settings,
    )
    assert lattice.budget.implied_ships_built is None
    assert lattice.possible_arrivals == TransferLimits(warship_max=1, freighter_max=2, total=3)
    assert lattice.forced_arrivals == TransferLimits(warship_max=1, freighter_max=1, total=1)
