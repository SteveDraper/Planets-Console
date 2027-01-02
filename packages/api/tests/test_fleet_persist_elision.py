"""Own-DAG elision of the scores@N row reschedule after a fleet@(N-1) ledger persist."""

from __future__ import annotations

import pytest
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.fleet.serialization import persisted_fleet_ledger_to_json
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetMaterializationProvenance,
    PersistedFleetLedger,
)
from api.analytics.military_score_inference.solver import STATUS_EXACT
from api.compute.scope import ComputeScope
from api.compute.submission_open import SubmissionOpen
from api.serialization.inference_row_persistence import PersistedInferenceRow
from api.services.inference_invalidation_service import InferenceInvalidationService
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.services.stored_turn_info_reader import StoredTurnInfoReader
from api_test_support.fleet_compute_services_helpers import fleet_turn_reads_over

from tests.fleet_fixtures import final_fleet_ledger
from tests.fleet_scores_sample_turns import (
    SAMPLE_GAME_ID,
    SAMPLE_PERSPECTIVE,
    memory_backend_with_sample_turns,
    sample_turn_loader,
)


def _fake_orchestrator_with_nodes(nodes: dict) -> object:
    """Minimal orchestrator stub that implements adapter peek APIs over ``nodes``."""
    from api.compute.scope_node_view import ScopeNodeView

    class FakeOrchestrator:
        def __init__(self) -> None:
            self.nodes = nodes

        def peek_scope_view(self, scope: ComputeScope) -> ScopeNodeView | None:
            node = self.nodes.get(scope)
            if node is None:
                return None
            return ScopeNodeView(
                state=node.state,
                step_index=node.step_index,
                dependency_scopes=frozenset(node.dependency_scopes),
                result_wire=node.result_wire,
                submission_open=node.submission_open,
            )

    return FakeOrchestrator()


def _bind_own_dag_fleet_persist(
    scheduler,
    *,
    scores_state: str,
    depends_on_fleet: bool,
    ledger_materialization_version: int | None = None,
    event_evidence_generation: int = 0,
):
    """Install stream binding + peek orchestrator for own-DAG fleet persist cases."""
    from api.analytics.fleet.constants import FLEET_MATERIALIZATION_VERSION
    from api.analytics.fleet.ledger_persisted_event import FleetLedgerPersistedEvent
    from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
    from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
    from api.compute.orchestrator import ComputeNodeRun

    if ledger_materialization_version is None:
        ledger_materialization_version = FLEET_MATERIALIZATION_VERSION
    scope = InferenceStreamScope(game_id=628580, perspective=1, turn_number=112)
    stream_token = scheduler.begin_scope(scope)
    scores_scope = ComputeScope(
        analytic_id=SCORES_ANALYTIC_ID,
        game_id=628580,
        perspective=1,
        turn=112,
        player_id=8,
    )
    fleet_scope = ComputeScope(
        analytic_id="fleet",
        game_id=628580,
        perspective=1,
        turn=111,
        player_id=8,
    )
    persisted = PersistedFleetLedger(
        ledger=FleetAcquisitionLedger(player_id=8),
        provenance=FleetMaterializationProvenance(
            turn_evidence_at_n=True,
            prior_ledger_at_n_minus_1=True,
        ),
        materialization_version=ledger_materialization_version,
    )
    scheduler._stream_bindings[stream_token] = type(
        "FakeBinding",
        (),
        {
            "orchestrator": _fake_orchestrator_with_nodes(
                {
                    scores_scope: ComputeNodeRun(
                        scope=scores_scope,
                        dependency_scopes=(fleet_scope,) if depends_on_fleet else (),
                        state=scores_state,
                        submission_open=SubmissionOpen(),
                    ),
                    fleet_scope: ComputeNodeRun(
                        scope=fleet_scope,
                        dependency_scopes=(),
                        state="complete",
                        result_wire={
                            "persistedLedgerWire": persisted_fleet_ledger_to_json(persisted),
                        },
                        submission_open=SubmissionOpen(),
                    ),
                }
            ),
            "query_context": object(),
        },
    )()
    event = FleetLedgerPersistedEvent(
        game_id=628580,
        perspective=1,
        fleet_turn=111,
        player_id=8,
        materialization_version=FLEET_MATERIALIZATION_VERSION,
        evidence_generation=event_evidence_generation,
    )
    return scope, event


