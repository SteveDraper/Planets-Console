"""Near-best structural search: objective banding and held seed no-goods.

Owns the CP-SAT search that collects distinct merged signatures within the
near-best objective band, plus no-good cuts for prior-tier held solutions so
search discovers new structures instead of rediscovering held ones.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import TYPE_CHECKING, Protocol

from ortools.sat.python import cp_model

from api.analytics.military_score_inference.catalog_model import BuiltModel, clone_built_model
from api.analytics.military_score_inference.models import (
    InferenceProblem,
    InferenceSolution,
    ShipBuildCombo,
    SolveClip,
    effective_solve_clip,
)
from api.compute.sat_gil_overlap import invoke_cp_sat_solve
from api.exceptions import InferenceSearchInvariantError

if TYPE_CHECKING:
    from api.analytics.military_score_inference.inference_cancel import InferenceCancelToken

_SUCCESS_STATUSES = (cp_model.OPTIMAL, cp_model.FEASIBLE)


class SupportsMergedComboCatalog(Protocol):
    """Merged score-equivalent combo view used by CP-SAT count variables."""

    combos: tuple[ShipBuildCombo, ...]
    members_by_merged_id: dict[str, tuple[ShipBuildCombo, ...]]


@dataclass(frozen=True)
class NearBestStructuralSearchOutcome:
    """Result of one near-best structural collection pass."""

    structural_hits: list[tuple[dict[str, int], dict[str, int]]]
    last_solver_status: int
    stopped_reason: str
    time_limited: bool
    tier_max_objective: int | None
    near_best_threshold: int
    top_solution_bucket_counts: dict[str, tuple[int, ...]]
    hang_fuse_hit: bool = False
    deterministic_time: float = 0.0
    # Sum of ``invoke_cp_sat_solve`` wall only -- hang-fuse / row charge clock.
    solve_wall_seconds: float = 0.0
    # Best objective of the restricted model, when its maximize found one.
    restricted_objective: int | None = None
    # Share of ``deterministic_time`` the restricted maximize spent; ``None`` when none ran.
    restricted_effort: float | None = None


@dataclass(frozen=True)
class ObjectiveIncumbent:
    """Assignment one maximize found, with its exact ranking objective.

    The counts cover every aggregate action and every merged combo, zeros included.
    """

    objective: int
    action_counts: dict[str, int]
    combo_counts: dict[str, int]


@dataclass
class StructuralSearchProgress:
    """Hits, stop, and effort shared by maximization and band enumeration."""

    structural_hits: list[tuple[dict[str, int], dict[str, int]]] = field(default_factory=list)
    stopped_reason: str = "exhausted"
    time_limited: bool = False
    hang_fuse_hit: bool = False
    last_solver_status: int = cp_model.UNKNOWN
    effort_spent: float = 0.0
    solve_wall_seconds: float = 0.0
    top_solution_bucket_counts: dict[str, tuple[int, ...]] = field(default_factory=dict)

    def apply_hang_fuse_fail_closed(self) -> None:
        """A hang fuse admits nothing found during this search."""
        if not self.hang_fuse_hit:
            return
        self.structural_hits = []
        self.top_solution_bucket_counts = {}
        self.time_limited = False
        self.stopped_reason = "hang_fuse"


def configured_sat_search_workers() -> int:
    """Return CP-SAT ``num_workers`` for one ``Solve()`` call.

    Default is **1**: multi-worker CP-SAT portfolios (LNS) routinely overshoot
    short stream tier search-effort budgets. Parallelism for cold
    ensure / streams belongs on the orchestrator thread pool across per-player
    DAG nodes, not inside one solve. Override with
    ``MILITARY_SCORE_INFERENCE_NUM_SEARCH_WORKERS`` for experiments / batch jobs.

    Callers must set only ``parameters.num_workers``. Also setting the deprecated
    ``num_search_workers`` to a non-zero value makes OR-Tools return
    ``MODEL_INVALID``.
    """
    raw = os.environ.get("MILITARY_SCORE_INFERENCE_NUM_SEARCH_WORKERS")
    if raw is not None:
        return max(1, int(raw))
    return 1


def add_no_good_cut(
    model: cp_model.CpModel,
    action_count_vars: dict[str, cp_model.IntVar],
    combo_count_vars: dict[str, cp_model.IntVar],
    action_counts: dict[str, int],
    combo_counts: dict[str, int],
    cut_index: int,
) -> None:
    differs: list[cp_model.IntVar] = []
    for action_id, previous_count in action_counts.items():
        differs_from_previous = model.new_bool_var(f"diff_{cut_index}_{action_id}")
        model.add(action_count_vars[action_id] != previous_count).only_enforce_if(
            differs_from_previous
        )
        model.add(action_count_vars[action_id] == previous_count).only_enforce_if(
            differs_from_previous.Not()
        )
        differs.append(differs_from_previous)
    for combo_id, previous_count in combo_counts.items():
        differs_from_previous = model.new_bool_var(f"diff_{cut_index}_{combo_id}")
        model.add(combo_count_vars[combo_id] != previous_count).only_enforce_if(
            differs_from_previous
        )
        model.add(combo_count_vars[combo_id] == previous_count).only_enforce_if(
            differs_from_previous.Not()
        )
        differs.append(differs_from_previous)
    model.add_at_least_one(differs)


def member_combo_id_to_merged_id(
    merged_combo_catalog: SupportsMergedComboCatalog,
) -> dict[str, str]:
    """Map each member combo id, and each merged id, to its merged variable id."""
    mapping: dict[str, str] = {}
    for merged_id, members in merged_combo_catalog.members_by_merged_id.items():
        mapping[merged_id] = merged_id
        for member in members:
            mapping[member.combo_id] = merged_id
    return mapping


def merged_assignment_from_solution(
    solution: InferenceSolution,
    *,
    problem: InferenceProblem,
    merged_combo_catalog: SupportsMergedComboCatalog,
    member_to_merged: dict[str, str] | None = None,
) -> tuple[dict[str, int], dict[str, int]] | None:
    """Map a held (possibly labeled) solution onto current CP-SAT count vars.

    Returns full action/combo count vectors including zeros, or ``None`` when the
    solution cannot be expressed in this catalog (unknown combo or aggregate).
    ``member_to_merged`` is the catalog map; pass one built for the whole held set.
    """
    if member_to_merged is None:
        member_to_merged = member_combo_id_to_merged_id(merged_combo_catalog)
    action_ids = {action.id for action in problem.aggregate_actions}
    action_counts = {action.id: 0 for action in problem.aggregate_actions}
    for action in solution.actions:
        if action.count == 0:
            continue
        if action.action_id not in action_ids:
            return None
        action_counts[action.action_id] = action.count

    combo_counts = {combo.combo_id: 0 for combo in merged_combo_catalog.combos}
    for ship_build in solution.ship_builds:
        if ship_build.count == 0:
            continue
        merged_id = member_to_merged.get(ship_build.combo_id)
        if merged_id is None or merged_id not in combo_counts:
            return None
        combo_counts[merged_id] += ship_build.count
    return action_counts, combo_counts


def seed_no_good_cuts_for_held_solutions(
    model: cp_model.CpModel,
    *,
    problem: InferenceProblem,
    merged_combo_catalog: SupportsMergedComboCatalog,
    action_count_vars: dict[str, cp_model.IntVar],
    combo_count_vars: dict[str, cp_model.IntVar],
    seed_solutions: Sequence[InferenceSolution],
) -> tuple[int, int]:
    """Add no-goods for prior-tier held solutions. Returns (applied, skipped)."""
    applied = 0
    skipped = 0
    seen_assignments: set[tuple[tuple[str, int], ...]] = set()
    member_to_merged = member_combo_id_to_merged_id(merged_combo_catalog)
    for seed in seed_solutions:
        mapped = merged_assignment_from_solution(
            seed,
            problem=problem,
            merged_combo_catalog=merged_combo_catalog,
            member_to_merged=member_to_merged,
        )
        if mapped is None:
            skipped += 1
            continue
        action_counts, combo_counts = mapped
        assignment_key = tuple(sorted(action_counts.items()) + sorted(combo_counts.items()))
        if assignment_key in seen_assignments:
            continue
        seen_assignments.add(assignment_key)
        add_no_good_cut(
            model,
            action_count_vars,
            combo_count_vars,
            action_counts,
            combo_counts,
            cut_index=-(applied + 1),
        )
        applied += 1
    return applied, skipped


def _read_action_counts(
    problem: InferenceProblem,
    action_count_vars: dict[str, cp_model.IntVar],
    solver: cp_model.CpSolver,
) -> dict[str, int]:
    return {
        action.id: solver.value(action_count_vars[action.id])
        for action in problem.aggregate_actions
    }


def _read_combo_counts(
    merged_combo_catalog: SupportsMergedComboCatalog,
    combo_count_vars: dict[str, cp_model.IntVar],
    solver: cp_model.CpSolver,
) -> dict[str, int]:
    return {
        combo.combo_id: solver.value(combo_count_vars[combo.combo_id])
        for combo in merged_combo_catalog.combos
    }


def _ranking_bin_indicators_by_action_id(
    problem: InferenceProblem,
    action_counts: dict[str, int],
) -> dict[str, tuple[int, ...]]:
    from api.analytics.military_score_inference.ranking_heuristics import (
        active_ranking_bin_indicators,
    )

    return {
        action_id: active_ranking_bin_indicators(action_counts.get(action_id, 0), buckets)
        for action_id, buckets in problem.probability_buckets_by_action_id.items()
    }


class _StopSearchOnCancel(cp_model.CpSolverSolutionCallback):
    def __init__(self, cancel_token: InferenceCancelToken) -> None:
        super().__init__()
        self._cancel_token = cancel_token

    def on_solution_callback(self) -> None:
        if self._cancel_token.is_cancelled():
            self.StopSearch()


# Actions, then combos. Each side is the positive ``(id, count)`` pairs in model order.
SparseAssignmentKey = tuple[tuple[tuple[str, int], ...], tuple[tuple[str, int], ...]]


def sparse_assignment_key(
    action_counts_in_model_order: Iterable[tuple[str, int]],
    combo_counts_in_model_order: Iterable[tuple[str, int]],
) -> SparseAssignmentKey:
    """Seen-set identity of one assignment, with zero counts omitted.

    Both sequences must list every variable exactly once, in model order:
    ``problem.aggregate_actions`` for actions and ``merged_combo_catalog.combos``
    for combos. Those are the orders of ``action_count_vars`` and
    ``combo_count_vars``. Building the scan list once from those dicts, and
    reading every entry, keeps this key equal to a dense ``(id, count)`` tuple
    that includes the zeros.

    A count of zero is omitted. An id left out of a sequence is stored the same
    way as a zero, so two assignments that differ only on a skipped id share a
    key.
    """
    return (
        tuple((name, count) for name, count in action_counts_in_model_order if count != 0),
        tuple((name, count) for name, count in combo_counts_in_model_order if count != 0),
    )


class _ObjectiveBandCollector(cp_model.CpSolverSolutionCallback):
    """Keep the best ``hit_cap`` assignments seen while enumerating the band.

    Proto indexes are snapshotted from ``action_count_vars`` and
    ``combo_count_vars`` at construction, in ``problem.aggregate_actions`` order
    and ``merged_combo_catalog.combos`` order. Each callback reads every
    snapshotted index via ``SolutionIntegerValue`` and dedups with
    ``sparse_assignment_key``.
    """

    def __init__(
        self,
        problem: InferenceProblem,
        merged_combo_catalog: SupportsMergedComboCatalog,
        action_count_vars: dict[str, cp_model.IntVar],
        combo_count_vars: dict[str, cp_model.IntVar],
        objective_var: cp_model.IntVar,
        *,
        incumbent: ObjectiveIncumbent,
        hit_cap: int,
        cancel_token: InferenceCancelToken | None,
    ) -> None:
        super().__init__()
        self._action_reads = tuple(
            (action.id, action_count_vars[action.id].index) for action in problem.aggregate_actions
        )
        self._combo_reads = tuple(
            (combo.combo_id, combo_count_vars[combo.combo_id].index)
            for combo in merged_combo_catalog.combos
        )
        self._objective_index = objective_var.index
        self._hit_cap = hit_cap
        self._cancel_token = cancel_token
        self.cancelled = False
        self.found = 1
        self._seen = {
            sparse_assignment_key(
                ((name, incumbent.action_counts[name]) for name, _index in self._action_reads),
                ((name, incumbent.combo_counts[name]) for name, _index in self._combo_reads),
            )
        }
        self.best: list[tuple[int, dict[str, int], dict[str, int]]] = [
            (incumbent.objective, incumbent.action_counts, incumbent.combo_counts)
        ]

    def _read_counts(self, reads: tuple[tuple[str, int], ...]) -> Iterable[tuple[str, int]]:
        for name, index in reads:
            yield name, int(self.SolutionIntegerValue(index))

    def on_solution_callback(self) -> None:
        if self._cancel_token is not None and self._cancel_token.is_cancelled():
            self.cancelled = True
            self.StopSearch()
            return
        key = sparse_assignment_key(
            self._read_counts(self._action_reads),
            self._read_counts(self._combo_reads),
        )
        if key in self._seen:
            return
        self._seen.add(key)
        self.found += 1
        objective = int(self.SolutionIntegerValue(self._objective_index))
        if len(self.best) >= self._hit_cap and objective <= self.best[-1][0]:
            return
        action_pairs, combo_pairs = key
        self.best.append((objective, dict(action_pairs), dict(combo_pairs)))
        self.best.sort(key=lambda item: item[0], reverse=True)
        if len(self.best) > self._hit_cap:
            self.best.pop()


def _solver_effort(solver: cp_model.CpSolver) -> float:
    try:
        return max(0.0, float(solver.deterministic_time))
    except RuntimeError, TypeError, ValueError:
        return 0.0


@dataclass(frozen=True)
class _SearchClock:
    """Clip and monotonic start that budget each ``Solve()``."""

    base_clip: SolveClip
    started_at: float

    def elapsed_seconds(self) -> float:
        return time.monotonic() - self.started_at


def _run_budgeted_solve(
    model: cp_model.CpModel,
    progress: StructuralSearchProgress,
    clock: _SearchClock,
    callback: cp_model.CpSolverSolutionCallback | None,
    *,
    enumerate_all_solutions: bool = False,
) -> cp_model.CpSolver | None:
    """Run one ``Solve()`` on the remaining allowance and charge it to ``progress``.

    Returns ``None``, with the stop recorded, when no allowance is left to solve.
    """
    advance = clock.base_clip.next_solve(
        effort_spent=progress.effort_spent,
        elapsed_seconds=clock.elapsed_seconds(),
        solve_wall_seconds=progress.solve_wall_seconds,
    )
    if advance.hang_fuse:
        progress.hang_fuse_hit = True
        return None
    if advance.clip is None:
        progress.stopped_reason = "time_budget"
        progress.time_limited = True
        return None

    solver = cp_model.CpSolver()
    advance.clip.apply_to_solver(solver)
    # Set only ``num_workers``. Setting both ``num_workers`` and the deprecated
    # ``num_search_workers`` to non-zero values makes OR-Tools return
    # MODEL_INVALID on this model (empty search; fleet warships stay "?").
    solver.parameters.num_workers = configured_sat_search_workers()
    solver.parameters.enumerate_all_solutions = enumerate_all_solutions
    wall_before = time.monotonic()
    progress.last_solver_status = invoke_cp_sat_solve(solver, model, callback)
    progress.solve_wall_seconds += time.monotonic() - wall_before
    progress.effort_spent += _solver_effort(solver)
    return solver


def _enumerate_objective_band(
    problem: InferenceProblem,
    built: BuiltModel,
    progress: StructuralSearchProgress,
    clock: _SearchClock,
    incumbent: ObjectiveIncumbent,
    *,
    hit_cap: int,
    cancel_token: InferenceCancelToken | None,
) -> None:
    """Enumerate ``[Z*-T, Z*]`` once and keep the best ``hit_cap`` signatures.

    The caller has already recorded ``incumbent`` as the one hit and posted the
    band plus a no-good for it. Clearing the objective makes the follow-up a
    satisfiability enumeration of the remaining band. Stop, effort, and hits
    are recorded on ``progress``.
    """
    built.model.clear_objective()
    collector = _ObjectiveBandCollector(
        problem,
        built.merged_combo_catalog,
        built.action_count_vars,
        built.combo_count_vars,
        built.objective_var,
        incumbent=incumbent,
        hit_cap=hit_cap,
        cancel_token=cancel_token,
    )
    solver = _run_budgeted_solve(
        built.model, progress, clock, collector, enumerate_all_solutions=True
    )
    if solver is None:
        return
    status = progress.last_solver_status
    hits = [(actions, combos) for _objective, actions, combos in collector.best]
    progress.structural_hits = hits
    progress.top_solution_bucket_counts = _ranking_bin_indicators_by_action_id(problem, hits[0][0])

    if collector.cancelled or (cancel_token is not None and cancel_token.is_cancelled()):
        progress.stopped_reason = "cancelled"
        progress.time_limited = False
        return

    decision = clock.base_clip.after_solve(
        solver_status=status,
        effort_spent=progress.effort_spent,
        solve_wall_seconds=progress.solve_wall_seconds,
        elapsed_seconds=clock.elapsed_seconds(),
        has_structural_hits=True,
    )
    if decision.hang_fuse:
        progress.hang_fuse_hit = True
        return
    # OPTIMAL/INFEASIBLE means the band was fully enumerated. A clip that also
    # happens to be numerically spent does not discard that completed set.
    if status not in (cp_model.OPTIMAL, cp_model.INFEASIBLE):
        progress.stopped_reason = "time_budget"
        progress.time_limited = True
        return
    progress.stopped_reason = (
        "max_solutions" if collector.found > hit_cap else "near_best_band_exhausted"
    )
    progress.time_limited = False


def _maximize_once(
    problem: InferenceProblem,
    built: BuiltModel,
    progress: StructuralSearchProgress,
    clock: _SearchClock,
    *,
    has_prior_hit: bool,
    cancel_token: InferenceCancelToken | None,
) -> ObjectiveIncumbent | None:
    """Maximize ``built`` once. Returns ``None``, with the stop recorded, on no hit.

    A cancel or hang fuse that trips during the solve discards what it found.
    An assignment found as the allowance ran out is returned, and ``progress``
    is marked time-limited. ``has_prior_hit`` says the search already holds a
    solution, so an UNKNOWN status means the allowance ran out.
    """
    if cancel_token is not None and cancel_token.is_cancelled():
        progress.stopped_reason = "cancelled"
        return None
    callback = _StopSearchOnCancel(cancel_token) if cancel_token is not None else None
    solver = _run_budgeted_solve(built.model, progress, clock, callback)
    if solver is None:
        return None
    if cancel_token is not None and cancel_token.is_cancelled():
        progress.stopped_reason = "cancelled"
        return None

    decision = clock.base_clip.after_solve(
        solver_status=progress.last_solver_status,
        effort_spent=progress.effort_spent,
        solve_wall_seconds=progress.solve_wall_seconds,
        elapsed_seconds=clock.elapsed_seconds(),
        has_structural_hits=has_prior_hit,
    )
    if decision.hang_fuse:
        progress.hang_fuse_hit = True
        return None
    if decision.time_limited:
        progress.time_limited = True
        progress.stopped_reason = "time_budget"
    if progress.last_solver_status not in _SUCCESS_STATUSES:
        if progress.time_limited:
            return None
        if progress.last_solver_status == cp_model.MODEL_INVALID:
            progress.stopped_reason = "model_invalid"
        elif has_prior_hit:
            progress.stopped_reason = "near_best_band_exhausted"
        else:
            progress.stopped_reason = "infeasible"
        return None

    return ObjectiveIncumbent(
        objective=solver.value(built.objective_var),
        action_counts=_read_action_counts(problem, built.action_count_vars, solver),
        combo_counts=_read_combo_counts(built.merged_combo_catalog, built.combo_count_vars, solver),
    )


def _maximize_restricted(
    problem: InferenceProblem,
    restricted: BuiltModel,
    built: BuiltModel,
    progress: StructuralSearchProgress,
    clock: _SearchClock,
    *,
    cancel_token: InferenceCancelToken | None,
) -> ObjectiveIncumbent | None:
    """Maximize ``restricted`` and return its best as an assignment of ``built``.

    A combo that only ``built`` offers has count 0.
    """
    found = _maximize_once(
        problem, restricted, progress, clock, has_prior_hit=False, cancel_token=cancel_token
    )
    if found is None:
        return None
    return replace(
        found,
        combo_counts=dict.fromkeys(built.combo_count_vars, 0) | found.combo_counts,
    )


def _maximize_from_incumbent(
    problem: InferenceProblem,
    built: BuiltModel,
    progress: StructuralSearchProgress,
    clock: _SearchClock,
    incumbent: ObjectiveIncumbent,
    *,
    cancel_token: InferenceCancelToken | None,
) -> ObjectiveIncumbent | None:
    """Maximize ``built`` among objectives no worse than ``incumbent``.

    The bound is posted on a clone, so ``built`` still offers the whole near-best
    band. When the allowance runs out before a hit, ``incumbent`` is the hit.
    A cancel or hang fuse discards it, and so does a model that CP-SAT rejects.
    """
    bounded = clone_built_model(built)
    bounded.model.add(bounded.objective_var >= incumbent.objective)
    found = _maximize_once(
        problem, bounded, progress, clock, has_prior_hit=True, cancel_token=cancel_token
    )
    if found is not None:
        return found
    if progress.hang_fuse_hit or progress.stopped_reason == "cancelled":
        return None
    if progress.last_solver_status == cp_model.INFEASIBLE:
        raise InferenceSearchInvariantError(
            f"No solution reaches objective {incumbent.objective}, "
            "which the restricted model of the same problem attains."
        )
    return incumbent if progress.time_limited else None


def _maximize_structural_hits(
    problem: InferenceProblem,
    built: BuiltModel,
    progress: StructuralSearchProgress,
    clock: _SearchClock,
    *,
    incumbent: ObjectiveIncumbent | None,
    search_cap: int,
    cancel_token: InferenceCancelToken | None,
) -> ObjectiveIncumbent | None:
    """Maximize until ``search_cap`` hits. Returns the first and best hit, if any.

    ``incumbent`` is a known assignment of ``built`` that bounds the first
    maximize only.
    """
    best: ObjectiveIncumbent | None = None
    while len(progress.structural_hits) < search_cap:
        if best is None and incumbent is not None:
            found = _maximize_from_incumbent(
                problem, built, progress, clock, incumbent, cancel_token=cancel_token
            )
        else:
            found = _maximize_once(
                problem,
                built,
                progress,
                clock,
                has_prior_hit=best is not None,
                cancel_token=cancel_token,
            )
        if found is None:
            break
        progress.structural_hits.append((found.action_counts, found.combo_counts))
        progress.top_solution_bucket_counts = _ranking_bin_indicators_by_action_id(
            problem, found.action_counts
        )
        if best is None:
            best = found
            built.model.add(
                built.objective_var >= best.objective - problem.near_best_objective_threshold
            )
        # Sliding ceiling: the next maximize walks next-best inside the band.
        built.model.add(built.objective_var <= found.objective)
        add_no_good_cut(
            built.model,
            built.action_count_vars,
            built.combo_count_vars,
            found.action_counts,
            found.combo_counts,
            len(progress.structural_hits),
        )
        if len(progress.structural_hits) >= search_cap and not progress.time_limited:
            progress.stopped_reason = "max_solutions"
    return best


class StructuralSearchMode(Enum):
    """How one catalog solve collects structural hits.

    ``BAND_ENUMERATION`` maximizes once, then enumerates the near-best band.
    ``FIRST_HIT_ONLY`` stops after the first structural hit (seed passes).
    ``SUCCESSIVE`` re-solves after every no-good so comparison tests have a
    reference walk.
    """

    BAND_ENUMERATION = "band_enumeration"
    FIRST_HIT_ONLY = "first_hit_only"
    SUCCESSIVE = "successive"


def _structural_search_limits(
    mode: StructuralSearchMode,
    *,
    max_solutions: int,
) -> tuple[bool, int, int]:
    """Band flag, maximize cap, and final hit cap for ``mode``."""
    if mode is StructuralSearchMode.FIRST_HIT_ONLY:
        cap = min(max_solutions, 1)
        return False, cap, cap
    if mode is StructuralSearchMode.BAND_ENUMERATION and max_solutions > 1:
        return True, 1, max_solutions
    return False, max_solutions, max_solutions


def collect_near_best_structural_hits(
    problem: InferenceProblem,
    *,
    built: BuiltModel,
    restricted: BuiltModel | None = None,
    cancel_token: InferenceCancelToken | None = None,
    search_mode: StructuralSearchMode = StructuralSearchMode.BAND_ENUMERATION,
) -> NearBestStructuralSearchOutcome:
    """Collect distinct merged signatures within the near-best objective band.

    One maximization learns the best ranking ``Z*``. ``BAND_ENUMERATION`` then
    enumerates ``[Z*-T, Z*]`` in that same model when more than one hit is
    wanted. ``FIRST_HIT_ONLY`` stops after the first hit. ``SUCCESSIVE``
    re-solves once per hit. The search mutates ``built``, which already carries
    any no-goods for held solutions.

    ``restricted`` is an optional smaller model whose every solution is a
    solution of ``built`` at the same objective. It is maximized first, and its
    best bounds the maximize of ``built`` from below. The bound never reaches the
    band, so a search that completes holds the same objectives with or without it.
    """
    progress = StructuralSearchProgress()
    clock = _SearchClock(
        base_clip=effective_solve_clip(
            solve_clip=problem.solve_clip,
            time_limit_seconds=problem.time_limit_seconds,
        ),
        started_at=time.monotonic(),
    )
    enumerate_band, search_cap, hit_cap = _structural_search_limits(
        search_mode,
        max_solutions=problem.max_solutions,
    )

    incumbent: ObjectiveIncumbent | None = None
    restricted_effort: float | None = None
    if restricted is not None:
        incumbent = _maximize_restricted(
            problem, restricted, built, progress, clock, cancel_token=cancel_token
        )
        restricted_effort = progress.effort_spent
        # Only the charges carry over. The search of ``built`` meets a cancel or a
        # spent allowance or fuse again before it solves, and records its own stop.
        progress = StructuralSearchProgress(
            effort_spent=progress.effort_spent,
            solve_wall_seconds=progress.solve_wall_seconds,
        )

    best = _maximize_structural_hits(
        problem,
        built,
        progress,
        clock,
        incumbent=incumbent,
        search_cap=search_cap,
        cancel_token=cancel_token,
    )
    if (
        enumerate_band
        and best is not None
        and not progress.hang_fuse_hit
        and progress.stopped_reason != "cancelled"
        and not progress.time_limited
    ):
        _enumerate_objective_band(
            problem,
            built,
            progress,
            clock,
            best,
            hit_cap=hit_cap,
            cancel_token=cancel_token,
        )
    # Fuse fails closed: earlier hits in this search must not be admitted.
    progress.apply_hang_fuse_fail_closed()

    return NearBestStructuralSearchOutcome(
        structural_hits=progress.structural_hits,
        last_solver_status=progress.last_solver_status,
        stopped_reason=progress.stopped_reason,
        time_limited=progress.time_limited,
        hang_fuse_hit=progress.hang_fuse_hit,
        deterministic_time=progress.effort_spent,
        solve_wall_seconds=progress.solve_wall_seconds,
        tier_max_objective=best.objective if best is not None else None,
        near_best_threshold=problem.near_best_objective_threshold,
        top_solution_bucket_counts=progress.top_solution_bucket_counts,
        restricted_objective=incumbent.objective if incumbent is not None else None,
        restricted_effort=restricted_effort,
    )
