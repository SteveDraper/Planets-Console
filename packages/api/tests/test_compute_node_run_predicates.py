"""Unit tests for ``ComputeNodeRun`` and ``ScopeNodeView`` state predicates."""

from __future__ import annotations

from api.compute.orchestrator_state import ComputeNodeRun, NodeState
from api.compute.scope import ComputeScope
from api.compute.scope_node_view import ScopeNodeView
from api.compute.submission_open import SubmissionOpen

_SCOPE = ComputeScope(analytic_id="fleet", game_id=1)


def _node(state: NodeState) -> ComputeNodeRun:
    return ComputeNodeRun(
        scope=_SCOPE, dependency_scopes=(), state=state, submission_open=SubmissionOpen()
    )


def _view(state: NodeState, *, on_walk: bool = False) -> ScopeNodeView:
    return ScopeNodeView(
        state=state,
        step_index=0,
        dependency_scopes=frozenset(),
        result_wire=None,
        submission_open=SubmissionOpen(on_walk=on_walk),
    )


def test_is_terminal_true_only_for_complete_and_failed() -> None:
    terminal_states: set[NodeState] = {"complete", "failed"}
    for state in NodeState.__args__:
        assert _node(state).is_terminal == (state in terminal_states), state


def test_parked_is_not_terminal() -> None:
    """Parked is a soft pause -- dependents stay blocked, not released."""
    assert _node("parked").is_terminal is False


def test_scope_node_view_is_terminal_matches_node_run() -> None:
    for state in NodeState.__args__:
        assert _view(state).is_terminal == _node(state).is_terminal, state


def test_scope_node_view_is_pending_on_walk_only_for_non_terminal_on_walk_nodes() -> None:
    """Every non-terminal state of an on-walk node is pending, ``parked`` included."""
    pending_states: set[NodeState] = {
        "waiting_deps",
        "parked",
        "ready",
        "running",
        "attach_inflight",
    }
    for state in NodeState.__args__:
        assert _view(state, on_walk=True).is_pending_on_walk == (state in pending_states), state
        assert _view(state, on_walk=False).is_pending_on_walk is False, state


def test_blocks_readiness_refresh_covers_terminal_running_and_parked() -> None:
    blocking_states: set[NodeState] = {"complete", "failed", "running", "parked"}
    for state in NodeState.__args__:
        assert _node(state).blocks_readiness_refresh == (state in blocking_states), state