def _seed_complete_row(
    inference_persistence: InferenceRowPersistenceService,
    *,
    host_turn: int,
    player_id: int,
) -> None:
    """Store a complete scores row that a fleet@(N-1) ledger persist deletes."""
    inference_persistence.put_row_without_notify(
        SAMPLE_GAME_ID,
        SAMPLE_PERSPECTIVE,
        host_turn,
        player_id,
        PersistedInferenceRow(
            status=STATUS_EXACT,
            summary=f"cached-{player_id}",
            solution_count=0,
            is_complete=True,
            solutions=[],
        ),
    )


def _persist_fleet_ledger_over_stored_row(monkeypatch, scheduler, event) -> tuple[bool, list[int]]:
    """Save the final ledger ``event`` reports over a stored scores@N row.

    Returns whether the row is still stored afterwards and the rescheduled players.
    """
    backend = memory_backend_with_sample_turns()
    inference_persistence = InferenceRowPersistenceService(backend)
    host_turn = event.fleet_turn + 1
    _seed_complete_row(inference_persistence, host_turn=host_turn, player_id=event.player_id)
    rescheduled_players: list[int] = []
    monkeypatch.setattr(
        "api.services.inference_invalidation_service.reschedule_inference_row",
        lambda _scope, player_id: rescheduled_players.append(player_id),
    )
    fleet_persistence = FleetSnapshotPersistenceService(backend)
    InferenceInvalidationService(
        inference_persistence,
        scheduler=scheduler,
        fleet_persistence=fleet_persistence,
        stored_turn_facts=StoredTurnInfoReader(backend),
    ).wire_scores_invalidation_to_fleet_persistence()
    fleet_persistence.put_ledger(
        event.game_id,
        event.perspective,
        event.fleet_turn,
        event.player_id,
        final_fleet_ledger(event.player_id),
        evidence_generation=event.evidence_generation,
    )
    row = inference_persistence.get_row(
        event.game_id, event.perspective, host_turn, event.player_id
    )
    return row is not None, rescheduled_players


def test_fleet_ledger_persist_skips_reschedule_when_stream_dep_delivers_matching_ledger(
    monkeypatch,
):
    """Own-DAG elision skips the reschedule, but the stored scores@N row is deleted.

    A row another writer stored before the fleet@(N-1) persist would otherwise
    satisfy the waiting dependent at dispatch, so it would never read the new
    ledger.
    """
    from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler

    scheduler = InferenceRowScheduler(worker_count=0)
    _scope, event = _bind_own_dag_fleet_persist(
        scheduler,
        scores_state="waiting_deps",
        depends_on_fleet=True,
    )

    is_row_stored, rescheduled_players = _persist_fleet_ledger_over_stored_row(
        monkeypatch, scheduler, event
    )

    assert not is_row_stored
    assert rescheduled_players == []


def test_fleet_ledger_persist_skips_reschedule_for_cold_own_dag_without_stream(
    monkeypatch,
):
    """Cold ensure DAG: own-DAG elision via process orchestrator with no stream binding."""
    from api.analytics.fleet.constants import FLEET_MATERIALIZATION_VERSION
    from api.analytics.fleet.ledger_persisted_event import FleetLedgerPersistedEvent
    from api.analytics.fleet.serialization import persisted_fleet_ledger_to_json
    from api.analytics.fleet.types import FleetAcquisitionLedger, FleetMaterializationProvenance
    from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
    from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
    from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
    from api.compute.orchestrator import ComputeNodeRun

    scheduler = InferenceRowScheduler(worker_count=0)
    scope = InferenceStreamScope(game_id=628580, perspective=1, turn_number=112)
    # No begin_scope / stream binding -- cold export-ensure path.
    scores_scope = ComputeScope(
        analytic_id=SCORES_ANALYTIC_ID,
        game_id=628580,
        perspective=1,
        turn=112,
        player_id=8,
    )
    fleet_scope = ComputeScope(
        analytic_id="fleet",
        game_id=628580,
        perspective=1,
        turn=111,
        player_id=8,
    )
    persisted = PersistedFleetLedger(
        ledger=FleetAcquisitionLedger(player_id=8),
        provenance=FleetMaterializationProvenance(
            turn_evidence_at_n=True,
            prior_ledger_at_n_minus_1=True,
        ),
        materialization_version=FLEET_MATERIALIZATION_VERSION,
    )
    process_orchestrator = _fake_orchestrator_with_nodes(
        {
            scores_scope: ComputeNodeRun(
                scope=scores_scope,
                dependency_scopes=(fleet_scope,),
                state="waiting_deps",
                submission_open=SubmissionOpen(),
            ),
            fleet_scope: ComputeNodeRun(
                scope=fleet_scope,
                dependency_scopes=(),
                state="complete",
                result_wire={
                    "persistedLedgerWire": persisted_fleet_ledger_to_json(persisted),
                },
                submission_open=SubmissionOpen(),
            ),
        }
    )
    monkeypatch.setattr(
        "api.compute.runtime.get_compute_orchestrator",
        lambda: process_orchestrator,
    )

    event = FleetLedgerPersistedEvent(
        game_id=628580,
        perspective=1,
        fleet_turn=111,
        player_id=8,
        materialization_version=FLEET_MATERIALIZATION_VERSION,
        evidence_generation=0,
    )
    assert (
        scheduler.should_reschedule_scores_row_after_fleet_persist(
            scope,
            event,
        )
        is False
    )


