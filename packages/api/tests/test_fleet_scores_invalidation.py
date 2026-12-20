"""Fleet ledger persist -> scores inference invalidation coupling (#182, #184)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest
from api.analytics.export_context import AnalyticQueryContext, make_analytic_query_context
from api.analytics.fleet.chain import get_or_materialize_fleet_snapshot
from api.analytics.fleet.compute_orchestration import FleetPersistencePolicy
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.fleet.serialization import persisted_fleet_ledger_to_json
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetMaterializationProvenance,
    PersistedFleetLedger,
)
from api.analytics.options import TurnAnalyticsOptions
from api.compute.scope import ComputeScope
from api.compute.submission_open import SubmissionOpen
from api.services.inference_invalidation_service import InferenceInvalidationService
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.storage.memory_asset import MemoryAssetBackend
from api_test_support.export_chain_test_fixtures import (
    NO_STORED_TURNS,
    PROCESS_SCOPE_NODE_VIEWS,
    SettingsOnlyTurnFacts,
    turn_settings_from,
)
from api_test_support.fleet_compute_services_helpers import (
    fleet_compute_services_over_turns,
    fleet_turn_reads_over,
)

from tests.compute_orchestrator_fixtures import persist_once_then_abandon
from tests.fleet_fixtures import final_fleet_ledger
from tests.fleet_scores_sample_turns import (
    memory_backend_with_sample_turns,
    sample_turn_loader,
)
from tests.test_fleet_persistence import (
    _inference_materialization_for_fleet,
    _put_provenance_final_snapshot,
    _seed_scores_rows_for_all_players,
)

API_ROOT = Path(__file__).resolve().parent.parent / "api"


@pytest.fixture
def memory_backend():
    return memory_backend_with_sample_turns()


@pytest.fixture
def persistence(memory_backend):
    return FleetSnapshotPersistenceService(memory_backend)


@pytest.fixture
def load_turn(memory_backend):
    return sample_turn_loader(memory_backend)


def test_gap_fill_has_no_deferred_notifications_module():
    assert not (API_ROOT / "analytics" / "fleet" / "gap_fill_deferred_notifications.py").exists()


def test_leaf_materialize_notifies_immediately_on_each_final_persist(
    persistence,
    load_turn,
    memory_backend,
):
    """Leaf put_ledger fires on_ledger_persisted immediately (N1'; no end-of-chain batch)."""
    from api.analytics.turn_roster import iter_turn_players

    turn_111 = load_turn(111)
    assert turn_111 is not None
    turn_110 = load_turn(110)
    assert turn_110 is not None
    _put_provenance_final_snapshot(persistence, 628580, 1, turn_110)

    inference_persistence, inference_materialization = _inference_materialization_for_fleet(
        memory_backend,
        load_turn,
        persistence,
    )
    _seed_scores_rows_for_all_players(inference_persistence, turn_111)

    callback_events: list[tuple[int, int]] = []
    notify_counts_during_put: list[int] = []
    original_put_ledger = persistence.put_ledger

    def counting_put_ledger(*args, **kwargs):
        before = len(callback_events)
        result = original_put_ledger(*args, **kwargs)
        notify_counts_during_put.append(len(callback_events) - before)
        return result

    persistence.on_ledger_persisted = lambda event: callback_events.append(
        (event.fleet_turn, event.player_id)
    )
    persistence.put_ledger = counting_put_ledger  # type: ignore[method-assign]

    snapshot = get_or_materialize_fleet_snapshot(
        persistence,
        628580,
        1,
        turn_111,
        turns=fleet_turn_reads_over(load_turn),
        inference_materialization=inference_materialization,
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )

    assert snapshot.turn == 111
    roster_size = len(list(iter_turn_players(turn_111)))
    assert roster_size > 1
    assert len(callback_events) == roster_size
    assert all(turn_number == 111 for turn_number, _ in callback_events)
    # Each put that becomes final notifies inside put_ledger, not in a later flush.
    assert sum(notify_counts_during_put) == roster_size


def test_leaf_final_persist_invalidates_scores_at_next_turn(
    persistence,
    load_turn,
    memory_backend,
):
    """Single-turn leaf final fleet@T invalidates scores@(T+1) immediately on put."""
    from api.analytics.turn_roster import iter_turn_players

    inference_persistence, inference_materialization = _inference_materialization_for_fleet(
        memory_backend,
        load_turn,
        persistence,
    )
    invalidation = InferenceInvalidationService(
        inference_persistence,
        fleet_persistence=persistence,
        stored_turn_facts=SettingsOnlyTurnFacts(turn_settings_from(load_turn)),
    )
    invalidation.wire_scores_invalidation_to_fleet_persistence()

    turn_111 = load_turn(111)
    assert turn_111 is not None
    turn_110 = load_turn(110)
    assert turn_110 is not None
    turn_112 = load_turn(112)
    assert turn_112 is not None
    _put_provenance_final_snapshot(persistence, 628580, 1, turn_110)
    _seed_scores_rows_for_all_players(inference_persistence, turn_111)
    _seed_scores_rows_for_all_players(inference_persistence, turn_112)

    snapshot = get_or_materialize_fleet_snapshot(
        persistence,
        628580,
        1,
        turn_111,
        turns=fleet_turn_reads_over(load_turn),
        inference_materialization=inference_materialization,
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )

    assert snapshot.turn == 111
    for player in iter_turn_players(turn_112):
        assert inference_persistence.get_row(628580, 1, 112, player.id) is None


def test_fleet_ledger_persisted_invalidates_scores_row_for_player_only(
    persistence,
    load_turn,
    memory_backend,
    monkeypatch,
):
    from api.analytics.turn_roster import iter_turn_players

    inference_persistence, _ = _inference_materialization_for_fleet(
        memory_backend, load_turn, persistence
    )
    turn_112 = load_turn(112)
    assert turn_112 is not None
    players = list(iter_turn_players(turn_112))
    player_p = players[0].id
    player_q = players[1].id
    _seed_scores_rows_for_all_players(inference_persistence, turn_112)

    rescheduled_players: list[int] = []
    all_rescheduled: list[None] = []

    def spy_reschedule_row(_scope, player_id, **_kwargs):
        rescheduled_players.append(player_id)

    def spy_reschedule_all(_scope, **_kwargs):
        all_rescheduled.append(None)

    monkeypatch.setattr(
        "api.services.inference_invalidation_service.reschedule_inference_row",
        spy_reschedule_row,
    )
    monkeypatch.setattr(
        "api.services.inference_invalidation_service.reschedule_all_inference_rows",
        spy_reschedule_all,
    )

    invalidation = InferenceInvalidationService(
        inference_persistence,
        fleet_persistence=persistence,
        stored_turn_facts=SettingsOnlyTurnFacts(turn_settings_from(load_turn)),
    )
    invalidation.wire_scores_invalidation_to_fleet_persistence()

    from api.analytics.fleet.constants import FLEET_MATERIALIZATION_VERSION
    from api.analytics.fleet.ledger_persisted_event import FleetLedgerPersistedEvent

    invalidation.on_fleet_ledger_persisted(
        FleetLedgerPersistedEvent(
            game_id=628580,
            perspective=1,
            fleet_turn=111,
            player_id=player_p,
            materialization_version=FLEET_MATERIALIZATION_VERSION,
            evidence_generation=0,
        )
    )

    assert inference_persistence.get_row(628580, 1, 112, player_p) is None
    assert inference_persistence.get_row(628580, 1, 112, player_q) is not None
    assert rescheduled_players == [player_p]


@dataclass(frozen=True)
class _FleetPersistOverScoresRow:
    """A fleet@111 finalization persist for one player, over stored scores@112 rows.

    Scores invalidation is wired to fleet persistence, and the reschedule of a
    dropped scores row is recorded in ``rescheduled_players``.
    """

    ctx: AnalyticQueryContext
    scope: ComputeScope
    result_wire: dict[str, object]
    inference_persistence: InferenceRowPersistenceService
    player_p: int
    player_q: int
    rescheduled_players: list[int]

    def is_scores_row_stored(self, player_id: int) -> bool:
        return self.inference_persistence.get_row(628580, 1, 112, player_id) is not None


def _arrange_fleet_persist_over_scores_row(
    persistence,
    load_turn,
    memory_backend,
    monkeypatch,
) -> _FleetPersistOverScoresRow:
    from api.analytics.turn_roster import iter_turn_players

    inference_persistence, inference_materialization = _inference_materialization_for_fleet(
        memory_backend,
        load_turn,
        persistence,
    )
    turn_112 = load_turn(112)
    assert turn_112 is not None
    turn_111 = load_turn(111)
    assert turn_111 is not None
    players = list(iter_turn_players(turn_112))
    player_p = players[0].id
    player_q = players[1].id
    _seed_scores_rows_for_all_players(inference_persistence, turn_112)
    # Ensure-final fleet@110 and closed scores@111 let living finalization rebuild.
    _seed_scores_rows_for_all_players(inference_persistence, turn_111)
    persistence.put_ledger(
        628580,
        1,
        110,
        player_p,
        PersistedFleetLedger(
            ledger=FleetAcquisitionLedger(player_id=player_p),
            provenance=FleetMaterializationProvenance(
                turn_evidence_at_n=True,
                prior_ledger_at_n_minus_1=True,
            ),
        ),
    )

    rescheduled_players: list[int] = []
    monkeypatch.setattr(
        "api.services.inference_invalidation_service.reschedule_inference_row",
        lambda _scope, player_id: rescheduled_players.append(player_id),
    )

    invalidation = InferenceInvalidationService(
        inference_persistence,
        fleet_persistence=persistence,
        stored_turn_facts=SettingsOnlyTurnFacts(turn_settings_from(load_turn)),
    )
    invalidation.wire_scores_invalidation_to_fleet_persistence()

    ctx = make_analytic_query_context(
        turn_111,
        TurnAnalyticsOptions(),
        game_id=628580,
        perspective=1,
        load_turn=load_turn,
        export_services={
            "fleet": fleet_compute_services_over_turns(
                persistence=persistence,
                game_id=628580,
                perspective=1,
                load_turn=load_turn,
                inference_materialization=inference_materialization,
                scope_views=PROCESS_SCOPE_NODE_VIEWS,
            ),
        },
    )
    persisted = PersistedFleetLedger(
        ledger=FleetAcquisitionLedger(player_id=player_p),
    )
    return _FleetPersistOverScoresRow(
        ctx=ctx,
        scope=ComputeScope(
            analytic_id="fleet",
            game_id=628580,
            perspective=1,
            turn=111,
            player_id=player_p,
        ),
        result_wire={
            "persistedLedgerWire": persisted_fleet_ledger_to_json(persisted),
            "playerInvalidationGeneration": 0,
        },
        inference_persistence=inference_persistence,
        player_p=player_p,
        player_q=player_q,
        rescheduled_players=rescheduled_players,
    )


def test_orchestrator_fleet_persist_notifies_scores_invalidation(
    persistence,
    load_turn,
    memory_backend,
    monkeypatch,
):
    arranged = _arrange_fleet_persist_over_scores_row(
        persistence, load_turn, memory_backend, monkeypatch
    )

    notification = FleetPersistencePolicy().persist(
        arranged.ctx, arranged.scope, arranged.result_wire
    )
    assert notification is not None
    notification()

    assert not arranged.is_scores_row_stored(arranged.player_p)
    assert arranged.is_scores_row_stored(arranged.player_q)
    assert arranged.rescheduled_players == [arranged.player_p]


@pytest.mark.parametrize("abandon", ("stale_epoch", "cancel"))
def test_fleet_persist_abandoned_after_its_write_still_drops_the_scores_row(
    persistence,
    load_turn,
    memory_backend,
    monkeypatch,
    abandon,
):
    """The orchestrator runs the ledger-persisted callback of a persist it then abandons.

    The fleet@111 ledger is written, and then the node's epoch moves or the
    node is cancelled before it completes. The scores@112 row built from the
    earlier ledger is still deleted and rescheduled.
    """
    arranged = _arrange_fleet_persist_over_scores_row(
        persistence, load_turn, memory_backend, monkeypatch
    )
    handle = persist_once_then_abandon(
        load_turn(111),
        lambda: FleetPersistencePolicy().persist(
            arranged.ctx, arranged.scope, arranged.result_wire
        ),
        abandon,
    )

    assert handle.state == ("running" if abandon == "stale_epoch" else "failed")
    assert not arranged.is_scores_row_stored(arranged.player_p)
    assert arranged.is_scores_row_stored(arranged.player_q)
    assert arranged.rescheduled_players == [arranged.player_p]


def test_scores_evidence_update_wakes_fleet_even_without_ledger_to_clear(
    persistence,
    monkeypatch,
):
    """Refused fleet persist leaves no ledger; scores re-close must still force_fresh fleet@N."""
    rescheduled: list[tuple[int, int]] = []

    def spy_reschedule(scope, player_id):
        rescheduled.append((scope.turn_number, player_id))
        return True

    monkeypatch.setattr(
        "api.services.inference_invalidation_service.reschedule_fleet_table_player",
        spy_reschedule,
    )
    inference_persistence = InferenceRowPersistenceService(MemoryAssetBackend(initial={}))
    invalidation = InferenceInvalidationService(
        inference_persistence,
        fleet_persistence=persistence,
        stored_turn_facts=SettingsOnlyTurnFacts(NO_STORED_TURNS),
    )
    gen_before = persistence.player_invalidation_generation(628580, 1, 8)
    turn_gen_before = persistence.turn_invalidation_generation(628580, 1, 8, 4)

    woken = invalidation.on_inference_evidence_updated(628580, 1, 4, 8)

    assert woken == {4}
    assert rescheduled == [(4, 8)]
    assert persistence.player_invalidation_generation(628580, 1, 8) == gen_before + 1
    assert persistence.turn_invalidation_generation(628580, 1, 8, 4) == turn_gen_before + 1
    assert persistence.turn_invalidation_generation(628580, 1, 8, 5) == 0


def test_scores_evidence_update_force_freshes_fleet_when_stream_closed(
    persistence,
    monkeypatch,
):
    """Closed-stream scores wipe must force_fresh fleet, not only stream reschedule."""
    from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID

    stream_calls: list[tuple[int, int]] = []
    woken: list[ComputeScope] = []

    def spy_reschedule(scope, player_id):
        stream_calls.append((scope.turn_number, player_id))
        return False

    def spy_wake(scope, **_kwargs):
        woken.append(scope)
        return True

    monkeypatch.setattr(
        "api.services.inference_invalidation_service.reschedule_fleet_table_player",
        spy_reschedule,
    )
    monkeypatch.setattr(
        "api.services.inference_invalidation_service.wake_fleet_scope",
        spy_wake,
    )
    inference_persistence = InferenceRowPersistenceService(MemoryAssetBackend(initial={}))
    invalidation = InferenceInvalidationService(
        inference_persistence,
        fleet_persistence=persistence,
        stored_turn_facts=SettingsOnlyTurnFacts(NO_STORED_TURNS),
    )

    woken_turns = invalidation.on_inference_evidence_updated(628580, 1, 4, 8)

    assert woken_turns == {4}
    assert stream_calls == [(4, 8)]
    assert len(woken) == 1
    assert woken[0] == ComputeScope(
        analytic_id=FLEET_ANALYTIC_ID,
        game_id=628580,
        perspective=1,
        turn=4,
        player_id=8,
    )


def test_waiting_deps_fleet_leaves_dependents_waiting_failed_fleet_cascades(sample_turn):
    """Persist recovery leaves fleet waiting_deps; only a real failed fleet cascades.

    PersistDeferredError recovery leaves the fleet node ``waiting_deps`` (not
    ``failed``), so scores dependents stay ``waiting_deps``. A normal fleet
    failure cascades like any other failed dependency -- no PersistDeferredError
    cascade-skip special case.
    """
    from api.analytics.fleet import REGISTRATION as FLEET_REGISTRATION
    from api.analytics.scores import REGISTRATION as SCORES_REGISTRATION
    from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
    from api.compute.orchestrator import ComputeNodeRun, ComputeOrchestrator
    from api.compute.registry import build_compute_registry

    registry = build_compute_registry((FLEET_REGISTRATION, SCORES_REGISTRATION))
    make_analytic_query_context(
        sample_turn,
        TurnAnalyticsOptions(),
        export_services={},
        game_id=sample_turn.game.id,
        perspective=sample_turn.player.id,
    )
    orchestrator = ComputeOrchestrator(compute_registry=registry)

    fleet_scope = ComputeScope(
        analytic_id="fleet",
        game_id=628580,
        perspective=1,
        turn=4,
        player_id=2,
    )
    scores_scope = ComputeScope(
        analytic_id=SCORES_ANALYTIC_ID,
        game_id=628580,
        perspective=1,
        turn=5,
        player_id=2,
    )

    waiting_fleet = ComputeNodeRun(
        scope=fleet_scope,
        dependency_scopes=(),
        state="waiting_deps",
        submission_open=SubmissionOpen(),
    )
    waiting_scores = ComputeNodeRun(
        scope=scores_scope,
        dependency_scopes=(fleet_scope,),
        state="waiting_deps",
        submission_open=SubmissionOpen(),
    )
    orchestrator._nodes[fleet_scope] = waiting_fleet
    orchestrator._nodes[scores_scope] = waiting_scores

    with orchestrator._condition:
        orchestrator._refresh_node_readiness(waiting_scores)

    assert waiting_scores.state == "waiting_deps"
    assert waiting_scores.error is None

    fleet_failure = RuntimeError("fleet step failed")
    failed_fleet = ComputeNodeRun(
        scope=fleet_scope,
        dependency_scopes=(),
        state="failed",
        error=fleet_failure,
        submission_open=SubmissionOpen(),
    )
    cascade_scores = ComputeNodeRun(
        scope=scores_scope,
        dependency_scopes=(fleet_scope,),
        state="waiting_deps",
        submission_open=SubmissionOpen(),
    )
    orchestrator._nodes[fleet_scope] = failed_fleet
    orchestrator._nodes[scores_scope] = cascade_scores

    with orchestrator._condition:
        orchestrator._refresh_node_readiness(cascade_scores)

    assert cascade_scores.state == "failed"
    assert cascade_scores.error is fleet_failure


@pytest.mark.parametrize("bump_offset", [0, 1], ids=["bump at P", "bump below P"])
@pytest.mark.parametrize("is_stored_at_p", [True, False], ids=["stored at P", "nothing at P"])
def test_rewriting_the_final_prior_deletes_the_row_that_read_it(
    persistence, load_turn, memory_backend, monkeypatch, bump_offset, is_stored_at_p
):
    """A bump at H <= P, then final rewrites from H through P, delete row P+1 and pass P.

    This is what lets a scoreboard row whose prior is below ``appliesFromTurn``
    count as computed after the last change to that prior: ``appliesFromTurn``
    moves past P only by a final write at P, and that write drops row P+1.
    """
    from api.analytics.turn_roster import iter_turn_players

    game_id, prior_turn = 628580, 111
    bump_turn = prior_turn - bump_offset
    inference_persistence, _ = _inference_materialization_for_fleet(
        memory_backend, load_turn, persistence
    )
    turn_112 = load_turn(112)
    assert turn_112 is not None
    players = list(iter_turn_players(turn_112))
    player_p, player_q = players[0].id, players[1].id
    _seed_scores_rows_for_all_players(inference_persistence, turn_112)
    for turn in range(bump_turn, prior_turn + (1 if is_stored_at_p else 0)):
        persistence.put_ledger(game_id, 1, turn, player_p, final_fleet_ledger(player_p))
    monkeypatch.setattr(
        "api.services.inference_invalidation_service.reschedule_inference_row",
        lambda _scope, _player_id: None,
    )
    InferenceInvalidationService(
        inference_persistence,
        fleet_persistence=persistence,
        stored_turn_facts=SettingsOnlyTurnFacts(turn_settings_from(load_turn)),
    ).wire_scores_invalidation_to_fleet_persistence()

    persistence.invalidate_player_ledgers_from_turn(game_id, 1, bump_turn, player_p, durable=True)
    assert persistence.evidence_mark(game_id, 1, player_p).applies_from_turn == bump_turn
    for turn in range(bump_turn, prior_turn + 1):
        deferred = persistence.put_ledger(
            game_id,
            1,
            turn,
            player_p,
            final_fleet_ledger(player_p),
            defer_ledger_persisted_notification=True,
        ).deferred_notification
        assert deferred is not None, turn
        assert inference_persistence.get_row(game_id, 1, 112, player_p) is not None
        deferred()

    applies_from_turn = persistence.evidence_mark(game_id, 1, player_p).applies_from_turn
    assert applies_from_turn is not None and applies_from_turn > prior_turn
    assert inference_persistence.get_row(game_id, 1, 112, player_p) is None
    assert inference_persistence.get_row(game_id, 1, 112, player_q) is not None
