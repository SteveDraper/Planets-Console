"""Band enumeration and single-hit seeds match the successive near-best walk."""

import pytest
from api.analytics.military_score_inference import clipped_solve
from api.analytics.military_score_inference.actions import (
    ActionCatalog,
    build_inference_problem,
)
from api.analytics.military_score_inference.catalog_model import build_catalog_merge_plan
from api.analytics.military_score_inference.models import (
    CandidateAction,
    EffortSolveClip,
    InferenceObservation,
    InferenceProblem,
    InferenceSolution,
    InferenceSolutionShipBuild,
    ProbabilityBucket,
    ShipBuildCombo,
    WallSolveClip,
)
from api.analytics.military_score_inference.near_best_structural_search import (
    StructuralSearchMode,
    StructuralSearchProgress,
    sparse_assignment_key,
)
from api.analytics.military_score_inference.policy_ladder_tier_step import (
    _solve_catalog,
    _solve_seed_progression,
)
from api.analytics.military_score_inference.ranked_solution_buffer import (
    SolutionSignature,
    admit_ranked_solution,
    solution_signature,
)
from api.analytics.military_score_inference.solver import (
    STATUS_EXACT,
    STATUS_NO_EXACT_SOLUTION,
    STATUS_TIME_LIMITED,
    solve_inference_problem,
)
from api.analytics.military_score_inference.tier_solve_cache import TierSolveCache
from api.concepts.scoreboard_deltas import ScoreboardDeltaSource
from ortools.sat.python import cp_model


def _combo(combo_id: str, *, hull_id: int, score_delta_2x: int) -> ShipBuildCombo:
    return ShipBuildCombo(
        combo_id=combo_id,
        hull_id=hull_id,
        engine_id=1,
        beam_id=None,
        torp_id=None,
        beam_count=0,
        launcher_count=0,
        labels=(combo_id,),
        score_delta_2x=score_delta_2x,
        warship_delta=1,
        upper_bound=1,
        probability_weight=100,
    )


def _observation() -> InferenceObservation:
    return InferenceObservation(
        player_id=1,
        turn=5,
        military_delta_2x=1000,
        warship_delta=1,
        freighter_delta=0,
        priority_point_delta=0,
        starbases_owned=2,
        is_after_ship_limit=False,
        scoreboard_delta_source=ScoreboardDeltaSource.REPORTED_CHANGE_FIELDS,
    )


def _catalog() -> ActionCatalog:
    """One full-score ship, plus a partial ship completed by two equal-score loads."""
    return ActionCatalog(
        aggregate_actions=(
            CandidateAction(id="load_a", label="Load A", score_delta_2x=100, upper_bound=4),
            CandidateAction(id="load_b", label="Load B", score_delta_2x=100, upper_bound=4),
        ),
        ship_build_combos=(
            _combo("full", hull_id=1, score_delta_2x=1000),
            _combo("partial", hull_id=2, score_delta_2x=600),
        ),
        probability_buckets_by_action_id={},
    )


def _ranked(
    solutions: list[InferenceSolution] | tuple[InferenceSolution, ...],
) -> frozenset[tuple[int, SolutionSignature]]:
    return frozenset(
        (solution.objective_value, solution_signature(solution)) for solution in solutions
    )


def _pipeline(*, successive_walk: bool) -> tuple[list[InferenceSolution], int]:
    observation = _observation()
    catalog = _catalog()
    held: list[InferenceSolution] = []
    seen: set[SolutionSignature] = set()

    def admit(solution: InferenceSolution) -> None:
        admit_ranked_solution(held, seen, solution, max_solutions=20)

    seed = InferenceSolution(
        objective_value=0,
        actions=(),
        ship_builds=(InferenceSolutionShipBuild(combo_id="partial", label="partial", count=1),),
    )
    cache = TierSolveCache(build_catalog_merge_plan(catalog.ship_build_combos))
    seed_mode = (
        StructuralSearchMode.SUCCESSIVE if successive_walk else StructuralSearchMode.FIRST_HIT_ONLY
    )
    catalog_mode = (
        StructuralSearchMode.SUCCESSIVE
        if successive_walk
        else StructuralSearchMode.BAND_ENUMERATION
    )
    seed_result, _seed_problem = _solve_seed_progression(
        observation,
        catalog,
        seed,
        max_solutions=20,
        next_solve_clip=lambda: WallSolveClip(max_time_in_seconds=5.0),
        on_solution=admit,
        tier_solve_cache=cache,
        search_mode=seed_mode,
    )
    assert seed_result is not None
    _solve_catalog(
        observation,
        catalog,
        max_solutions=20,
        solve_clip=WallSolveClip(max_time_in_seconds=5.0),
        on_solution=admit,
        tier_solve_cache=cache,
        search_mode=catalog_mode,
    )
    return held, int(seed_result.diagnostics["structural_hit_count"])


