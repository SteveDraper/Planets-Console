"""Solver contract for ship departure, trade, and acquired actions."""

from api.analytics.military_score_inference.models import (
    CandidateAction,
    InferenceObservation,
    InferenceProblem,
    ShipBuildCombo,
)
from api.analytics.military_score_inference.ship_transfer_families import (
    ACQUIRED_SHIP_ACTION_PREFIX,
    SHIP_DEPARTURE_ACTION_PREFIX,
    TRADE_ACTION_PREFIX,
)
from api.analytics.military_score_inference.solver import (
    STATUS_EXACT,
    STATUS_NO_EXACT_SOLUTION,
    solve_inference_problem,
)
from api.concepts.scoreboard_deltas import ScoreboardDeltaSource


def test_solver_exact_ship_departure_uses_prior_fleet_military():
    departure = CandidateAction(
        id=f"{SHIP_DEPARTURE_ACTION_PREFIX}warship:point:40",
        label="Ship departure (warship)",
        score_delta_2x=-40,
        warship_delta=-1,
        prior_warship_usage=1,
        upper_bound=1,
    )
    inverted = ShipBuildCombo(
        combo_id="combo_should_not_be_needed",
        hull_id=24,
        engine_id=1,
        beam_id=1,
        torp_id=None,
        beam_count=2,
        launcher_count=0,
        labels=("Serpent",),
        score_delta_2x=40,
        warship_delta=1,
        upper_bound=0,
    )
    observation = InferenceObservation(
        player_id=8,
        turn=111,
        military_delta_2x=-40,
        warship_delta=-1,
        freighter_delta=0,
        priority_point_delta=1,
        starbases_owned=2,
        is_after_ship_limit=False,
        scoreboard_delta_source=ScoreboardDeltaSource.REPORTED_CHANGE_FIELDS,
    )
    result = solve_inference_problem(
        InferenceProblem(
            observation=observation,
            aggregate_actions=(departure,),
            ship_build_combos=(inverted,),
            prior_warship_departure_cap=1,
            max_solutions=5,
            time_limit_seconds=2.0,
        )
    )
    assert result.status == STATUS_EXACT
    assert result.solutions[0].actions[0].action_id == departure.id
    assert result.solutions[0].ship_builds == ()


def test_solver_trade_class_flip_is_exact():
    trade = CandidateAction(
        id=f"{TRADE_ACTION_PREFIX}with:3",
        label="Trade with player 3",
        score_delta_2x=-40,
        warship_delta=-1,
        freighter_delta=1,
        counterparty_player_id=3,
        prior_warship_usage=1,
        upper_bound=1,
    )
    observation = InferenceObservation(
        player_id=8,
        turn=111,
        military_delta_2x=-40,
        warship_delta=-1,
        freighter_delta=1,
        priority_point_delta=1,
        starbases_owned=2,
        is_after_ship_limit=False,
        scoreboard_delta_source=ScoreboardDeltaSource.REPORTED_CHANGE_FIELDS,
    )
    result = solve_inference_problem(
        InferenceProblem(
            observation=observation,
            aggregate_actions=(trade,),
            prior_warship_departure_cap=1,
            max_solutions=5,
            time_limit_seconds=2.0,
        )
    )
    assert result.status == STATUS_EXACT
    assert result.solutions[0].actions[0].action_id.startswith(TRADE_ACTION_PREFIX)
    assert result.solutions[0].actions[0].counterparty_player_id == 3


def test_solver_acquired_ship_is_not_a_build_combo():
    acquired = CandidateAction(
        id=f"{ACQUIRED_SHIP_ACTION_PREFIX}warship:from:3",
        label="Acquired warship from player 3",
        score_delta_2x=40,
        warship_delta=1,
        counterparty_player_id=3,
        upper_bound=1,
    )
    build = ShipBuildCombo(
        combo_id="combo_build",
        hull_id=24,
        engine_id=1,
        beam_id=1,
        torp_id=None,
        beam_count=2,
        launcher_count=0,
        labels=("Serpent",),
        score_delta_2x=40,
        warship_delta=1,
        upper_bound=0,
    )
    observation = InferenceObservation(
        player_id=8,
        turn=111,
        military_delta_2x=40,
        warship_delta=1,
        freighter_delta=0,
        priority_point_delta=1,
        starbases_owned=2,
        is_after_ship_limit=False,
        scoreboard_delta_source=ScoreboardDeltaSource.REPORTED_CHANGE_FIELDS,
    )
    result = solve_inference_problem(
        InferenceProblem(
            observation=observation,
            aggregate_actions=(acquired,),
            ship_build_combos=(build,),
            max_solutions=5,
            time_limit_seconds=2.0,
        )
    )
    assert result.status == STATUS_EXACT
    assert result.solutions[0].actions[0].action_id.startswith(ACQUIRED_SHIP_ACTION_PREFIX)
    assert result.solutions[0].ship_builds == ()