def test_fleet_ledger_persist_reschedules_for_external_persist_while_waiting_on_fleet():
    from api.analytics.fleet.constants import FLEET_MATERIALIZATION_VERSION
    from api.analytics.fleet.ledger_persisted_event import FleetLedgerPersistedEvent
    from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
    from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
    from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
    from api.compute.orchestrator import ComputeNodeRun

    scheduler = InferenceRowScheduler(worker_count=0)
    scope = InferenceStreamScope(game_id=628580, perspective=1, turn_number=112)
    stream_token = scheduler.begin_scope(scope)
    scores_scope = ComputeScope(
        analytic_id=SCORES_ANALYTIC_ID,
        game_id=628580,
        perspective=1,
        turn=112,
        player_id=8,
    )
    fleet_scope = ComputeScope(
        analytic_id="fleet",
        game_id=628580,
        perspective=1,
        turn=111,
        player_id=8,
    )
    scheduler._stream_bindings[stream_token] = type(
        "FakeBinding",
        (),
        {
            "orchestrator": _fake_orchestrator_with_nodes(
                {
                    scores_scope: ComputeNodeRun(
                        scope=scores_scope,
                        dependency_scopes=(fleet_scope,),
                        state="waiting_deps",
                        submission_open=SubmissionOpen(),
                    ),
                }
            ),
            "query_context": object(),
        },
    )()

    event = FleetLedgerPersistedEvent(
        game_id=628580,
        perspective=1,
        fleet_turn=111,
        player_id=8,
        materialization_version=FLEET_MATERIALIZATION_VERSION,
        evidence_generation=0,
    )
    assert (
        scheduler.should_reschedule_scores_row_after_fleet_persist(
            scope,
            event,
        )
        is True
    )


@pytest.mark.parametrize(
    ("scores_state", "depends_on_fleet", "expect_reschedule"),
    (
        ("waiting_deps", True, False),
        ("ready", True, False),
        ("running", True, True),
        ("parked", True, True),
        ("running", False, True),
    ),
)
def test_fleet_ledger_persist_own_dag_elision(
    monkeypatch,
    scores_state,
    depends_on_fleet,
    expect_reschedule,
):
    """The row is always deleted; elision skips only an undispatched dependent's reschedule.

    A ``waiting_deps`` or ``ready`` scores@N dispatches anyway and reads the
    completed fleet@(N-1) node's ledger. A ``running`` or ``parked`` scores@N
    may have read its prior before the write, and scores with no edge to this
    fleet node is external: both are rescheduled.
    """
    from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler

    scheduler = InferenceRowScheduler(worker_count=0)
    _scope, event = _bind_own_dag_fleet_persist(
        scheduler,
        scores_state=scores_state,
        depends_on_fleet=depends_on_fleet,
    )

    is_row_stored, rescheduled_players = _persist_fleet_ledger_over_stored_row(
        monkeypatch, scheduler, event
    )

    assert not is_row_stored
    assert rescheduled_players == ([8] if expect_reschedule else [])


def test_fleet_ledger_persist_reschedules_when_stream_fleet_version_differs():
    from api.analytics.fleet.constants import FLEET_MATERIALIZATION_VERSION
    from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler

    scheduler = InferenceRowScheduler(worker_count=0)
    scope, event = _bind_own_dag_fleet_persist(
        scheduler,
        scores_state="waiting_deps",
        depends_on_fleet=True,
        ledger_materialization_version=FLEET_MATERIALIZATION_VERSION - 1,
    )
    assert (
        scheduler.should_reschedule_scores_row_after_fleet_persist(
            scope,
            event,
        )
        is True
    )


