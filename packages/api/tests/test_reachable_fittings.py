"""Fittings outside the military window are removed before the CP-SAT model is built."""

import random
from dataclasses import replace
from itertools import product

import pytest
from api.analytics.military_score_inference import reachable_fittings
from api.analytics.military_score_inference.military_score_window import (
    BandMilitaryScoreWindow,
    ExactMilitaryScoreWindow,
    MilitaryScoreWindow,
    OvershootMilitaryScoreWindow,
    military_window_bounds,
)
from api.analytics.military_score_inference.models import (
    CandidateAction,
    InferenceObservation,
    InferenceProblem,
    ShipBuildCombo,
)
from api.analytics.military_score_inference.ranking_heuristics import (
    ship_build_objective_coefficient,
)
from api.analytics.military_score_inference.reachable_fittings import reachable_ship_fittings
from api.analytics.military_score_inference.recorded_arrivals import (
    DonorRecordValues,
    RecordedArrivals,
)
from api.analytics.military_score_inference.solver import solve_inference_problem
from api.concepts.scoreboard_deltas import ScoreboardDeltaSource


def _observation(
    *,
    military_delta_2x: int,
    warship_delta: int = 1,
    freighter_delta: int = 0,
) -> InferenceObservation:
    return InferenceObservation(
        player_id=1,
        turn=10,
        military_delta_2x=military_delta_2x,
        warship_delta=warship_delta,
        freighter_delta=freighter_delta,
        priority_point_delta=0,
        starbases_owned=4,
        is_after_ship_limit=False,
        scoreboard_delta_source=ScoreboardDeltaSource.REPORTED_CHANGE_FIELDS,
    )


def _ship(
    combo_id: str,
    score_delta_2x: int,
    *,
    probability_weight: int = 10,
    upper_bound: int = 1,
    lower_bound: int = 0,
) -> ShipBuildCombo:
    return ShipBuildCombo(
        combo_id=combo_id,
        hull_id=1,
        engine_id=1,
        beam_id=None,
        torp_id=None,
        beam_count=0,
        launcher_count=0,
        labels=(combo_id,),
        score_delta_2x=score_delta_2x,
        warship_delta=1,
        lower_bound=lower_bound,
        upper_bound=upper_bound,
        probability_weight=probability_weight,
    )


def _problem(
    combos: tuple[ShipBuildCombo, ...],
    actions: tuple[CandidateAction, ...] = (),
    *,
    military_delta_2x: int,
    warship_delta: int = 1,
    window: OvershootMilitaryScoreWindow | None = None,
) -> InferenceProblem:
    return InferenceProblem(
        observation=_observation(
            military_delta_2x=military_delta_2x,
            warship_delta=warship_delta,
        ),
        aggregate_actions=actions,
        ship_build_combos=combos,
        military_score_window=window or OvershootMilitaryScoreWindow(cap_2x=380),
    )


def test_one_warship_window_drops_fittings_torpedoes_cannot_save() -> None:
    """The median admit shape: one warship, torpedoes add at most 6,320."""
    torpedoes = CandidateAction(
        id="ship_torps_loaded_6",
        label="Mark 4",
        score_delta_2x=56,
        upper_bound=40,
    )
    heavier = CandidateAction(
        id="ship_torps_loaded_9",
        label="Mark 7",
        score_delta_2x=102,
        upper_bound=40,
    )
    too_small = _ship("q_tanker", 544)
    just_under = _ship("refinery_short", 11_664)
    just_inside = _ship("refinery_full", 11_700)
    chosen = _ship("golem", 17_634)
    already_inside = _ship("golem_heavy", 18_350)
    too_large = _ship("merlin", 29_474)
    # Observed rise 17,998. Overshoot cap 380 starts the window at 18,000.
    problem = _problem(
        (too_small, just_under, just_inside, chosen, already_inside, too_large),
        (torpedoes, heavier),
        military_delta_2x=17_998,
    )

    kept = [combo.combo_id for combo in reachable_ship_fittings(problem, problem.ship_build_combos)]

    assert kept == ["refinery_full", "golem", "golem_heavy"]


def test_freighter_loss_does_not_keep_fittings_outside_the_window() -> None:
    """A freighter loss is one ship per count and adds no military score."""
    freighter_loss = CandidateAction(
        id="ship_departure:freighter:point:0",
        label="Freighter loss",
        score_delta_2x=0,
        freighter_delta=-1,
        upper_bound=2,
    )
    too_small = _ship("q_tanker", 544)
    kept_ship = _ship("golem_heavy", 18_350)
    too_large = _ship("merlin", 29_474)
    problem = _problem(
        (too_small, kept_ship, too_large),
        (freighter_loss,),
        military_delta_2x=17_998,
    )

    kept = [combo.combo_id for combo in reachable_ship_fittings(problem, problem.ship_build_combos)]

    assert kept == ["golem_heavy"]


