"""The torpedo-free pass: one solve finds the same with it, and a row drops it once it runs out."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

import pytest
from api.analytics.military_score_inference import clipped_solve, policy_ladder_tier_step
from api.analytics.military_score_inference import solver as inference_solver
from api.analytics.military_score_inference.catalog_model import build_catalog_merge_plan
from api.analytics.military_score_inference.inference_cancel import InferenceCancelToken
from api.analytics.military_score_inference.military_score_window import (
    ExactMilitaryScoreWindow,
    MilitaryScoreWindow,
    OvershootMilitaryScoreWindow,
)
from api.analytics.military_score_inference.models import (
    CandidateAction,
    EffortSolveClip,
    InferenceProblem,
    InferenceResult,
    InferenceSolution,
    ProbabilityBucket,
    ShipBuildCombo,
    SolveClip,
    WallSolveClip,
)
from api.analytics.military_score_inference.near_best_structural_search import StructuralSearchMode
from api.analytics.military_score_inference.policy_ladder import solve_with_policy_ladder
from api.analytics.military_score_inference.ranked_solution_buffer import solution_signature
from api.analytics.military_score_inference.search_effort import SearchEffortLevel
from api.analytics.military_score_inference.ship_first_family import classify_ship_first_family
from api.analytics.military_score_inference.ship_first_overshoot import CatalogScoreLookups
from api.analytics.military_score_inference.solver import (
    STATUS_EXACT,
    STATUS_NO_EXACT_SOLUTION,
    STATUS_STOPPED,
    STATUS_TIME_LIMITED,
    solve_inference_problem,
    torpedo_free_problem,
)
from api.analytics.military_score_inference.tier_solve_cache import TierSolve, TierSolveCache
from api.exceptions import InferenceSearchInvariantError
from ortools.sat.python import cp_model

from tests.fixtures.military_score_inference import _observation
from tests.scores_exports_helpers import inference_target_player_id
from tests.scores_ladder_helpers import ladder_session

_OBSERVED_2X = 1000
_LIGHT_TORP = "ship_torps_loaded_1"
_HEAVY_TORP = "ship_torps_loaded_2"
_DEFENSE = "planet_defense_posts_added_total"


def _ship(combo_id: str, score_delta_2x: int, probability_weight: int) -> ShipBuildCombo:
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
        upper_bound=1,
        probability_weight=probability_weight,
    )


def _action(action_id: str, score_delta_2x: int, upper_bound: int) -> CandidateAction:
    return CandidateAction(
        id=action_id, label=action_id, score_delta_2x=score_delta_2x, upper_bound=upper_bound
    )


def _buckets(none_weight: int, active_weight: int) -> tuple[ProbabilityBucket, ...]:
    return (
        ProbabilityBucket("none", 0, 0, none_weight),
        ProbabilityBucket("active", 1, 10, active_weight),
    )


# "full" explains the row alone and "partial" needs defense posts or torpedoes.
# "hollow" explains it only with torpedoes, so the torpedo-free model prunes it.
_FULL = _ship("full", 1000, 60)
_PARTIAL = _ship("partial", 900, 100)
_HOLLOW = _ship("hollow", 700, 90)
_OVER = _ship("over", 1040, 80)


def _problem(
    *ships: ShipBuildCombo,
    window: MilitaryScoreWindow | None = None,
    clip: SolveClip | None = None,
) -> InferenceProblem:
    """A row two torpedo types can explain. An unused light torpedo costs 30 points."""
    return InferenceProblem(
        observation=_observation(military_delta_2x=_OBSERVED_2X),
        aggregate_actions=(
            _action(_LIGHT_TORP, 20, 10),
            _action(_HEAVY_TORP, 50, 6),
            _action(_DEFENSE, 10, 10),
        ),
        ship_build_combos=ships or (_FULL, _PARTIAL, _HOLLOW, _OVER),
        probability_buckets_by_action_id={
            _LIGHT_TORP: _buckets(70, 100),
            _HEAVY_TORP: _buckets(100, 60),
            _DEFENSE: _buckets(100, 50),
        },
        max_solutions=2000,
        solve_clip=clip or EffortSolveClip(max_deterministic_time=100.0),
        military_score_window=window or ExactMilitaryScoreWindow(),
    )


def _ranked(result: InferenceResult) -> list[tuple[int, object]]:
    return sorted(
        (solution.objective_value, solution_signature(solution)) for solution in result.solutions
    )


def _solve_without_pass(
    monkeypatch: pytest.MonkeyPatch,
    problem: InferenceProblem,
    held: tuple[InferenceSolution, ...] = (),
) -> InferenceResult:
    with monkeypatch.context() as patch:
        patch.setattr(inference_solver, "torpedo_free_problem", lambda _problem: None)
        return solve_inference_problem(problem, seed_no_good_solutions=held)


def _patch_solves(
    monkeypatch: pytest.MonkeyPatch,
    second_solve: Callable[[cp_model.CpSolver, cp_model.CpModel], int],
) -> list[int]:
    """Replace the outcome of the second ``Solve()``, the full maximize. Returns each status.

    The solve still runs, without its callback, so the solver has an effort to report.
    """
    statuses: list[int] = []
    real_invoke = clipped_solve.invoke_cp_sat_solve

    def invoke(solver, model, callback=None) -> int:
        if len(statuses) == 1:
            real_invoke(solver, model)
            statuses.append(second_solve(solver, model))
        else:
            statuses.append(real_invoke(solver, model, callback))
        return statuses[-1]

    monkeypatch.setattr(clipped_solve, "invoke_cp_sat_solve", invoke)
    return statuses


@pytest.mark.parametrize("hold_best", [False, True])
@pytest.mark.parametrize(
    "window",
    [ExactMilitaryScoreWindow(), OvershootMilitaryScoreWindow(cap_2x=60)],
    ids=["exact", "overshoot"],
)
def test_pass_keeps_the_same_solutions(
    monkeypatch: pytest.MonkeyPatch,
    window: MilitaryScoreWindow,
    hold_best: bool,
) -> None:
    problem = _problem(window=window)
    held = _solve_without_pass(monkeypatch, problem).solutions[:1] if hold_best else ()

    without_pass = _solve_without_pass(monkeypatch, problem, held)
    with_pass = solve_inference_problem(problem, seed_no_good_solutions=held)

    assert "restrictedEffort" not in without_pass.diagnostics
    assert "restrictedObjective" in with_pass.diagnostics
    assert 1 < len(with_pass.solutions) < problem.max_solutions
    assert with_pass.status == without_pass.status == STATUS_EXACT
    assert _ranked(with_pass) == _ranked(without_pass)
    for key in ("tierMaxObjective", "stopped_reason", "seedNoGoodCount", "seedNoGoodSkippedCount"):
        assert with_pass.diagnostics.get(key) == without_pass.diagnostics.get(key)


def test_pass_keeps_both_ship_first_families() -> None:
    """The band still offers the torpedo top-ups that the stratified hold needs."""
    problem = _problem(window=OvershootMilitaryScoreWindow(cap_2x=60))
    lookups = CatalogScoreLookups(
        actions_by_id={action.id: action for action in problem.aggregate_actions},
        combos_by_id={combo.combo_id: combo for combo in problem.ship_build_combos},
    )

    result = solve_inference_problem(problem)

    assert {
        classify_ship_first_family(solution, problem.observation, lookups)
        for solution in result.solutions
    } == {"mine_overshoot", "ammo_top_up"}


def test_bound_includes_the_penalty_of_an_unused_torpedo_type() -> None:
    """Loading light torpedoes beats leaving them out, so the bound sits below the best."""
    result = solve_inference_problem(_problem(_PARTIAL))

    assert result.diagnostics["restrictedObjective"] == -80
    assert result.diagnostics["tierMaxObjective"] == 0


def test_infeasible_pass_leaves_the_full_maximize_unbounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    problem = _problem(_HOLLOW)
    result = solve_inference_problem(problem)

    assert result.status == STATUS_EXACT
    assert "restrictedObjective" not in result.diagnostics
    assert float(result.diagnostics["restrictedEffort"]) >= 0.0
    assert _ranked(result) == _ranked(_solve_without_pass(monkeypatch, problem))


@pytest.mark.parametrize(
    "search_mode", [StructuralSearchMode.FIRST_HIT_ONLY, StructuralSearchMode.SUCCESSIVE]
)
def test_only_band_enumeration_runs_the_pass(search_mode: StructuralSearchMode) -> None:
    result = solve_inference_problem(_problem(), search_mode=search_mode)

    assert result.status == STATUS_EXACT
    assert "restrictedEffort" not in result.diagnostics


def test_pass_spends_the_allowance_of_the_solve(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clipped_solve, "_solver_effort", lambda _solver: 2.0)

    result = solve_inference_problem(_problem())

    # The pass, the full maximize, and the band enumeration.
    assert result.diagnostics["deterministicTime"] == 6.0
    assert result.diagnostics["restrictedEffort"] == 2.0


@pytest.mark.parametrize(
    "clip",
    [EffortSolveClip(max_deterministic_time=100.0), WallSolveClip(max_time_in_seconds=30.0)],
    ids=["effort", "wall"],
)
def test_limit_in_the_full_maximize_keeps_the_incumbent(
    monkeypatch: pytest.MonkeyPatch, clip: SolveClip
) -> None:
    statuses = _patch_solves(monkeypatch, lambda _solver, _model: cp_model.UNKNOWN)

    result = solve_inference_problem(_problem(clip=clip))

    _assert_incumbent_is_the_one_hit(result)
    assert len(statuses) == 2


def test_pass_that_spends_the_allowance_keeps_its_incumbent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(clipped_solve, "_solver_effort", lambda _solver: 100.0)
    statuses = _patch_solves(monkeypatch, lambda _solver, _model: cp_model.UNKNOWN)

    result = solve_inference_problem(_problem())

    _assert_incumbent_is_the_one_hit(result)
    assert "restrictedRanOut" not in result.diagnostics
    assert len(statuses) == 1


def test_pass_that_runs_out_with_nothing_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clipped_solve, "_solver_effort", lambda _solver: 100.0)
    monkeypatch.setattr(
        clipped_solve,
        "invoke_cp_sat_solve",
        lambda _solver, _model, _callback=None: cp_model.UNKNOWN,
    )

    result = solve_inference_problem(_problem())

    assert result.status == STATUS_TIME_LIMITED
    assert result.solutions == ()
    assert result.diagnostics["restrictedRanOut"] is True


@pytest.mark.parametrize("pass_effort", [0.0, 100.0], ids=["within_the_limit", "at_the_limit"])
def test_pass_that_disproves_every_solution_has_not_run_out(
    monkeypatch: pytest.MonkeyPatch, pass_effort: float
) -> None:
    monkeypatch.setattr(clipped_solve, "_solver_effort", lambda _solver: pass_effort)

    diagnostics = solve_inference_problem(_problem(_HOLLOW)).diagnostics

    assert diagnostics["restrictedEffort"] == pass_effort
    assert "restrictedRanOut" not in diagnostics


def test_skipped_pass_leaves_the_same_solutions() -> None:
    problem = _problem()

    skipped = solve_inference_problem(problem, skip_torpedo_free_pass=True)

    assert "restrictedEffort" not in skipped.diagnostics
    assert _ranked(skipped) == _ranked(solve_inference_problem(problem))


def test_a_row_skips_the_pass_after_one_runs_out(
    monkeypatch: pytest.MonkeyPatch, sample_turn
) -> None:
    session = ladder_session(sample_turn, inference_target_player_id(sample_turn))
    skips: list[bool] = []

    def solve(_problem, *, skip_torpedo_free_pass: bool, **_kwargs) -> InferenceResult:
        skips.append(skip_torpedo_free_pass)
        ran_out = {"restrictedRanOut": True} if len(skips) == 3 else {}
        return InferenceResult(status=STATUS_TIME_LIMITED, solutions=(), diagnostics=ran_out)

    monkeypatch.setattr(policy_ladder_tier_step, "solve_inference_problem", solve)

    def solve_row() -> list[bool]:
        skips.clear()
        solve_with_policy_ladder(
            session.observation, sample_turn, search_effort_level=SearchEffortLevel.BALANCED
        )
        return list(skips)

    first_row = solve_row()
    assert len(first_row) > 4
    assert first_row == [False] * 3 + [True] * (len(first_row) - 3)
    assert solve_row() == first_row, "the next row starts with the pass again"


def _assert_incumbent_is_the_one_hit(result: InferenceResult) -> None:
    assert result.status == STATUS_TIME_LIMITED
    assert result.diagnostics["time_limited"] is True
    assert result.diagnostics["stopped_reason"] == "time_budget"
    assert len(result.solutions) == 1
    assert not any(
        action.action_id in (_LIGHT_TORP, _HEAVY_TORP) for action in result.solutions[0].actions
    )
    objective = result.solutions[0].objective_value
    assert result.diagnostics["restrictedObjective"] == objective
    assert result.diagnostics["tierMaxObjective"] == objective


def test_cancel_in_the_full_maximize_discards_the_incumbent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = InferenceCancelToken()

    def cancel(_solver, _model) -> int:
        token.cancel()
        return cp_model.UNKNOWN

    statuses = _patch_solves(monkeypatch, cancel)
    result = solve_inference_problem(_problem(), cancel_token=token)

    assert result.status == STATUS_STOPPED
    assert result.solutions == ()
    assert len(statuses) == 2


def test_cancel_in_the_pass_stops_before_the_full_maximize(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = InferenceCancelToken()
    statuses: list[int] = []
    real_invoke = clipped_solve.invoke_cp_sat_solve

    def solve_then_cancel(solver, model, _callback=None) -> int:
        statuses.append(real_invoke(solver, model, None))
        token.cancel()
        return statuses[-1]

    monkeypatch.setattr(clipped_solve, "invoke_cp_sat_solve", solve_then_cancel)
    result = solve_inference_problem(_problem(), cancel_token=token)

    assert statuses == [cp_model.OPTIMAL]
    assert result.status == STATUS_STOPPED
    assert result.solutions == ()


@pytest.mark.parametrize("fused_solve", [1, 2], ids=["pass", "full_maximize"])
def test_hang_fuse_in_either_maximize_discards_the_incumbent(
    monkeypatch: pytest.MonkeyPatch, fused_solve: int
) -> None:
    now = 0.0
    solves = 0
    real_invoke = clipped_solve.invoke_cp_sat_solve

    def invoke(solver, model, callback=None) -> int:
        nonlocal now, solves
        solves += 1
        status = real_invoke(solver, model, callback)
        if solves == fused_solve:
            now += 50.0
        return status

    monkeypatch.setattr(clipped_solve.time, "monotonic", lambda: now)
    monkeypatch.setattr(clipped_solve, "invoke_cp_sat_solve", invoke)
    clip = EffortSolveClip(max_deterministic_time=100.0, hang_fuse_remaining=50.0)
    result = solve_inference_problem(_problem(clip=clip))

    assert solves == fused_solve
    assert result.status == STATUS_NO_EXACT_SOLUTION
    assert result.solutions == ()
    assert result.diagnostics["hangFuseHit"] is True
    assert result.diagnostics["stopped_reason"] == "hang_fuse"


def test_infeasible_full_maximize_with_an_incumbent_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_solves(monkeypatch, lambda _solver, _model: cp_model.INFEASIBLE)

    with pytest.raises(InferenceSearchInvariantError):
        solve_inference_problem(_problem())


def test_rejected_full_maximize_discards_the_incumbent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    statuses = _patch_solves(monkeypatch, lambda _solver, _model: cp_model.MODEL_INVALID)

    result = solve_inference_problem(_problem())

    assert statuses == [cp_model.OPTIMAL, cp_model.MODEL_INVALID]
    assert result.status == STATUS_NO_EXACT_SOLUTION
    assert result.solutions == ()
    assert "restrictedObjective" in result.diagnostics
    assert result.diagnostics["stopped_reason"] == "model_invalid"


def test_held_solution_pruned_only_from_the_torpedo_free_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The torpedo-free model cannot produce the held ship, so it needs no cut for it."""
    problem = _problem()
    everything = _solve_without_pass(monkeypatch, problem)
    held = tuple(
        solution
        for solution in everything.solutions
        if solution.ship_builds[0].combo_id == _HOLLOW.combo_id
    )[:1]
    assert held
    restricted = torpedo_free_problem(problem)
    assert restricted is not None
    cache = TierSolveCache(build_catalog_merge_plan(problem.ship_build_combos))
    full_model, full_applied, full_skipped = cache.fresh_model(problem, None, held)
    restricted_model, applied, skipped = cache.fresh_model(restricted, None, held)

    assert _HOLLOW.combo_id in full_model.combo_count_vars
    assert _HOLLOW.combo_id not in restricted_model.combo_count_vars
    assert (full_applied, full_skipped) == (1, 0)
    assert (applied, skipped) == (0, 1)

    result = solve_inference_problem(
        problem, seed_no_good_solutions=held, tier_solve=TierSolve(cache)
    )
    assert result.diagnostics["seedNoGoodCount"] == 1
    assert _ranked(result) == _ranked(_solve_without_pass(monkeypatch, problem, held))


