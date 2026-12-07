"""The pre-N cascade: superseding row N deletes the fleet ledgers that backfilled from it.

In an accelerated game with first reliable scoreboard turn N, a fleet ledger at
a backfill turn (2..N-1) can close from the stored row N. Every dispatcher of a
row mutation's report runs :meth:`InferenceInvalidationService.cascade_superseded`:
it deletes those ledgers with their player-epoch and turn-generation bumps,
notifies the fleet-age removal after the hold, leaves the evidence mark alone,
and wakes the player's live rows at the deleted turns.
"""

from __future__ import annotations

import threading
from contextlib import nullcontext
from dataclasses import dataclass, replace

import api.analytics.fleet.compute_orchestration as fleet_persist
import pytest
from api.analytics.fleet import REGISTRATION as FLEET_REGISTRATION
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.fleet.constants import FLEET_MATERIALIZATION_VERSION
from api.analytics.fleet.fleet_table_stream_registry import get_fleet_table_stream_registry
from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope
from api.analytics.fleet.ledger_persisted_event import FleetLedgerPersistedEvent
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.callback_containment import FailureCollector
from api.compute.orchestration_bundle import OrchestrationBundle
from api.compute.orchestrator import ComputeNodeRun, ComputeOrchestrator
from api.compute.registry import build_compute_registry
from api.compute.scope import ComputeScope
from api.compute.submission_open import SubmissionOpen
from api.models.game import GameSettings
from api.services.evidence_bump import StaleLedgers, ledger_deletes_for
from api.services.inference_invalidation_service import InferenceInvalidationService
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.services.player_scores_row_sweep import RowsSuperseded, ScoresRowLocation
from api.storage.memory_asset import MemoryAssetBackend
from api_test_support.export_chain_test_fixtures import SettingsOnlyTurnFacts, fixed_turn_settings

from tests.compute_orchestrator_fixtures import RecordingPoolSubmitter
from tests.compute_pool_test_helpers import complete_running_pool_step
from tests.fleet_exports_helpers import first_player_id
from tests.fleet_fixtures import final_fleet_ledger
from tests.off_mode_catch_up_helpers import context_at_turn, store_generation, write_evidence_mark
from tests.on_walk_helpers import fleet_persistence
from tests.on_walk_live_helpers import LiveStream, attach_stream
from tests.scores_exports_helpers import cached_inference_row
from tests.scores_ladder_helpers import durable_row_complete

GAME_ID = 628580
PERSPECTIVE = 1
OTHER_PERSPECTIVE = 2
PLAYER_ID = 8
OTHER_PLAYER_ID = 9
FIRST_RELIABLE_TURN = 5
BACKFILL_TURNS = frozenset({2, 3, 4})

pytestmark = pytest.mark.usefixtures("no_live_streams")


class _FailingDeleteBackend(MemoryAssetBackend):
    """Memory backend whose delete of one key raises."""

    def __init__(self) -> None:
        super().__init__(initial={})
        self.failing_key: str | None = None

    def delete(self, key: str) -> None:
        if key == self.failing_key:
            raise OSError("disk failure")
        super().delete(key)


class _AdmittingGuard:
    def admitted(self):
        return nullcontext()


def _report(*rows: tuple[int, int, int]) -> RowsSuperseded:
    """The report naming each (perspective, host turn, player) row."""
    return RowsSuperseded.from_listing(GAME_ID, (ScoresRowLocation(*row) for row in rows))


@pytest.fixture
def accelerated(sample_turn) -> GameSettings:
    return replace(sample_turn.settings, acceleratedturns=FIRST_RELIABLE_TURN)


@dataclass
class _Cascade:
    """Rows, fleet ledgers and the invalidation service over one game's storage."""

    backend: _FailingDeleteBackend
    rows: InferenceRowPersistenceService
    fleet: FleetSnapshotPersistenceService
    invalidation: InferenceInvalidationService

    def put_rows(self, *rows: tuple[int, int, int]) -> None:
        for perspective, host_turn, player_id in rows:
            self.rows.put_row_without_notify(
                GAME_ID, perspective, host_turn, player_id, cached_inference_row()
            )

    def put_final_ledgers(self, perspective: int, player_id: int, turns) -> None:
        for turn in turns:
            self.fleet.put_ledger(
                GAME_ID, perspective, turn, player_id, final_fleet_ledger(player_id)
            )

    def ledger_turns(self, perspective: int, player_id: int) -> frozenset[int]:
        return frozenset(
            turn
            for turn in range(1, 10)
            if self.fleet.has_ledger(GAME_ID, perspective, turn, player_id)
        )

    def player_epoch(self, perspective: int = PERSPECTIVE, player_id: int = PLAYER_ID) -> int:
        return self.fleet.player_invalidation_generation(GAME_ID, perspective, player_id)

    def persist_row_n_guarded(self) -> None:
        self.rows.persist_row_complete_guarded(
            durable_row_complete("rewritten").row_complete,
            guard=_AdmittingGuard(),
            game_id=GAME_ID,
            perspective=PERSPECTIVE,
            host_turn=FIRST_RELIABLE_TURN,
            player_id=PLAYER_ID,
            on_walk=False,
        )


