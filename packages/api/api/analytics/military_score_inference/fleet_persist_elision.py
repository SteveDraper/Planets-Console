"""Own-DAG elision: when a fleet@(N-1) ledger persist skips scores@N's row reschedule."""

from __future__ import annotations

from api.analytics.fleet.ledger_persisted_event import FleetLedgerPersistedEvent
from api.analytics.fleet.serialization import (
    evidence_generation_from_fleet_compute_result_wire,
    materialization_version_from_fleet_compute_result_wire,
)
from api.compute.scope import ComputeScope
from api.compute.scope_node_view import ScopeNodeView

# Dependent states that have not dispatched. The node's first run reads its
# fleet dependency's result wire through DependencyOutputs.
_UNDISPATCHED_DEPENDENT_STATES = frozenset({"waiting_deps", "ready"})


def is_fleet_persist_elided(
    event: FleetLedgerPersistedEvent,
    *,
    scores_view: ScopeNodeView | None,
    fleet_scope: ComputeScope,
    fleet_view: ScopeNodeView | None,
) -> bool:
    """Return whether this fleet ledger persist skips scores@N's row reschedule.

    The save has deleted the row either way. An elided dependent dispatches anyway and,
    with no stored row, computes from the fleet node's ledger.

    Elision holds only when both are true:

    - scores@N is a dependent of ``fleet_scope`` on the same orchestrator DAG
      that has not dispatched (``waiting_deps`` or ``ready``). Its first run
      reads the fleet node's ledger, so it holds nothing built from an earlier
      one. A ``running`` or ``parked`` dependent may have read its prior before
      the write, so it must be rescheduled to read the new ledger.
    - the write is the fleet node's own: the node is ``complete`` and the ledger
      it published carries the event's evidence generation and materialization
      version (a wire with no version stamp matches any version). A write at
      another generation, such as a later-file refresh or another DAG's
      persist, is not what the dependent will read.

    Every other persist reschedules the row. Two writes at the same
    generation and version are taken to carry the same content.
    """
    if scores_view is None or scores_view.state not in _UNDISPATCHED_DEPENDENT_STATES:
        return False
    if fleet_scope not in scores_view.dependency_scopes:
        return False
    if fleet_view is None or fleet_view.state != "complete":
        return False
    wire_generation = evidence_generation_from_fleet_compute_result_wire(fleet_view.result_wire)
    if wire_generation != event.evidence_generation:
        return False
    wire_version = materialization_version_from_fleet_compute_result_wire(fleet_view.result_wire)
    return wire_version is None or wire_version == event.materialization_version