def test_envelope_military_interval_is_exact():
    departure = CandidateAction(
        id=f"{SHIP_DEPARTURE_ACTION_PREFIX}warship:envelope:20:80",
        label="Ship departure (warship, envelope)",
        score_delta_2x=0,
        warship_delta=-1,
        score_delta_2x_min=-80,
        score_delta_2x_max=-20,
        prior_warship_usage=1,
        upper_bound=1,
    )
    observation = InferenceObservation(
        player_id=8,
        turn=111,
        military_delta_2x=-50,
        warship_delta=-1,
        freighter_delta=0,
        priority_point_delta=1,
        starbases_owned=2,
        is_after_ship_limit=False,
        scoreboard_delta_source=ScoreboardDeltaSource.REPORTED_CHANGE_FIELDS,
    )
    result = solve_inference_problem(
        InferenceProblem(
            observation=observation,
            aggregate_actions=(departure,),
            prior_warship_departure_cap=1,
            max_solutions=5,
            time_limit_seconds=2.0,
        )
    )
    assert result.status == STATUS_EXACT
    assert result.solutions[0].actions[0].action_id == departure.id


def test_idle_dock_pp_equality_requires_ships_built_on_lattice():
    combo = ShipBuildCombo(
        combo_id="combo_one",
        hull_id=24,
        engine_id=1,
        beam_id=1,
        torp_id=None,
        beam_count=2,
        launcher_count=0,
        labels=("Serpent",),
        score_delta_2x=40,
        warship_delta=1,
        build_slot_usage=1,
        upper_bound=2,
    )
    observation = InferenceObservation(
        player_id=8,
        turn=111,
        military_delta_2x=40,
        warship_delta=1,
        freighter_delta=0,
        priority_point_delta=2,
        starbases_owned=2,
        is_after_ship_limit=False,
        scoreboard_delta_source=ScoreboardDeltaSource.REPORTED_CHANGE_FIELDS,
    )
    result = solve_inference_problem(
        InferenceProblem(
            observation=observation,
            aggregate_actions=(),
            ship_build_combos=(combo,),
            enforce_idle_dock_pp_equality=True,
            max_solutions=5,
            time_limit_seconds=2.0,
        )
    )
    assert result.status == STATUS_EXACT
    assert result.solutions[0].ship_builds[0].count == 1


def test_departures_from_two_groups_share_the_prior_fleet_class_cap():
    departures = tuple(
        CandidateAction(
            id=f"{SHIP_DEPARTURE_ACTION_PREFIX}warship:point:{military_2x}",
            label="Ship departure (warship)",
            score_delta_2x=-military_2x,
            warship_delta=-1,
            prior_warship_usage=1,
            upper_bound=1,
        )
        for military_2x in (40, 50)
    )
    observation = InferenceObservation(
        player_id=8,
        turn=111,
        military_delta_2x=-90,
        warship_delta=-2,
        freighter_delta=0,
        priority_point_delta=1,
        starbases_owned=2,
        is_after_ship_limit=False,
        scoreboard_delta_source=ScoreboardDeltaSource.REPORTED_CHANGE_FIELDS,
    )
    for departure_cap, status in ((1, STATUS_NO_EXACT_SOLUTION), (2, STATUS_EXACT)):
        result = solve_inference_problem(
            InferenceProblem(
                observation=observation,
                aggregate_actions=departures,
                prior_warship_departure_cap=departure_cap,
                max_solutions=5,
                time_limit_seconds=2.0,
            )
        )
        assert result.status == status


def test_group_departure_cap_forbids_two_ship_trade_over_single_record_group():
    trade = CandidateAction(
        id=f"{TRADE_ACTION_PREFIX}warship:with:3:point:40",
        label="Trade warship with player 3",
        score_delta_2x=-80,
        warship_delta=-2,
        freighter_delta=2,
        counterparty_player_id=3,
        prior_warship_usage=2,
        prior_group_key="warship:point:40",
        upper_bound=1,
    )
    observation = InferenceObservation(
        player_id=8,
        turn=111,
        military_delta_2x=-80,
        warship_delta=-2,
        freighter_delta=2,
        priority_point_delta=1,
        starbases_owned=2,
        is_after_ship_limit=False,
        scoreboard_delta_source=ScoreboardDeltaSource.REPORTED_CHANGE_FIELDS,
    )
    result = solve_inference_problem(
        InferenceProblem(
            observation=observation,
            aggregate_actions=(trade,),
            prior_warship_departure_cap=2,
            prior_departure_group_caps={"warship:point:40": 1},
            max_solutions=5,
            time_limit_seconds=2.0,
        )
    )
    assert result.status != STATUS_EXACT
    assert result.solutions == ()
