"""No-good cuts exclude exactly the held assignments and share their indicators."""

from __future__ import annotations

import itertools
import random
from dataclasses import dataclass

import pytest
from api.analytics.military_score_inference.catalog_model import (
    BuiltModel,
    MergedComboCatalog,
    clone_built_model,
)
from api.analytics.military_score_inference.near_best_structural_search import add_no_good_cut
from ortools.sat.python import cp_model

Assignment = tuple[int, ...]


@dataclass(frozen=True)
class _SmallModel:
    """A knapsack over a few count variables, small enough to enumerate by hand."""

    built: BuiltModel
    upper_bounds: Assignment
    weights: Assignment
    capacity: int

    def feasible_assignments(self) -> set[Assignment]:
        return {
            counts
            for counts in itertools.product(*(range(bound + 1) for bound in self.upper_bounds))
            if sum(weight * count for weight, count in zip(self.weights, counts, strict=True))
            <= self.capacity
        }


def _small_model(
    action_bounds: Assignment, combo_bounds: Assignment, weights: Assignment, capacity: int
) -> _SmallModel:
    model = cp_model.CpModel()
    action_count_vars = {
        f"action_{index}": model.new_int_var(0, bound, f"action_{index}")
        for index, bound in enumerate(action_bounds)
    }
    combo_count_vars = {
        f"combo_{index}": model.new_int_var(0, bound, f"combo_{index}")
        for index, bound in enumerate(combo_bounds)
    }
    count_vars = [*action_count_vars.values(), *combo_count_vars.values()]
    model.add(
        sum(weight * var for weight, var in zip(weights, count_vars, strict=True)) <= capacity
    )
    return _SmallModel(
        built=BuiltModel(
            model=model,
            action_count_vars=action_count_vars,
            combo_count_vars=combo_count_vars,
            objective_var=model.new_constant(0),
            merged_combo_catalog=MergedComboCatalog(combos=(), members_by_merged_id={}),
            diversity_caps_applied=(),
        ),
        upper_bounds=(*action_bounds, *combo_bounds),
        weights=weights,
        capacity=capacity,
    )


def _random_small_model(rng: random.Random) -> _SmallModel:
    action_bounds = tuple(rng.randint(0, 3) for _ in range(rng.randint(1, 3)))
    combo_bounds = tuple(rng.randint(0, 3) for _ in range(rng.randint(1, 3)))
    weights = tuple(rng.randint(1, 4) for _ in (*action_bounds, *combo_bounds))
    return _small_model(action_bounds, combo_bounds, weights, capacity=rng.randint(3, 14))


def _cut(built: BuiltModel, assignment: Assignment) -> None:
    action_count = len(built.action_count_vars)
    add_no_good_cut(
        built,
        dict(zip(built.action_count_vars, assignment[:action_count], strict=True)),
        dict(zip(built.combo_count_vars, assignment[action_count:], strict=True)),
    )


class _CollectAssignments(cp_model.CpSolverSolutionCallback):
    def __init__(self, count_vars: list[cp_model.IntVar]) -> None:
        super().__init__()
        self._count_vars = count_vars
        self.assignments: list[Assignment] = []

    def on_solution_callback(self) -> None:
        self.assignments.append(tuple(self.value(var) for var in self._count_vars))


def _solved_assignments(built: BuiltModel) -> list[Assignment]:
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.enumerate_all_solutions = True
    collector = _CollectAssignments(
        [*built.action_count_vars.values(), *built.combo_count_vars.values()]
    )
    status = solver.solve(built.model, collector)
    assert status in (cp_model.OPTIMAL, cp_model.INFEASIBLE)
    return sorted(collector.assignments)


@pytest.mark.parametrize("seed", range(60))
def test_cuts_exclude_only_the_cut_assignments_before_and_after_a_clone(seed: int) -> None:
    rng = random.Random(seed)
    small = _random_small_model(rng)

    def random_cuts() -> set[Assignment]:
        return {
            tuple(rng.randint(0, bound) for bound in small.upper_bounds)
            for _ in range(rng.randint(1, 4))
        }

    shared_cuts, original_cuts, clone_cuts = random_cuts(), random_cuts(), random_cuts()
    for assignment in shared_cuts:
        _cut(small.built, assignment)
    clone = clone_built_model(small.built)
    for assignment in original_cuts:
        _cut(small.built, assignment)
    for assignment in clone_cuts:
        _cut(clone, assignment)

    feasible = small.feasible_assignments()
    assert _solved_assignments(small.built) == sorted(feasible - shared_cuts - original_cuts)
    assert _solved_assignments(clone) == sorted(feasible - shared_cuts - clone_cuts)


def test_cuts_share_one_indicator_per_count_and_value() -> None:
    built = _small_model((2, 2), (2,), weights=(1, 1, 1), capacity=6).built
    variables_before = len(built.model.proto.variables)

    _cut(built, (0, 0, 1))
    assert len(built.model.proto.variables) == variables_before + 3

    # Only the third count takes a value no earlier cut has used.
    _cut(built, (0, 0, 2))
    assert len(built.model.proto.variables) == variables_before + 4


def test_a_clone_reuses_the_indicators_it_was_copied_with() -> None:
    built = _small_model((2, 2), (2,), weights=(1, 1, 1), capacity=6).built
    _cut(built, (0, 0, 1))
    clone = clone_built_model(built)
    variables_before = len(clone.model.proto.variables)

    _cut(clone, (0, 0, 2))
    assert len(clone.model.proto.variables) == variables_before + 1
    assert len(built.model.proto.variables) == variables_before

    # The clone's new indicator does not exist on the original, which adds its own.
    _cut(built, (0, 0, 2))
    assert len(built.model.proto.variables) == variables_before + 1
