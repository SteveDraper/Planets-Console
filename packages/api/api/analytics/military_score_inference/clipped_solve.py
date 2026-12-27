"""One CP-SAT ``Solve()`` under a clip, with the effort and wall time it took."""

from __future__ import annotations

import time
from dataclasses import dataclass

from ortools.sat.python import cp_model

from api.analytics.military_score_inference.models import SolveClip
from api.compute.sat_gil_overlap import invoke_cp_sat_solve


@dataclass(frozen=True)
class ClippedSolve:
    """The status of one ``Solve()`` and what it cost."""

    status: int
    effort: float
    wall_seconds: float


def run_clipped_solve(
    solver: cp_model.CpSolver,
    model: cp_model.CpModel,
    clip: SolveClip,
    callback: cp_model.CpSolverSolutionCallback | None = None,
) -> ClippedSolve:
    """Solve ``model`` within ``clip``. The caller charges the cost to its own budget."""
    clip.apply_to_solver(solver)
    solve_started_at = time.monotonic()
    status = invoke_cp_sat_solve(solver, model, callback)
    return ClippedSolve(
        status=status,
        wall_seconds=time.monotonic() - solve_started_at,
        effort=_solver_effort(solver),
    )


def _solver_effort(solver: cp_model.CpSolver) -> float:
    try:
        return max(0.0, float(solver.deterministic_time))
    except RuntimeError, TypeError, ValueError:
        return 0.0
