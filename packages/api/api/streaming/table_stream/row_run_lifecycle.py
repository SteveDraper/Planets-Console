"""Generic table-stream row-run vocabulary: shell phases and lifecycle ops.

Any table-stream analytic that retains per-row shells across stream detach
(detach ≠ cancel) can reuse these types. They are **not** scores-specific and
are **not** compute-orchestrator multi-step DAG types -- those stay under
``api.compute``.

``RowRunPhase`` describes a *retained* shell only (``REGISTERED`` / ``DETACHED``).
Cancel never becomes a shell phase: the shell is dropped and nothing records
that the run was cancelled. Neither type decides whether a run's save may
write; that gate is the analytic's own (scores:
:func:`api.analytics.scores.tier_row_run_registry.is_current_ladder_claim`).
See ADR 0006.

``RowLifecycleOp`` names the three generic ops (``DETACH`` / ``CANCEL`` /
``RETIRE``). Scores applies them via
:func:`api.analytics.scores.row_lifecycle.apply_scores_row_lifecycle`.
"""

from __future__ import annotations

from enum import StrEnum


class RowRunPhase(StrEnum):
    """Lifecycle of a *retained* row-run shell.

    ``REGISTERED`` -- live shell indexed by scope.
    ``DETACHED`` -- stream dropped; shell retained by ``run_id`` for late persist.
    A cancelled run has no phase: its shell is dropped.
    """

    REGISTERED = "registered"
    DETACHED = "detached"


class RowLifecycleOp(StrEnum):
    """Generic table-stream row-run lifecycle ops (detach ≠ cancel ≠ retire).

    Vocabulary only -- each analytic that retains shells across stream detach
    applies these via its own lifecycle command (scores:
    :func:`api.analytics.scores.row_lifecycle.apply_scores_row_lifecycle`).
    Scheduler abort / stream-map pops stay on the scheduler plane.

    ``DETACH`` -- ``REGISTERED`` → ``DETACHED``; the run may still save;
    no seal, no token cancel, no abort.
    ``CANCEL`` -- drop shell, so the run may no longer save; seal cancel; cancel
    token (abort is scheduler-owned, outside this op).
    ``RETIRE`` -- drop shell; leave stream resolution.
    """

    DETACH = "detach"
    CANCEL = "cancel"
    RETIRE = "retire"