@pytest.fixture
def cascade(accelerated) -> _Cascade:
    backend = _FailingDeleteBackend()
    rows = InferenceRowPersistenceService(backend)
    fleet = FleetSnapshotPersistenceService(MemoryAssetBackend(initial={}))
    invalidation = InferenceInvalidationService(
        rows,
        stored_turn_facts=SettingsOnlyTurnFacts(fixed_turn_settings(accelerated)),
        fleet_persistence=fleet,
    )
    invalidation.wire_fleet_invalidation_to_persistence()
    return _Cascade(backend=backend, rows=rows, fleet=fleet, invalidation=invalidation)


def _open_fleet_row(perspective: int, turn: int, player_id: int = PLAYER_ID) -> LiveStream:
    return attach_stream(
        get_fleet_table_stream_registry(),
        FleetTableStreamScope(GAME_ID, perspective, turn),
        None,
        None,
        [player_id],
    )


# --- ledger_deletes_for (T5) ---


def test_superseding_row_n_names_every_backfill_turn_of_that_player(accelerated):
    report = _report(
        (PERSPECTIVE, FIRST_RELIABLE_TURN, PLAYER_ID), (PERSPECTIVE, 3, OTHER_PLAYER_ID)
    )

    assert ledger_deletes_for(report, fixed_turn_settings(accelerated)) == (
        StaleLedgers(perspective=PERSPECTIVE, player_id=PLAYER_ID, turns=BACKFILL_TURNS),
    )


def test_rows_other_than_row_n_name_nothing(accelerated):
    report = _report((PERSPECTIVE, 4, PLAYER_ID), (PERSPECTIVE, 6, PLAYER_ID))

    assert ledger_deletes_for(report, fixed_turn_settings(accelerated)) == ()


@pytest.mark.parametrize("accelerated_turns", [0, 2])
def test_a_game_without_backfill_turns_names_nothing(sample_turn, accelerated_turns):
    settings = replace(sample_turn.settings, acceleratedturns=accelerated_turns)
    report = _report((PERSPECTIVE, accelerated_turns, PLAYER_ID), (PERSPECTIVE, 5, PLAYER_ID))

    assert ledger_deletes_for(report, fixed_turn_settings(settings)) == ()


def test_each_perspective_reads_its_settings_at_its_latest_reported_host_turn(accelerated):
    reads: list[tuple[int, int]] = []

    def settings_for(game_id: int, perspective: int, turn_number: int, /) -> GameSettings:
        assert game_id == GAME_ID
        reads.append((perspective, turn_number))
        return accelerated

    report = _report(
        (OTHER_PERSPECTIVE, FIRST_RELIABLE_TURN, OTHER_PLAYER_ID),
        (PERSPECTIVE, FIRST_RELIABLE_TURN, PLAYER_ID),
        (PERSPECTIVE, 6, OTHER_PLAYER_ID),
    )

    assert ledger_deletes_for(report, settings_for) == (
        StaleLedgers(perspective=PERSPECTIVE, player_id=PLAYER_ID, turns=BACKFILL_TURNS),
        StaleLedgers(
            perspective=OTHER_PERSPECTIVE, player_id=OTHER_PLAYER_ID, turns=BACKFILL_TURNS
        ),
    )
    assert reads == [(PERSPECTIVE, 6), (OTHER_PERSPECTIVE, FIRST_RELIABLE_TURN)]


# --- a guarded overwrite of row N (T4, T10) ---