def test_warship_loss_keeps_the_full_catalog() -> None:
    """A departing warship can subtract military, so the per-ship bound does not apply."""
    warship_loss = CandidateAction(
        id="ship_departure:warship:envelope:0:1000",
        label="Warship loss",
        score_delta_2x=0,
        warship_delta=-1,
        score_delta_2x_min=-1_000,
        score_delta_2x_max=0,
        upper_bound=1,
    )
    ships = (_ship("q_tanker", 544), _ship("golem", 17_634), _ship("merlin", 29_474))
    problem = _problem(ships, (warship_loss,), military_delta_2x=17_998)

    kept = [combo.combo_id for combo in reachable_ship_fittings(problem, problem.ship_build_combos)]

    assert kept == ["q_tanker", "golem", "merlin"]


def test_second_warship_can_carry_a_fitting_that_is_short_alone() -> None:
    cheap = _ship("cheap", 100)
    partner = _ship("partner", 900)
    # Exact window is the default. Two warships must total 1,000.
    problem = InferenceProblem(
        observation=_observation(military_delta_2x=1_000, warship_delta=2),
        aggregate_actions=(),
        ship_build_combos=(cheap, partner),
    )

    kept = [combo.combo_id for combo in reachable_ship_fittings(problem, problem.ship_build_combos)]

    assert kept == ["cheap", "partner"]


def test_zero_score_acquisition_keeps_a_ship_that_needs_no_partner_score() -> None:
    ship = _ship("ship", 1_000, upper_bound=1)
    acquisition = CandidateAction(
        id="acquired:warship:from:16",
        label="Acquired warship",
        score_delta_2x=0,
        warship_delta=1,
        upper_bound=1,
    )
    problem = InferenceProblem(
        observation=_observation(military_delta_2x=1_000, warship_delta=2),
        aggregate_actions=(acquisition,),
        ship_build_combos=(ship,),
    )

    kept = [combo.combo_id for combo in reachable_ship_fittings(problem, problem.ship_build_combos)]

    assert kept == ["ship"]


def test_forced_lower_bound_stays_even_when_the_score_misses_the_window() -> None:
    forced = _ship("forced", 100, lower_bound=1)
    problem = InferenceProblem(
        observation=_observation(military_delta_2x=1_000),
        aggregate_actions=(),
        ship_build_combos=(forced,),
    )

    kept = [combo.combo_id for combo in reachable_ship_fittings(problem, problem.ship_build_combos)]

    assert kept == ["forced"]


def test_dropped_fitting_still_sets_the_ranking_scale() -> None:
    """A heavier fitting outside the window still penalizes the ship that remains.

    The acquisition explains the same military rise with no ship penalty. If the
    dropped fitting's weight were forgotten, the kept ship would tie the
    acquisition at objective 0 and could be returned instead.
    """
    keeper = _ship("keeper", 1_000, probability_weight=10)
    outsider = _ship("outsider", 100, probability_weight=500)
    acquisition = CandidateAction(
        id="acquired:warship:from:16",
        label="Acquired warship",
        score_delta_2x=1_000,
        warship_delta=1,
        upper_bound=1,
    )
    problem = InferenceProblem(
        observation=_observation(military_delta_2x=1_000),
        aggregate_actions=(acquisition,),
        ship_build_combos=(keeper, outsider),
    )
    expected_ship_coefficient = ship_build_objective_coefficient(
        keeper,
        max_combo_weight=500,
        heuristics=problem.ranking_heuristics,
    )

    result = solve_inference_problem(problem)

    assert result.diagnostics["catalogShipFitCount"] == 2
    assert result.diagnostics["reachableShipFitCount"] == 1
    assert result.solutions
    assert result.solutions[0].ship_builds == ()
    assert result.solutions[0].objective_value == 0
    assert expected_ship_coefficient < 0


def _kept_ids(problem: InferenceProblem) -> list[str]:
    return [combo.combo_id for combo in reachable_ship_fittings(problem, problem.ship_build_combos)]


def _arrival(donor_id: int, *, upper_bound: int = 1, **military: object) -> CandidateAction:
    return CandidateAction(
        id=f"acquired:warship:from:{donor_id}",
        label="Acquired warship",
        warship_delta=1,
        counterparty_player_id=donor_id,
        upper_bound=upper_bound,
        **{"score_delta_2x": 0, **military},
    )