def test_fleet_ledger_persist_skips_when_stream_wire_lacks_version_stamp():
    """Same-orchestrator dep delivery may omit version on result wire until storage stamp."""
    from api.analytics.fleet.constants import FLEET_MATERIALIZATION_VERSION
    from api.analytics.fleet.ledger_persisted_event import FleetLedgerPersistedEvent
    from api.analytics.fleet.serialization import persisted_fleet_ledger_to_json
    from api.analytics.fleet.types import FleetAcquisitionLedger, FleetMaterializationProvenance
    from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
    from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
    from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
    from api.compute.orchestrator import ComputeNodeRun

    scheduler = InferenceRowScheduler(worker_count=0)
    scope = InferenceStreamScope(game_id=628580, perspective=1, turn_number=112)
    stream_token = scheduler.begin_scope(scope)
    query_context = object()
    scores_scope = ComputeScope(
        analytic_id=SCORES_ANALYTIC_ID,
        game_id=628580,
        perspective=1,
        turn=112,
        player_id=8,
    )
    fleet_scope = ComputeScope(
        analytic_id="fleet",
        game_id=628580,
        perspective=1,
        turn=111,
        player_id=8,
    )
    unstamped = PersistedFleetLedger(
        ledger=FleetAcquisitionLedger(player_id=8),
        provenance=FleetMaterializationProvenance(
            turn_evidence_at_n=True,
            prior_ledger_at_n_minus_1=True,
        ),
        materialization_version=0,
    )
    wire = persisted_fleet_ledger_to_json(unstamped)
    del wire["materializationVersion"]
    scheduler._stream_bindings[stream_token] = type(
        "FakeBinding",
        (),
        {
            "orchestrator": _fake_orchestrator_with_nodes(
                {
                    scores_scope: ComputeNodeRun(
                        scope=scores_scope,
                        dependency_scopes=(fleet_scope,),
                        state="waiting_deps",
                        submission_open=SubmissionOpen(),
                    ),
                    fleet_scope: ComputeNodeRun(
                        scope=fleet_scope,
                        dependency_scopes=(),
                        state="complete",
                        result_wire={"persistedLedgerWire": wire},
                        submission_open=SubmissionOpen(),
                    ),
                }
            ),
            "query_context": query_context,
        },
    )()

    event = FleetLedgerPersistedEvent(
        game_id=628580,
        perspective=1,
        fleet_turn=111,
        player_id=8,
        materialization_version=FLEET_MATERIALIZATION_VERSION,
        evidence_generation=0,
    )
    assert (
        scheduler.should_reschedule_scores_row_after_fleet_persist(
            scope,
            event,
        )
        is False
    )


def test_fleet_ledger_persist_reschedules_for_external_persist_while_stream_fleet_dep_in_flight():
    """In-DAG fleet work skips external persist reschedule while the dep is non-terminal."""
    from api.analytics.fleet.constants import FLEET_MATERIALIZATION_VERSION
    from api.analytics.fleet.ledger_persisted_event import FleetLedgerPersistedEvent
    from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
    from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
    from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
    from api.compute.orchestrator import ComputeNodeRun

    scheduler = InferenceRowScheduler(worker_count=0)
    scope = InferenceStreamScope(game_id=628580, perspective=1, turn_number=112)
    stream_token = scheduler.begin_scope(scope)
    scores_scope = ComputeScope(
        analytic_id=SCORES_ANALYTIC_ID,
        game_id=628580,
        perspective=1,
        turn=112,
        player_id=8,
    )
    fleet_scope = ComputeScope(
        analytic_id="fleet",
        game_id=628580,
        perspective=1,
        turn=111,
        player_id=8,
    )
    scheduler._stream_bindings[stream_token] = type(
        "FakeBinding",
        (),
        {
            "orchestrator": _fake_orchestrator_with_nodes(
                {
                    scores_scope: ComputeNodeRun(
                        scope=scores_scope,
                        dependency_scopes=(fleet_scope,),
                        state="waiting_deps",
                        submission_open=SubmissionOpen(),
                    ),
                    fleet_scope: ComputeNodeRun(
                        scope=fleet_scope,
                        dependency_scopes=(),
                        state="running",
                        submission_open=SubmissionOpen(),
                    ),
                }
            ),
            "query_context": object(),
        },
    )()

    event = FleetLedgerPersistedEvent(
        game_id=628580,
        perspective=1,
        fleet_turn=111,
        player_id=8,
        materialization_version=FLEET_MATERIALIZATION_VERSION,
        evidence_generation=0,
    )
    assert (
        scheduler.should_reschedule_scores_row_after_fleet_persist(
            scope,
            event,
        )
        is True
    )


