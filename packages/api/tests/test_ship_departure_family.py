"""The one outgoing family besides trade: a departure, and the players that may have received it."""

from dataclasses import replace

import pytest
from api.analytics.military_score_inference.models import InferenceProblem, ShipBuildCombo
from api.analytics.military_score_inference.public_scoreboard_pairing import (
    PublicScoreboardRow,
    classify_public_scoreboard_pairing,
    departure_receivers,
    public_scoreboard_row_from_observation,
)
from api.analytics.military_score_inference.ship_transfer_families import (
    build_ship_transfer_catalog_fragment,
)
from api.analytics.military_score_inference.solver import (
    STATUS_EXACT,
    solve_inference_problem,
)
from api.analytics.military_score_inference.uncharacterized_roster_types import DepartureReceiver

from tests.fixtures.military_score_inference import _observation
from tests.fixtures.ship_transfer_families import (
    _class_only_freighter_record,
    _known_warship_record,
    _peer_row,
    _transfer_fragment_kwargs,
)


def _receivers(observation, peer_rows, settings=None):
    return departure_receivers(
        classify_public_scoreboard_pairing(
            public_scoreboard_row_from_observation(observation), peer_rows, settings=settings
        )
    )


def _departure_ids(fragment) -> list[str]:
    return [
        action.id
        for action in fragment.actions
        if action.warship_delta + action.freighter_delta < 0
    ]


def _solve(observation, fragment, *, combos=(), is_idle_dock_enforced=False):
    return solve_inference_problem(
        InferenceProblem(
            observation=observation,
            aggregate_actions=fragment.actions,
            ship_build_combos=combos,
            enforce_idle_dock_pp_equality=is_idle_dock_enforced,
            prior_warship_departure_cap=fragment.prior_warship_departure_cap,
            prior_freighter_departure_cap=fragment.prior_freighter_departure_cap,
            prior_departure_group_caps=fragment.prior_departure_group_caps,
            acquired_ship_cap=fragment.acquired_ship_cap,
            max_solutions=20,
            time_limit_seconds=5.0,
        )
    )


def test_freighter_drop_beside_a_build_is_a_departure_with_the_freighter_peer_as_receiver(
    sample_turn, synthetic_catalog_context
):
    """680224 turn 6 player 7: +1/-1 with one build. Player 4 gained a freighter with no build."""
    observation = _observation(
        military_delta_2x=2298, warship_delta=1, freighter_delta=-1, starbases_owned=1
    )
    peers = (
        PublicScoreboardRow(
            player_id=4,
            warship_delta=0,
            freighter_delta=1,
            military_delta_2x=0,
            starbases=1,
            priority_point_delta=2,
        ),
    )
    fragment = build_ship_transfer_catalog_fragment(
        observation,
        peer_rows=peers,
        prior_fleet_records=(_class_only_freighter_record(),),
        settings=sample_turn.settings,
        **_transfer_fragment_kwargs(synthetic_catalog_context),
    )
    assert _departure_ids(fragment) == ["ship_departure:freighter:point:0"]
    assert _receivers(observation, peers, sample_turn.settings) == (
        DepartureReceiver(ship_class="freighter", player_id=4, max_count=1, shared_total=None),
    )


def _two_class_drop(synthetic_catalog_context, settings, peer_rows):
    """-1/-1 with no build, over two warships of one military value and one freighter."""
    first, military_2x = _known_warship_record(synthetic_catalog_context, record_id="serpent-a")
    second, _ = _known_warship_record(synthetic_catalog_context, record_id="serpent-b")
    observation = _observation(military_delta_2x=-military_2x, warship_delta=-1, freighter_delta=-1)
    fragment = build_ship_transfer_catalog_fragment(
        observation,
        peer_rows=peer_rows,
        prior_fleet_records=(first, second, _class_only_freighter_record()),
        settings=settings,
        **_transfer_fragment_kwargs(synthetic_catalog_context),
    )
    return observation, fragment, military_2x


def test_several_peers_are_alternative_receivers_of_one_departure(
    sample_turn, synthetic_catalog_context
):
    peers = (
        _peer_row(3, warship=1, military_2x=40),
        _peer_row(4, warship=1, military_2x=40),
        replace(_peer_row(5, warship=1, military_2x=40), starbases=1),
    )
    observation, fragment, military_2x = _two_class_drop(
        synthetic_catalog_context, sample_turn.settings, peers
    )
    assert _departure_ids(fragment) == [
        f"ship_departure:warship:point:{military_2x}",
        "ship_departure:freighter:point:0",
    ]
    for action in fragment.actions:
        assert action.counterparty_player_id is None
        assert (action.priority_point_delta, action.build_slot_usage) == (0, 0)
    assert _receivers(observation, peers, sample_turn.settings) == (
        DepartureReceiver(ship_class="warship", player_id=3, max_count=1, shared_total=None),
        DepartureReceiver(ship_class="warship", player_id=4, max_count=1, shared_total=None),
    )