def test_seed_first_hit_and_band_enumeration_match_successive_results() -> None:
    """Optimized seed and free search keep the same admitted explanations.

    The successive walk re-solves after every no-good. The optimized path stops
    a seed at its first structural hit and enumerates the free-search band once.
    """
    problem = build_inference_problem(_observation(), _catalog(), max_solutions=20)
    successive = solve_inference_problem(
        problem,
        search_mode=StructuralSearchMode.SUCCESSIVE,
    )
    enumerated = solve_inference_problem(problem)
    assert int(successive.diagnostics["structural_hit_count"]) > 1
    assert _ranked(enumerated.solutions) == _ranked(successive.solutions)
    assert (
        enumerated.diagnostics["structural_hit_count"]
        == successive.diagnostics["structural_hit_count"]
    )
    assert enumerated.diagnostics["stopped_reason"] == successive.diagnostics["stopped_reason"]

    baseline_held, baseline_seed_hits = _pipeline(successive_walk=True)
    optimized_held, optimized_seed_hits = _pipeline(successive_walk=False)
    assert baseline_seed_hits > 1
    assert optimized_seed_hits == 1
    assert _ranked(optimized_held) == _ranked(baseline_held)


@pytest.mark.parametrize(
    "search_mode",
    [StructuralSearchMode.BAND_ENUMERATION, StructuralSearchMode.SUCCESSIVE],
)
def test_band_floor_is_exact_when_the_float_objective_sits_above_the_integer(
    monkeypatch: pytest.MonkeyPatch,
    search_mode: StructuralSearchMode,
) -> None:
    """The best objective is -50 and the lower edge of its band holds a solution.

    CP-SAT's float objective can read -49.99999 for -50. Truncating that would
    raise the edge to -69 and drop the -70 solution.
    """
    exact_objective_value = cp_model.CpSolver.ObjectiveValue
    monkeypatch.setattr(
        cp_model.CpSolver,
        "ObjectiveValue",
        lambda solver: exact_objective_value(solver) + 1e-5,
    )

    def buckets(active_weight: int) -> tuple[ProbabilityBucket, ...]:
        return (
            ProbabilityBucket("none", 0, 0, 100),
            ProbabilityBucket("active", 1, 1, active_weight),
        )

    result = solve_inference_problem(
        InferenceProblem(
            observation=_observation(),
            aggregate_actions=tuple(
                CandidateAction(
                    id=action_id,
                    label=action_id,
                    score_delta_2x=1000,
                    warship_delta=1,
                    upper_bound=1,
                )
                for action_id in ("best", "band_edge", "below_band")
            ),
            probability_buckets_by_action_id={
                "best": buckets(50),
                "band_edge": buckets(30),
                "below_band": buckets(29),
            },
            max_solutions=5,
            near_best_objective_threshold=20,
        ),
        search_mode=search_mode,
    )

    assert result.diagnostics["tierMaxObjective"] == -50
    assert [solution.objective_value for solution in result.solutions] == [-50, -70]
    assert result.diagnostics["stopped_reason"] == "near_best_band_exhausted"


@pytest.mark.parametrize(
    "search_mode",
    [StructuralSearchMode.BAND_ENUMERATION, StructuralSearchMode.FIRST_HIT_ONLY],
)
def test_feasible_hit_at_the_limit_reports_the_limit_as_the_stop_reason(
    monkeypatch: pytest.MonkeyPatch,
    search_mode: StructuralSearchMode,
) -> None:
    """The hit reaches the maximize cap, but the spent allowance is what ended the search."""
    real_invoke = clipped_solve.invoke_cp_sat_solve

    def solve_without_proof(solver, model, callback=None) -> int:
        real_invoke(solver, model, callback)
        return cp_model.FEASIBLE

    monkeypatch.setattr(clipped_solve, "invoke_cp_sat_solve", solve_without_proof)
    monkeypatch.setattr(clipped_solve, "_solver_effort", lambda _solver: 1.0)
    problem = build_inference_problem(
        _observation(),
        _catalog(),
        max_solutions=20,
        solve_clip=EffortSolveClip(max_deterministic_time=1.0),
    )

    result = solve_inference_problem(problem, search_mode=search_mode)

    assert result.status == STATUS_TIME_LIMITED
    assert result.diagnostics["structural_hit_count"] == 1
    assert result.diagnostics["stopped_reason"] == "time_budget"