def test_a_guarded_overwrite_of_row_n_deletes_the_backfill_ledgers_and_wakes_their_rows(cascade):
    cascade.put_rows((PERSPECTIVE, FIRST_RELIABLE_TURN, PLAYER_ID))
    cascade.put_final_ledgers(PERSPECTIVE, PLAYER_ID, (*BACKFILL_TURNS, 6))
    cascade.put_final_ledgers(PERSPECTIVE, OTHER_PLAYER_ID, BACKFILL_TURNS)
    backfill_row = _open_fleet_row(PERSPECTIVE, 3)
    later_row = _open_fleet_row(PERSPECTIVE, 7)
    epoch = cascade.player_epoch()

    cascade.persist_row_n_guarded()

    assert cascade.ledger_turns(PERSPECTIVE, PLAYER_ID) == frozenset({6})
    assert cascade.ledger_turns(PERSPECTIVE, OTHER_PLAYER_ID) == BACKFILL_TURNS
    assert cascade.player_epoch() > epoch
    assert backfill_row.rescheduled_player_ids == [PLAYER_ID]
    assert later_row.rescheduled_player_ids == [PLAYER_ID]


def test_the_cascade_never_moves_the_evidence_mark(cascade):
    cascade.put_final_ledgers(PERSPECTIVE, PLAYER_ID, BACKFILL_TURNS)
    mark = cascade.fleet.evidence_mark(GAME_ID, PERSPECTIVE, PLAYER_ID)
    failures = FailureCollector()

    cascade.invalidation.cascade_superseded(
        _report((PERSPECTIVE, FIRST_RELIABLE_TURN, PLAYER_ID)), failures
    )

    assert failures.first_error is None
    assert cascade.ledger_turns(PERSPECTIVE, PLAYER_ID) == frozenset()
    assert cascade.fleet.evidence_mark(GAME_ID, PERSPECTIVE, PLAYER_ID) == mark


def test_a_guarded_overwrite_keeps_applies_from_turn_at_row_n(cascade):
    cascade.put_rows((PERSPECTIVE, FIRST_RELIABLE_TURN, PLAYER_ID))
    cascade.put_final_ledgers(PERSPECTIVE, PLAYER_ID, BACKFILL_TURNS)

    cascade.persist_row_n_guarded()

    mark = cascade.fleet.evidence_mark(GAME_ID, PERSPECTIVE, PLAYER_ID)
    assert mark.applies_from_turn == FIRST_RELIABLE_TURN


def test_the_fleet_age_removal_is_notified_after_the_hold(cascade):
    cascade.put_rows((PERSPECTIVE, FIRST_RELIABLE_TURN, PLAYER_ID))
    cascade.put_final_ledgers(PERSPECTIVE, PLAYER_ID, BACKFILL_TURNS)
    notified: list[tuple[int, bool]] = []

    def lock_is_free() -> bool:
        acquired: list[bool] = []

        def probe() -> None:
            acquired.append(cascade.fleet._generation_lock.acquire(blocking=False))
            if acquired[0]:
                cascade.fleet._generation_lock.release()

        prober = threading.Thread(target=probe)
        prober.start()
        prober.join(timeout=5)
        return acquired == [True]

    cascade.fleet.on_fleet_age_identity_changed = lambda event: notified.append(
        (event.turn, lock_is_free())
    )

    cascade.persist_row_n_guarded()

    assert sorted(notified) == [(turn, True) for turn in sorted(BACKFILL_TURNS)]


def test_the_persist_cascade_runs_before_the_durable_bump(cascade, monkeypatch):
    cascade.put_rows((PERSPECTIVE, FIRST_RELIABLE_TURN, PLAYER_ID))
    calls: list[str] = []
    delete_player_ledgers = cascade.fleet.delete_player_ledgers
    bump = cascade.fleet.invalidate_player_ledgers_from_turn

    def record_delete(*args):
        calls.append("cascade")
        return delete_player_ledgers(*args)

    def record_bump(*args, **kwargs):
        calls.append("bump")
        return bump(*args, **kwargs)

    monkeypatch.setattr(cascade.fleet, "delete_player_ledgers", record_delete)
    monkeypatch.setattr(cascade.fleet, "invalidate_player_ledgers_from_turn", record_bump)

    cascade.persist_row_n_guarded()

    assert calls == ["cascade", "bump"]


def test_a_first_write_of_row_n_cascades_nothing(cascade):
    cascade.put_final_ledgers(PERSPECTIVE, PLAYER_ID, BACKFILL_TURNS)

    cascade.persist_row_n_guarded()

    assert cascade.ledger_turns(PERSPECTIVE, PLAYER_ID) == BACKFILL_TURNS