def _records(*values: tuple[int, ...]) -> RecordedArrivals:
    return RecordedArrivals(
        records=tuple(
            DonorRecordValues(record_id=f"r{index}", values_2x=record_values)
            for index, record_values in enumerate(values)
        )
    )


def test_a_fitting_in_a_gap_between_reachable_sums_is_dropped() -> None:
    """Loads of 100 reach 1,000 from 700 but step over it from 750."""
    torpedoes = CandidateAction(
        id="ship_torps_loaded_9", label="Mark 7", score_delta_2x=100, upper_bound=40
    )
    problem = _problem(
        (_ship("on_step", 700), _ship("in_gap", 750)),
        (torpedoes,),
        military_delta_2x=1_000,
        window=ExactMilitaryScoreWindow(),
    )

    assert _kept_ids(problem) == ["on_step"]


def test_a_fitting_needs_an_exact_partner_build() -> None:
    """The 100 needs a partner of 900. One of 950 passes it by, so two of the 500 remain."""
    problem = _problem(
        (_ship("cheap", 100), _ship("middle", 500), _ship("costly", 950)),
        military_delta_2x=1_000,
        warship_delta=2,
        window=ExactMilitaryScoreWindow(),
    )
    assert _kept_ids(problem) == ["middle"]

    with_partner = replace(
        problem, ship_build_combos=(*problem.ship_build_combos, _ship("partner", 900))
    )
    assert _kept_ids(with_partner) == ["cheap", "middle", "partner"]


def test_a_fitting_beside_a_recorded_arrival_needs_one_of_its_values() -> None:
    problem = replace(
        _problem(
            (_ship("beside_300", 700), _ship("beside_350", 650), _ship("beside_neither", 680)),
            (_arrival(4, recorded_arrivals=_records((300,), (350, 900))),),
            military_delta_2x=1_000,
            warship_delta=2,
            window=ExactMilitaryScoreWindow(),
        ),
        acquired_warship_cap=1,
    )

    assert _kept_ids(problem) == ["beside_300", "beside_350"]


def test_build_slots_and_the_arrival_cap_limit_the_other_ships() -> None:
    """Three warships from two slots and one arrival: two builds and the arrival."""
    problem = _problem(
        (_ship("half", 400, upper_bound=2), _ship("third", 300, upper_bound=2)),
        (_arrival(4, score_delta_2x=200, upper_bound=2),),
        military_delta_2x=1_000,
        warship_delta=3,
        window=ExactMilitaryScoreWindow(),
    )
    two_slots = replace(problem.observation, starbases_owned=2)
    # 300 + 300 + 400 needs a third slot; 400 + 400 + 200 does not.
    assert _kept_ids(problem) == ["half", "third"]
    assert _kept_ids(replace(problem, observation=two_slots, acquired_warship_cap=1)) == ["half"]
    assert _kept_ids(replace(problem, observation=two_slots, acquired_warship_cap=0)) == []


_WINDOWS: tuple[MilitaryScoreWindow, ...] = (
    ExactMilitaryScoreWindow(),
    BandMilitaryScoreWindow(alpha=4),
    OvershootMilitaryScoreWindow(cap_2x=6),
)


def _random_free_action(rng: random.Random, index: int) -> CandidateAction:
    return CandidateAction(
        id=f"free_{index}",
        label="Free aggregate",
        score_delta_2x=rng.choice((-7, 0, 3, 11, 20)),
        upper_bound=rng.randint(0, 3),
    )


def _random_arrival(rng: random.Random, donor_id: int) -> CandidateAction:
    upper_bound = rng.randint(1, 2)
    match rng.randrange(3):
        case 0:
            return _arrival(donor_id, upper_bound=upper_bound, score_delta_2x=rng.choice((-5, 30)))
        case 1:
            low = rng.randint(0, 20)
            return _arrival(
                donor_id,
                upper_bound=upper_bound,
                score_delta_2x_min=low,
                score_delta_2x_max=low + rng.randint(1, 8),
            )
    values = [tuple(sorted(rng.sample(range(1, 70), rng.randint(1, 2)))) for _ in range(2)]
    return _arrival(donor_id, upper_bound=upper_bound, recorded_arrivals=_records(*values))