def test_band_enumeration_stopped_by_the_limit_keeps_the_hits_it_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the proof that the band is complete is missing, so every hit found is held."""
    problem = build_inference_problem(_observation(), _catalog(), max_solutions=20)
    complete = solve_inference_problem(problem)
    real_invoke = clipped_solve.invoke_cp_sat_solve

    def enumerate_without_proof(solver, model, callback=None) -> int:
        status = real_invoke(solver, model, callback)
        return cp_model.FEASIBLE if solver.parameters.enumerate_all_solutions else status

    monkeypatch.setattr(clipped_solve, "invoke_cp_sat_solve", enumerate_without_proof)

    stopped = solve_inference_problem(problem)

    assert len(complete.solutions) > 1
    assert stopped.solutions == complete.solutions
    assert stopped.diagnostics["time_limited"] is True
    assert stopped.diagnostics["stopped_reason"] == "time_budget"


@pytest.mark.parametrize(
    ("search_mode", "hits_before_rejection", "status"),
    [
        (StructuralSearchMode.BAND_ENUMERATION, 0, STATUS_NO_EXACT_SOLUTION),
        (StructuralSearchMode.FIRST_HIT_ONLY, 0, STATUS_NO_EXACT_SOLUTION),
        (StructuralSearchMode.SUCCESSIVE, 1, STATUS_EXACT),
    ],
)
def test_rejected_maximize_reports_the_model_as_the_stop_reason(
    monkeypatch: pytest.MonkeyPatch,
    search_mode: StructuralSearchMode,
    hits_before_rejection: int,
    status: str,
) -> None:
    """A model CP-SAT rejects was not searched. Hits found before it stay held."""
    real_invoke = clipped_solve.invoke_cp_sat_solve
    solves = 0

    def reject_after_hits(solver, model, callback=None) -> int:
        nonlocal solves
        solves += 1
        if solves > hits_before_rejection:
            real_invoke(solver, model)
            return cp_model.MODEL_INVALID
        return real_invoke(solver, model, callback)

    monkeypatch.setattr(clipped_solve, "invoke_cp_sat_solve", reject_after_hits)
    problem = build_inference_problem(_observation(), _catalog(), max_solutions=20)

    result = solve_inference_problem(problem, search_mode=search_mode)

    assert solves == hits_before_rejection + 1
    assert result.status == status
    assert result.diagnostics["structural_hit_count"] == hits_before_rejection
    assert result.diagnostics["stopped_reason"] == "model_invalid"


def test_hang_fuse_fail_closed_drops_hits_and_keeps_effort() -> None:
    """A tripped fuse admits nothing; an open search is left as recorded."""
    fused = StructuralSearchProgress(
        structural_hits=[({"build": 1}, {"combo": 2})],
        stopped_reason="max_solutions",
        time_limited=True,
        hang_fuse_hit=True,
        last_solver_status=4,
        effort_spent=1.5,
        solve_wall_seconds=2.25,
        top_solution_bucket_counts={"build": (1, 0)},
    )
    fused.apply_hang_fuse_fail_closed()
    assert fused.structural_hits == []
    assert fused.top_solution_bucket_counts == {}
    assert fused.time_limited is False
    assert fused.stopped_reason == "hang_fuse"
    assert fused.hang_fuse_hit is True
    assert fused.last_solver_status == 4
    assert fused.effort_spent == 1.5
    assert fused.solve_wall_seconds == 2.25

    open_search = StructuralSearchProgress(
        structural_hits=[({"build": 1}, {})],
        stopped_reason="time_budget",
        time_limited=True,
        top_solution_bucket_counts={"build": (0,)},
    )
    open_search.apply_hang_fuse_fail_closed()
    assert open_search.structural_hits == [({"build": 1}, {})]
    assert open_search.top_solution_bucket_counts == {"build": (0,)}
    assert open_search.time_limited is True
    assert open_search.stopped_reason == "time_budget"


def test_sparse_assignment_key_drops_zeros_in_model_order() -> None:
    """A full scan with explicit zeros matches the positive counts alone.

    The sequences are the model order of ``action_count_vars`` and
    ``combo_count_vars``. Reading every entry is what keeps an omitted zero
    equal to a dense key that stores that zero.
    """
    actions = (("load_a", 0), ("load_b", 4), ("load_c", 0))
    combos = (("full", 0), ("partial", 1), ("other", 0))
    assert sparse_assignment_key(actions, combos) == (
        (("load_b", 4),),
        (("partial", 1),),
    )
    assert sparse_assignment_key(actions, combos) == sparse_assignment_key(
        (("load_b", 4),),
        (("partial", 1),),
    )


def test_sparse_assignment_key_distinguishes_positive_counts() -> None:
    shared_actions = (("load_a", 32),)
    assert sparse_assignment_key(shared_actions, (("partial", 1),)) != sparse_assignment_key(
        shared_actions,
        (("partial", 1), ("other", 1)),
    )
    assert sparse_assignment_key((("load_a", 32),), (("partial", 1),)) != sparse_assignment_key(
        (("load_a", 35),),
        (("partial", 1),),
    )


def test_sparse_assignment_key_treats_a_skipped_id_as_zero() -> None:
    """An id left out of the scan collapses into the assignment where it is zero.

    ``sparse_assignment_key`` cannot tell a skipped variable from a zero count.
    Callers have to pass every id from ``action_count_vars`` and
    ``combo_count_vars``.
    """
    visited = sparse_assignment_key((("load_a", 0),), (("partial", 1), ("other", 0)))
    skipped = sparse_assignment_key((("load_a", 0),), (("partial", 1),))
    assert visited == skipped
    differs = sparse_assignment_key((("load_a", 0),), (("partial", 1), ("other", 2)))
    assert visited != differs