def test_torpedo_free_problem_caps_loads_and_keeps_every_action() -> None:
    problem = _problem()
    capped = torpedo_free_problem(problem)

    assert capped is not None
    assert [(action.id, action.upper_bound) for action in capped.aggregate_actions] == [
        (_LIGHT_TORP, 0),
        (_HEAVY_TORP, 0),
        (_DEFENSE, 10),
    ]
    assert replace(capped, aggregate_actions=problem.aggregate_actions) == problem
    assert torpedo_free_problem(capped) is None


def test_problem_without_torpedo_loads_runs_no_pass() -> None:
    problem = replace(
        _problem(),
        aggregate_actions=(_action(_DEFENSE, 10, 10),),
        probability_buckets_by_action_id={_DEFENSE: _buckets(100, 50)},
    )

    assert torpedo_free_problem(problem) is None
    assert "restrictedEffort" not in solve_inference_problem(problem).diagnostics


def test_torpedo_free_problem_rejects_a_forced_load() -> None:
    problem = _problem()
    forced = replace(problem.aggregate_actions[0], lower_bound=1)

    with pytest.raises(InferenceSearchInvariantError, match=_LIGHT_TORP):
        torpedo_free_problem(
            replace(problem, aggregate_actions=(forced, *problem.aggregate_actions[1:]))
        )