# --- the other dispatchers (T5, T10) ---


def test_an_admission_skip_write_deletes_nothing_and_leaves_the_player_epoch(cascade):
    cascade.put_rows((PERSPECTIVE, FIRST_RELIABLE_TURN, PLAYER_ID))
    cascade.put_final_ledgers(PERSPECTIVE, PLAYER_ID, BACKFILL_TURNS)
    epoch = cascade.player_epoch()

    cascade.put_rows((PERSPECTIVE, 3, PLAYER_ID), (PERSPECTIVE, FIRST_RELIABLE_TURN, PLAYER_ID))

    assert cascade.ledger_turns(PERSPECTIVE, PLAYER_ID) == BACKFILL_TURNS
    assert cascade.player_epoch() == epoch


def test_a_mask_change_cascades_only_the_perspectives_whose_row_n_it_swept(cascade):
    cascade.put_rows(
        (PERSPECTIVE, FIRST_RELIABLE_TURN, PLAYER_ID),
        (PERSPECTIVE, 3, PLAYER_ID),
        (OTHER_PERSPECTIVE, 3, PLAYER_ID),
    )
    for perspective in (PERSPECTIVE, OTHER_PERSPECTIVE):
        cascade.put_final_ledgers(perspective, PLAYER_ID, BACKFILL_TURNS)
    backfill_row = _open_fleet_row(PERSPECTIVE, 2)

    swept = cascade.rows.delete_player_rows(GAME_ID, PLAYER_ID)
    cascade.invalidation.on_hull_mask_changed(
        GAME_ID, PERSPECTIVE, FIRST_RELIABLE_TURN, PLAYER_ID, deleted=swept
    )

    assert cascade.ledger_turns(PERSPECTIVE, PLAYER_ID) == frozenset()
    assert cascade.ledger_turns(OTHER_PERSPECTIVE, PLAYER_ID) == BACKFILL_TURNS
    assert backfill_row.rescheduled_player_ids == [PLAYER_ID]


def test_a_fleet_ledger_persist_dispatches_its_row_delete(cascade, monkeypatch):
    cascade.put_rows((PERSPECTIVE, 7, PLAYER_ID))
    reports: list[RowsSuperseded] = []
    cascade_superseded = cascade.invalidation.cascade_superseded

    def record(report, failures):
        reports.append(report)
        return cascade_superseded(report, failures)

    monkeypatch.setattr(cascade.invalidation, "cascade_superseded", record)

    cascade.invalidation.on_fleet_ledger_persisted(
        FleetLedgerPersistedEvent(
            game_id=GAME_ID,
            perspective=PERSPECTIVE,
            fleet_turn=6,
            player_id=PLAYER_ID,
            materialization_version=FLEET_MATERIALIZATION_VERSION,
            evidence_generation=0,
        )
    )

    assert reports == [_report((PERSPECTIVE, 7, PLAYER_ID))]


def test_a_recompute_of_host_turn_n_cascades_then_wakes_after_its_re_admit(cascade, monkeypatch):
    cascade.put_rows((PERSPECTIVE, FIRST_RELIABLE_TURN, PLAYER_ID))
    cascade.put_final_ledgers(PERSPECTIVE, PLAYER_ID, BACKFILL_TURNS)
    backfill_row = _open_fleet_row(PERSPECTIVE, 4)
    calls: list[str] = []
    monkeypatch.setattr(
        "api.services.inference_invalidation_service.reschedule_all_inference_rows",
        lambda scope, *, force_schedule: calls.append(
            f"re-admit {scope.turn_number} wakes {backfill_row.rescheduled_player_ids}"
        ),
    )

    cascade.invalidation.recompute_host_turn(GAME_ID, PERSPECTIVE, FIRST_RELIABLE_TURN)

    assert cascade.ledger_turns(PERSPECTIVE, PLAYER_ID) == frozenset()
    assert calls == [f"re-admit {FIRST_RELIABLE_TURN} wakes []"]
    assert backfill_row.rescheduled_player_ids == [PLAYER_ID]


# --- containment and partial deletes (T13) ---