def test_fleet_ledger_persist_reschedules_ready_dependent_for_another_generation(monkeypatch):
    """A write at another evidence generation is not the fleet node's own, so it reschedules."""
    from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler

    scheduler = InferenceRowScheduler(worker_count=0)
    _scope, event = _bind_own_dag_fleet_persist(
        scheduler,
        scores_state="ready",
        depends_on_fleet=True,
        event_evidence_generation=1,
    )

    is_row_stored, rescheduled_players = _persist_fleet_ledger_over_stored_row(
        monkeypatch, scheduler, event
    )

    assert not is_row_stored
    assert rescheduled_players == [8]


def test_later_refresh_write_drops_the_row_of_a_running_own_dag_dependent(monkeypatch):
    """A running scores@N has read its prior, so a refreshed fleet@(N-1) is not its own write.

    scores@112 runs as a dependent of the complete fleet@111 node and holds a row
    built from the earlier ledger. The later-file refresh from fleet@110 then
    writes a final fleet@111 at the same generation. That save deletes the row,
    and its callback reschedules it.
    """
    import api.analytics.fleet.approximate_fleet as approximate_fleet
    from api.analytics.fleet.approximate_fleet import refresh_following_approximate_fleets
    from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler

    final = FleetMaterializationProvenance(turn_evidence_at_n=True, prior_ledger_at_n_minus_1=True)
    backend = memory_backend_with_sample_turns()
    fleet_persistence = FleetSnapshotPersistenceService(backend)
    inference_persistence = InferenceRowPersistenceService(backend)
    fleet_persistence.put_ledger(
        SAMPLE_GAME_ID,
        SAMPLE_PERSPECTIVE,
        110,
        8,
        PersistedFleetLedger(ledger=FleetAcquisitionLedger(player_id=8), provenance=final),
    )
    fleet_persistence.put_ledger(
        SAMPLE_GAME_ID,
        SAMPLE_PERSPECTIVE,
        111,
        8,
        PersistedFleetLedger(ledger=FleetAcquisitionLedger(player_id=8)),
    )
    _seed_complete_row(inference_persistence, host_turn=112, player_id=8)
    scheduler = InferenceRowScheduler(worker_count=0)
    _bind_own_dag_fleet_persist(scheduler, scores_state="running", depends_on_fleet=True)
    rescheduled_players: list[int] = []
    monkeypatch.setattr(
        "api.services.inference_invalidation_service.reschedule_inference_row",
        lambda _scope, player_id: rescheduled_players.append(player_id),
    )
    InferenceInvalidationService(
        inference_persistence,
        scheduler=scheduler,
        fleet_persistence=fleet_persistence,
        stored_turn_facts=StoredTurnInfoReader(backend),
    ).wire_scores_invalidation_to_fleet_persistence()
    monkeypatch.setattr(
        approximate_fleet,
        "fleet_ledger_after_prior",
        lambda prior_ledger, *_args, **_kwargs: (prior_ledger, final),
    )

    refresh_following_approximate_fleets(
        persistence=fleet_persistence,
        game_id=SAMPLE_GAME_ID,
        perspective=SAMPLE_PERSPECTIVE,
        player_id=8,
        saved_turn=110,
        player_invalidation_generation=fleet_persistence.player_invalidation_generation(
            SAMPLE_GAME_ID, SAMPLE_PERSPECTIVE, 8
        ),
        turns=fleet_turn_reads_over(sample_turn_loader(backend)),
        inference_materialization=None,
        stop_after_turn=111,
        is_pending_on_walk_hop=lambda _turn: False,
    )

    refreshed = fleet_persistence.get_ledger(SAMPLE_GAME_ID, SAMPLE_PERSPECTIVE, 111, 8)
    assert refreshed is not None and refreshed.provenance.is_final
    assert inference_persistence.get_row(SAMPLE_GAME_ID, SAMPLE_PERSPECTIVE, 112, 8) is None
    assert rescheduled_players == [8]