def test_peer_with_one_unbuilt_arrival_of_either_class_shares_it_between_two_departures(
    sample_turn, synthetic_catalog_context
):
    peers = (replace(_peer_row(3, warship=1, freighter=1, military_2x=40), starbases=1),)
    observation, fragment, military_2x = _two_class_drop(
        synthetic_catalog_context, sample_turn.settings, peers
    )
    assert _departure_ids(fragment) == [
        f"ship_departure:warship:point:{military_2x}",
        "ship_departure:freighter:point:0",
    ]
    assert _receivers(observation, peers, sample_turn.settings) == (
        DepartureReceiver(ship_class="warship", player_id=3, max_count=1, shared_total=1),
        DepartureReceiver(ship_class="freighter", player_id=3, max_count=1, shared_total=1),
    )


def test_departures_match_the_drop_when_nothing_was_built(sample_turn, synthetic_catalog_context):
    observation, fragment, military_2x = _two_class_drop(
        synthetic_catalog_context, sample_turn.settings, ()
    )
    result = _solve(
        observation, fragment, combos=(_warship_combo(military_2x),), is_idle_dock_enforced=True
    )
    assert result.status == STATUS_EXACT
    for solution in result.solutions:
        assert {action.action_id: action.count for action in solution.actions} == {
            f"ship_departure:warship:point:{military_2x}": 1,
            "ship_departure:freighter:point:0": 1,
        }


def _warship_combo(military_2x: int) -> ShipBuildCombo:
    return ShipBuildCombo(
        combo_id="combo_warship",
        hull_id=24,
        engine_id=1,
        beam_id=1,
        torp_id=None,
        beam_count=2,
        launcher_count=0,
        labels=("Serpent",),
        score_delta_2x=military_2x,
        warship_delta=1,
        build_slot_usage=1,
        upper_bound=1,
    )


def _one_group_warship_drop(synthetic_catalog_context, *, build_military_2x: int):
    """-1 warship off the priority-point lattice, over two warships of one military value."""
    first, military_2x = _known_warship_record(synthetic_catalog_context, record_id="serpent-a")
    second, _ = _known_warship_record(synthetic_catalog_context, record_id="serpent-b")
    observation = _observation(
        military_delta_2x=build_military_2x - 2 * military_2x,
        warship_delta=-1,
        priority_point_delta=1,
    )
    fragment = build_ship_transfer_catalog_fragment(
        observation,
        peer_rows=(),
        prior_fleet_records=(first, second),
        **_transfer_fragment_kwargs(synthetic_catalog_context),
    )
    return observation, fragment, military_2x


def test_unknown_build_count_lets_one_group_lose_two_and_build_one(synthetic_catalog_context):
    observation, fragment, military_2x = _one_group_warship_drop(
        synthetic_catalog_context, build_military_2x=30
    )
    (departure,) = fragment.actions
    assert departure.upper_bound == 2
    result = _solve(observation, fragment, combos=(_warship_combo(30),))
    assert result.status == STATUS_EXACT
    (solution,) = result.solutions
    assert [(action.action_id, action.count) for action in solution.actions] == [
        (f"ship_departure:warship:point:{military_2x}", 2)
    ]
    assert [build.count for build in solution.ship_builds] == [1]


@pytest.mark.parametrize("warship_delta", [1, 0, -1])
def test_a_class_departs_unless_its_column_rose(synthetic_catalog_context, warship_delta):
    record, _ = _known_warship_record(synthetic_catalog_context)
    fragment = build_ship_transfer_catalog_fragment(
        _observation(warship_delta=warship_delta, priority_point_delta=1),
        peer_rows=(),
        prior_fleet_records=(record,),
        **_transfer_fragment_kwargs(synthetic_catalog_context),
    )
    is_offered = warship_delta <= 0
    assert bool(_departure_ids(fragment)) is is_offered
    assert fragment.extra_warship_capacity == (1 if is_offered else 0)


def test_a_trade_row_offers_only_its_trade(synthetic_catalog_context):
    record, military_2x = _known_warship_record(synthetic_catalog_context)
    fragment = build_ship_transfer_catalog_fragment(
        _observation(military_delta_2x=-40, warship_delta=0, priority_point_delta=1),
        peer_rows=(_peer_row(3, warship=0, military_2x=40),),
        prior_fleet_records=(record, _class_only_freighter_record()),
        **_transfer_fragment_kwargs(synthetic_catalog_context),
    )
    assert [action.id for action in fragment.actions] == ["trade:warship:with:3:swap:-40"]
    assert (fragment.extra_warship_capacity, fragment.extra_freighter_capacity) == (0, 0)