@pytest.mark.allows_contained_callback_errors
def test_a_mask_change_whose_bump_step_raises_still_posts_the_cascade_wake(cascade, monkeypatch):
    cascade.put_rows((PERSPECTIVE, FIRST_RELIABLE_TURN, PLAYER_ID))
    cascade.put_final_ledgers(PERSPECTIVE, PLAYER_ID, BACKFILL_TURNS)
    backfill_row = _open_fleet_row(PERSPECTIVE, 2)

    def fail(*_args, **_kwargs):
        raise RuntimeError("bump selection failed")

    monkeypatch.setattr("api.services.inference_invalidation_service.mask_change_bumps", fail)
    swept = cascade.rows.delete_player_rows(GAME_ID, PLAYER_ID)

    with pytest.raises(RuntimeError, match="bump selection failed"):
        cascade.invalidation.on_hull_mask_changed(
            GAME_ID, PERSPECTIVE, FIRST_RELIABLE_TURN, PLAYER_ID, deleted=swept
        )

    assert cascade.ledger_turns(PERSPECTIVE, PLAYER_ID) == frozenset()
    assert backfill_row.rescheduled_player_ids == [PLAYER_ID]


@pytest.mark.allows_contained_callback_errors
def test_a_failed_persist_cascade_still_runs_the_durable_bump_then_raises(cascade, monkeypatch):
    cascade.put_rows((PERSPECTIVE, FIRST_RELIABLE_TURN, PLAYER_ID))
    mark = cascade.fleet.evidence_mark(GAME_ID, PERSPECTIVE, PLAYER_ID)

    def fail(*_args):
        raise OSError("ledger delete failed")

    monkeypatch.setattr(cascade.fleet, "delete_player_ledgers", fail)

    with pytest.raises(OSError, match="ledger delete failed"):
        cascade.persist_row_n_guarded()

    bumped = cascade.fleet.evidence_mark(GAME_ID, PERSPECTIVE, PLAYER_ID)
    assert bumped.evidence_generation == mark.evidence_generation + 1


@pytest.mark.allows_contained_callback_errors
def test_one_players_failed_cascade_leaves_the_other_players_cascade(cascade, monkeypatch):
    for player_id in (PLAYER_ID, OTHER_PLAYER_ID):
        cascade.put_final_ledgers(PERSPECTIVE, player_id, BACKFILL_TURNS)
    delete_player_ledgers = cascade.fleet.delete_player_ledgers

    def fail_for_the_first_player(game_id, perspective, player_id, turns):
        if player_id == PLAYER_ID:
            raise OSError("ledger delete failed")
        return delete_player_ledgers(game_id, perspective, player_id, turns)

    monkeypatch.setattr(cascade.fleet, "delete_player_ledgers", fail_for_the_first_player)
    failures = FailureCollector()

    cascade.invalidation.cascade_superseded(
        _report(
            (PERSPECTIVE, FIRST_RELIABLE_TURN, PLAYER_ID),
            (PERSPECTIVE, FIRST_RELIABLE_TURN, OTHER_PLAYER_ID),
        ),
        failures,
    )

    assert isinstance(failures.first_error, OSError)
    assert cascade.ledger_turns(PERSPECTIVE, PLAYER_ID) == BACKFILL_TURNS
    assert cascade.ledger_turns(PERSPECTIVE, OTHER_PLAYER_ID) == frozenset()


@pytest.mark.allows_contained_callback_errors
def test_a_recompute_whose_delete_fails_partway_cascades_the_rows_it_deleted(cascade, monkeypatch):
    cascade.put_rows(
        (PERSPECTIVE, FIRST_RELIABLE_TURN, PLAYER_ID),
        (PERSPECTIVE, FIRST_RELIABLE_TURN, OTHER_PLAYER_ID),
    )
    cascade.put_final_ledgers(PERSPECTIVE, PLAYER_ID, BACKFILL_TURNS)
    cascade.backend.failing_key = cascade.rows.row_store_key(
        GAME_ID, PERSPECTIVE, FIRST_RELIABLE_TURN, OTHER_PLAYER_ID
    )
    monkeypatch.setattr(
        "api.services.inference_invalidation_service.reschedule_all_inference_rows",
        lambda _scope, *, force_schedule: None,
    )

    with pytest.raises(Exception, match="disk failure"):
        cascade.invalidation.recompute_host_turn(GAME_ID, PERSPECTIVE, FIRST_RELIABLE_TURN)

    assert cascade.ledger_turns(PERSPECTIVE, PLAYER_ID) == frozenset()


# --- fleet work the cascade refuses (T7) ---


