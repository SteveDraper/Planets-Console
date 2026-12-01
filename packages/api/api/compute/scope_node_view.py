"""Point-in-time views of orchestrator nodes, and the query surface that returns them.

The view lives apart from the orchestrator so analytics can name the query
surface without importing the scheduler.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from api.compute.orchestrator_state import TERMINAL_NODE_STATES
from api.compute.scope import ComputeScope
from api.compute.submission_open import SubmissionOpen


@dataclass(frozen=True)
class ScopeNodeView:
    """Lock-held view of one node (state, deps, wire, submission) without live map access."""

    state: str
    step_index: int
    dependency_scopes: frozenset[ComputeScope]
    result_wire: object | None
    submission_open: SubmissionOpen

    @property
    def is_terminal(self) -> bool:
        """Whether this snapshot is a final outcome (``complete`` or ``failed``).

        ``parked`` is a soft pause, not terminal.
        """
        return self.state in TERMINAL_NODE_STATES

    @property
    def is_pending_on_walk(self) -> bool:
        """Whether this node is a hop of an on-walk that has not reached a final outcome.

        ``parked`` counts as pending: it is not terminal.
        """
        return not self.is_terminal and self.submission_open.on_walk


class ScopeNodeViews(Protocol):
    """Query one compute scope's node as a point-in-time view.

    ``ComputeOrchestrator`` satisfies it structurally. Returns None when the
    scope has no node.
    """

    def peek_scope_view(self, scope: ComputeScope) -> ScopeNodeView | None: ...