def _random_problem(rng: random.Random, *, uneven_builds: bool) -> InferenceProblem:
    """A small row. Uneven builds have bounds and freighters a real catalog does not mix."""
    warship_delta = rng.randint(1, 3)
    starbases_owned = rng.randint(1, 3)
    build_bound = min(warship_delta, starbases_owned)
    builds = tuple(
        _ship(
            f"build_{score}",
            score,
            upper_bound=rng.randint(0, 2) if uneven_builds else build_bound,
            lower_bound=0,
        )
        for score in rng.sample(range(10, 90), rng.randint(2, 6))
    )
    if uneven_builds:
        freighter = replace(
            _ship("freighter", 0, upper_bound=2), warship_delta=0, freighter_delta=1
        )
        forced = replace(builds[0], lower_bound=rng.randint(0, 1), upper_bound=2)
        builds = (forced, *builds[1:], freighter)
    observation = replace(
        _observation(
            military_delta_2x=rng.randint(10, 160),
            warship_delta=warship_delta,
            freighter_delta=rng.randint(0, 1) if uneven_builds else 0,
        ),
        starbases_owned=starbases_owned,
        military_partition_slack_2x=rng.randint(0, 1),
    )
    return InferenceProblem(
        observation=observation,
        aggregate_actions=(
            *(_random_free_action(rng, index) for index in range(rng.randint(0, 2))),
            *(_random_arrival(rng, donor_id) for donor_id in range(rng.randint(0, 2))),
        ),
        ship_build_combos=builds,
        military_score_window=rng.choice(_WINDOWS),
        acquired_warship_cap=rng.choice((None, 0, 1, 2)),
    )


def _builds_in_feasible_answers(problem: InferenceProblem) -> set[str]:
    """Every build some answer uses, from trying all counts of all elements."""
    observation = problem.observation
    lower, upper = military_window_bounds(
        problem.military_score_window,
        rhs=observation.military_delta_2x,
        slack=observation.military_partition_slack_2x,
    ).ends
    actions, builds = problem.aggregate_actions, problem.ship_build_combos
    used: set[str] = set()
    for action_counts in product(*(range(a.lower_bound, a.upper_bound + 1) for a in actions)):
        arrived = sum(
            count
            for action, count in zip(actions, action_counts, strict=True)
            if action.warship_delta
        )
        if problem.acquired_warship_cap is not None and arrived > problem.acquired_warship_cap:
            continue
        action_totals = {0}
        for action, count in zip(actions, action_counts, strict=True):
            action_totals = {
                total + own for total in action_totals for own in _action_totals(action, count)
            }
        for build_counts in product(*(range(b.lower_bound, b.upper_bound + 1) for b in builds)):
            taken = [pair for pair in zip(builds, build_counts, strict=True) if pair[1]]
            if (
                sum(count for _build, count in taken) > observation.starbases_owned
                or arrived + sum(build.warship_delta * count for build, count in taken)
                != observation.warship_delta
                or sum(build.freighter_delta * count for build, count in taken)
                != observation.freighter_delta
            ):
                continue
            built = sum(build.score_delta_2x * count for build, count in taken)
            if any(lower <= total + built <= upper for total in action_totals):
                used.update(build.combo_id for build, _count in taken)
    return used


def _action_totals(action: CandidateAction, count: int) -> set[int]:
    if action.recorded_arrivals is not None:
        records = [record.values_2x for record in action.recorded_arrivals.records]
        totals = {0} if count == 0 else set()
        if count == 1:
            totals = {value for values in records for value in values}
        if count == 2:
            totals = {first + second for first in records[0] for second in records[1]}
        return totals
    if action.score_delta_2x_min is not None:
        return set(range(action.score_delta_2x_min * count, action.score_delta_2x_max * count + 1))
    return {action.score_delta_2x * count}


@pytest.mark.parametrize("sample_size", [1, reachable_fittings._SAMPLE_SIZE])
def test_kept_fittings_are_exactly_those_of_a_feasible_answer(monkeypatch, sample_size) -> None:
    """Brute force over small catalogs whose builds share one bound, as a real row's do."""
    monkeypatch.setattr(reachable_fittings, "_SAMPLE_SIZE", sample_size)
    rng = random.Random(3)
    kept_sizes: set[int] = set()
    for _ in range(600):
        problem = _random_problem(rng, uneven_builds=False)
        kept = _kept_ids(problem)
        assert set(kept) == _builds_in_feasible_answers(problem), problem
        kept_sizes.add(len(kept))
    assert len(kept_sizes) > 3


@pytest.mark.parametrize("sample_size", [1, reachable_fittings._SAMPLE_SIZE])
def test_no_fitting_of_a_feasible_answer_is_dropped(monkeypatch, sample_size) -> None:
    """Brute force with uneven bounds, a forced build and a freighter in the catalog."""
    monkeypatch.setattr(reachable_fittings, "_SAMPLE_SIZE", sample_size)
    rng = random.Random(4)
    for _ in range(400):
        problem = _random_problem(rng, uneven_builds=True)
        assert _builds_in_feasible_answers(problem) <= set(_kept_ids(problem)), problem