def test_an_overwrite_of_row_n_cascades_exactly_once(cascade, monkeypatch):
    cascade.put_rows((PERSPECTIVE, FIRST_RELIABLE_TURN, PLAYER_ID))
    cascade.put_final_ledgers(PERSPECTIVE, PLAYER_ID, BACKFILL_TURNS)
    _open_fleet_row(PERSPECTIVE, 3)
    _open_fleet_row(PERSPECTIVE, FIRST_RELIABLE_TURN)
    cascades: list[frozenset[int]] = []
    row_n_deletes: list[RowsSuperseded] = []
    delete_player_ledgers = cascade.fleet.delete_player_ledgers
    delete_row = cascade.rows.delete_row

    def record_cascade(game_id, perspective, player_id, turns):
        cascades.append(frozenset(turns))
        return delete_player_ledgers(game_id, perspective, player_id, turns)

    def record_row_delete(*args):
        report = delete_row(*args)
        row_n_deletes.append(report)
        return report

    monkeypatch.setattr(cascade.fleet, "delete_player_ledgers", record_cascade)
    monkeypatch.setattr(cascade.rows, "delete_row", record_row_delete)

    cascade.persist_row_n_guarded()

    assert cascades == [BACKFILL_TURNS]
    assert row_n_deletes == []
    stored = cascade.rows.get_row(GAME_ID, PERSPECTIVE, FIRST_RELIABLE_TURN, PLAYER_ID)
    assert stored is not None and stored.summary == "rewritten"


def test_fleet_work_at_turn_n_and_up_the_cascade_refuses_re_queues_and_completes(
    sample_turn, accelerated, monkeypatch
):
    host, ctx = context_at_turn(sample_turn, 40)
    player_id = first_player_id(host)
    fleet = fleet_persistence(ctx)
    write_evidence_mark(
        fleet, ctx.game_id, ctx.perspective, player_id, generation=4, applies_from=40
    )
    store_generation(fleet, ctx.game_id, ctx.perspective, 40, player_id, 4, ship_id=40)
    invalidation = InferenceInvalidationService(
        InferenceRowPersistenceService(MemoryAssetBackend(initial={})),
        stored_turn_facts=SettingsOnlyTurnFacts(fixed_turn_settings(accelerated)),
        fleet_persistence=fleet,
    )
    scope = ComputeScope(
        analytic_id=FLEET_ANALYTIC_ID,
        game_id=ctx.game_id,
        perspective=ctx.perspective,
        turn=40,
        player_id=player_id,
    )
    submitter = RecordingPoolSubmitter()
    orchestrator = ComputeOrchestrator(
        compute_registry=build_compute_registry((FLEET_REGISTRATION,)),
        pool_submitter=submitter,
    )
    epoch = fleet.player_invalidation_generation(ctx.game_id, ctx.perspective, player_id)
    node = ComputeNodeRun(
        scope=scope,
        dependency_scopes=(),
        state="running",
        generation_at_submit=epoch,
        bundle=OrchestrationBundle.from_context(ctx),
        submission_open=SubmissionOpen(open_turn=40),
    )
    orchestrator.nodes[scope] = node
    real_merge = fleet_persist.observation_merge_generation
    cascaded: list[bool] = []

    def cascade_once_then_merge(*args, **kwargs):
        if not cascaded:
            failures = FailureCollector()
            invalidation.cascade_superseded(
                RowsSuperseded.from_listing(
                    ctx.game_id,
                    (ScoresRowLocation(ctx.perspective, FIRST_RELIABLE_TURN, player_id),),
                ),
                failures,
            )
            assert failures.first_error is None
            cascaded.append(True)
        return real_merge(*args, **kwargs)

    monkeypatch.setattr(fleet_persist, "observation_merge_generation", cascade_once_then_merge)

    complete_running_pool_step(
        orchestrator,
        scope,
        result_wire={"fleetPersistLeg": "observation", "playerInvalidationGeneration": epoch},
    )

    new_epoch = fleet.player_invalidation_generation(ctx.game_id, ctx.perspective, player_id)
    assert new_epoch > epoch
    assert orchestrator.metrics.epoch_discards == 1
    assert node.state == "running"
    assert node.generation_at_submit == new_epoch
    assert submitter.submissions == [(scope, "observation_leg")]
    complete_running_pool_step(
        orchestrator,
        scope,
        result_wire={"fleetPersistLeg": "observation", "playerInvalidationGeneration": new_epoch},
    )

    assert node.state == "complete"
    assert node.error is None
