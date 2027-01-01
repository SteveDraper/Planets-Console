"""A final fleet ledger save at N-1 drops scores row N before the ledger file is written.

The row was solved from the ledger being replaced, so nothing that waits for that
fleet may close on it. The forced-order tests run on the production DAG with the
ledger-persisted callbacks held: each test releases one where a second thread could
have run it. The ``put_ledger`` rules are tested on the services alone.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace

import pytest
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.fleet.ledger_persisted_event import FleetLedgerPersistedEvent
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.fleet.types import (
    FleetAcquisitionLedger,
    FleetLedgerWriteIntent,
    FleetShipRecord,
    PersistedFleetLedger,
)
from api.analytics.scores import compute_orchestration
from api.analytics.scores.compute_orchestration import SCORES_PERSISTENCE_POLICY
from api.analytics.scores.epoch import ScoresEpochPersistGuard
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.exceptions import DiscardedWorkRefused
from api.models.game import GameSettings
from api.serialization.inference_row_persistence import PersistedInferenceRow
from api.services.inference_invalidation_service import InferenceInvalidationService
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.services.player_scores_row_sweep import RowsSupersededPartially
from api_test_support.export_chain_test_fixtures import SettingsOnlyTurnFacts, fixed_turn_settings

from tests.compute_orchestrator_fixtures import BACKGROUND_LANE_WAIT_SECONDS
from tests.fleet_fixtures import final_fleet_ledger
from tests.on_walk_helpers import fleet_persistence
from tests.production_dag_harness import STREAM_TURN, ProductionDag, build_production_dag
from tests.production_dag_streams import is_compute_settled, open_stream, run_until, settle
from tests.scores_exports_helpers import cached_inference_row
from tests.scores_ladder_helpers import ShellLadder
from tests.scores_rerun_helpers import StoredRowStream
from tests.storage_failure_helpers import FailingDeleteBackend
from tests.turn_stored_harness_helpers import GAME_ID, PERSPECTIVE

PRIOR_TURN = STREAM_TURN - 1
OLD_ROW = replace(cached_inference_row(), summary="solved from the replaced ledger")

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")


# --- Forced orders on the production DAG ---


@dataclass(frozen=True)
class _Solve:
    """The prior fleet one tier step read, and its turn."""

    turn: int
    prior_records: tuple[FleetShipRecord, ...] | None


@dataclass
class _HeldCallbacks:
    """Ledger-persisted callbacks, each held from its save until the test releases it."""

    callback: Callable[[FleetLedgerPersistedEvent], None]
    held: dict[int, FleetLedgerPersistedEvent] = field(default_factory=dict)

    def hold(self, event: FleetLedgerPersistedEvent) -> None:
        assert event.fleet_turn not in self.held
        self.held[event.fleet_turn] = event

    def release(self, fleet_turn: int) -> None:
        self.callback(self.held.pop(fleet_turn))


@dataclass
class _HeldDag:
    """The production DAG with its ledger-persisted callbacks held and its solves recorded."""

    dag: ProductionDag
    callbacks: _HeldCallbacks
    solves: list[_Solve]

    def store_old_rows(self, *turns: int) -> None:
        for turn in turns:
            self.dag.scores_rows.put_row_without_notify(
                GAME_ID, PERSPECTIVE, turn, self.dag.player_id, OLD_ROW
            )

    def row(self, turn: int) -> PersistedInferenceRow | None:
        return self.dag.scores_rows.get_row(GAME_ID, PERSPECTIVE, turn, self.dag.player_id)

    def is_row_new(self, turn: int) -> bool:
        row = self.row(turn)
        return row is not None and row.summary != OLD_ROW.summary

    def has_final_ledger(self, turn: int) -> bool:
        return self.dag.fleet.has_final_ledger(GAME_ID, PERSPECTIVE, turn, self.dag.player_id)

    def final_ledger_records(self, turn: int) -> tuple[FleetShipRecord, ...]:
        """The ships, at least one, of the final ledger stored at ``turn``."""
        assert self.has_final_ledger(turn)
        stored = self.dag.fleet.get_ledger(GAME_ID, PERSPECTIVE, turn, self.dag.player_id)
        assert stored is not None and stored.ledger.records
        return tuple(stored.ledger.records)

    def solves_at(self, turn: int) -> list[_Solve]:
        return [solve for solve in self.solves if solve.turn == turn]

    def submit(self, analytic_id: str, turn: int) -> None:
        self.dag.orchestrator.submit(self.dag.request(analytic_id, turn))

    def run_until_settled(self) -> None:
        run_until(self.dag, lambda: is_compute_settled(self.dag))


def _hold_callbacks(dag: ProductionDag, monkeypatch) -> _HeldDag:
    callback = dag.fleet.on_ledger_persisted
    assert callback is not None
    callbacks = _HeldCallbacks(callback)
    monkeypatch.setattr(dag.fleet, "on_ledger_persisted", callbacks.hold)
    held = _HeldDag(dag, callbacks, solves=[])
    solve = compute_orchestration.run_inference_tier_job

    def record_then_solve(run, tier_callbacks):
        session = run.session
        held.solves.append(
            _Solve(turn=session.turn.settings.turn, prior_records=session.prior_fleet.records)
        )
        return solve(run, tier_callbacks)

    monkeypatch.setattr(compute_orchestration, "run_inference_tier_job", record_then_solve)
    return held


@pytest.fixture
def held_dag(sample_turn, monkeypatch) -> Iterator[_HeldDag]:
    for dag in build_production_dag(sample_turn, monkeypatch):
        yield _hold_callbacks(dag, monkeypatch)


def test_an_unopened_row_is_solved_from_the_ledger_whose_save_dropped_it(held_dag):
    held_dag.store_old_rows(STREAM_TURN)
    held_dag.submit(SCORES_ANALYTIC_ID, STREAM_TURN)

    held_dag.run_until_settled()
    solves_before_the_callback = held_dag.solves_at(STREAM_TURN)
    held_dag.callbacks.release(PRIOR_TURN)
    held_dag.run_until_settled()

    assert solves_before_the_callback == [
        _Solve(STREAM_TURN, held_dag.final_ledger_records(PRIOR_TURN))
    ]
    assert held_dag.is_row_new(STREAM_TURN)


@pytest.fixture
def open_row(held_dag, monkeypatch) -> StoredRowStream:
    """The stream turn's old row, whose scoreboard the test opens."""
    held_dag.store_old_rows(STREAM_TURN)
    return StoredRowStream(held_dag.dag, monkeypatch)


def _assert_the_open_row_shows_and_stores_a_solve_from_the_new_ledger(
    held_dag: _HeldDag, row: StoredRowStream
) -> None:
    terminals = row.finish()
    assert [event for event in terminals if event["type"] == "error"] == []
    new_records = held_dag.final_ledger_records(PRIOR_TURN)
    solves = held_dag.solves_at(STREAM_TURN)
    assert solves and all(solve.prior_records == new_records for solve in solves)
    assert held_dag.is_row_new(STREAM_TURN)
    assert terminals[-1]["summary"] == row.stored_row().summary


def test_an_open_row_shows_no_error_when_the_callback_runs_at_its_paint(
    held_dag, open_row, monkeypatch
):
    scheduler = held_dag.dag.scores_scheduler
    deliver_row_terminal = scheduler._deliver_row_terminal

    def release_then_deliver(**delivery) -> bool:
        if delivery["scope"] == open_row.scope and PRIOR_TURN in held_dag.callbacks.held:
            held_dag.callbacks.release(PRIOR_TURN)
        return deliver_row_terminal(**delivery)

    monkeypatch.setattr(scheduler, "_deliver_row_terminal", release_then_deliver)
    open_row.stream = open_stream(held_dag.dag, SCORES_ANALYTIC_ID)
    settle(held_dag.dag, open_row.stream)

    assert PRIOR_TURN not in held_dag.callbacks.held
    _assert_the_open_row_shows_and_stores_a_solve_from_the_new_ledger(held_dag, open_row)


def test_an_open_row_is_saved_when_the_callback_runs_during_its_solve(
    held_dag, open_row, monkeypatch
):
    dag = held_dag.dag
    solve = compute_orchestration.run_inference_tier_job

    def release_then_solve(run, tier_callbacks):
        if run.session.turn.settings.turn == STREAM_TURN and PRIOR_TURN in held_dag.callbacks.held:
            held_dag.callbacks.release(PRIOR_TURN)
            assert dag.orchestrator.drain_background_lane(timeout=BACKGROUND_LANE_WAIT_SECONDS)
        return solve(run, tier_callbacks)

    monkeypatch.setattr(compute_orchestration, "run_inference_tier_job", release_then_solve)
    open_row.stream = open_stream(dag, SCORES_ANALYTIC_ID)
    settle(dag, open_row.stream)

    assert PRIOR_TURN not in held_dag.callbacks.held
    _assert_the_open_row_shows_and_stores_a_solve_from_the_new_ledger(held_dag, open_row)


def test_a_callback_after_the_new_row_is_stored_solves_nothing_again(held_dag, open_row):
    open_row.stream = open_stream(held_dag.dag, SCORES_ANALYTIC_ID)
    settle(held_dag.dag, open_row.stream)
    assert held_dag.is_row_new(STREAM_TURN)
    new_row = open_row.stored_row()

    held_dag.callbacks.release(PRIOR_TURN)
    settle(held_dag.dag, open_row.stream)

    _assert_the_open_row_shows_and_stores_a_solve_from_the_new_ledger(held_dag, open_row)
    assert len(held_dag.solves_at(STREAM_TURN)) == 1
    assert open_row.stored_row() == new_row


def _walk_releasing_each_callback_at_the_next_save(
    held_dag: _HeldDag, open_turn: int, monkeypatch
) -> dict[int, PersistedInferenceRow | None]:
    """Walk fleet to ``open_turn``; return the row each turn's final ledger was saved on.

    The callback of turn T runs once the ledger of T+1 is saved, and the last one
    runs at the end.
    """
    callbacks = held_dag.callbacks
    rows_at_final_save: dict[int, PersistedInferenceRow | None] = {}

    def release_the_last_then_hold(event: FleetLedgerPersistedEvent) -> None:
        rows_at_final_save[event.fleet_turn] = held_dag.row(event.fleet_turn)
        if event.fleet_turn - 1 in callbacks.held:
            callbacks.release(event.fleet_turn - 1)
        callbacks.hold(event)

    monkeypatch.setattr(held_dag.dag.fleet, "on_ledger_persisted", release_the_last_then_hold)
    held_dag.submit(FLEET_ANALYTIC_ID, open_turn)
    held_dag.run_until_settled()
    callbacks.release(open_turn)
    held_dag.run_until_settled()
    assert callbacks.held == {}
    return rows_at_final_save


def test_a_walk_leaves_every_turn_a_row_solved_from_its_final_prior_fleet(
    held_dag, sample_turn, monkeypatch
):
    first_reliable_turn = sample_turn.settings.acceleratedturns
    held_dag.store_old_rows(*range(1, STREAM_TURN + 1))

    rows_at_final_save = _walk_releasing_each_callback_at_the_next_save(
        held_dag, STREAM_TURN, monkeypatch
    )

    for turn in range(first_reliable_turn + 1, STREAM_TURN + 1):
        assert held_dag.has_final_ledger(turn)
        assert held_dag.is_row_new(turn), f"row {turn} is {held_dag.row(turn)}"
        assert rows_at_final_save[turn] == held_dag.row(turn)
        assert held_dag.solves_at(turn) == [_Solve(turn, held_dag.final_ledger_records(turn - 1))]


@pytest.fixture
def window_dag(sample_turn, monkeypatch) -> Iterator[ProductionDag]:
    """The production DAG of a game whose first reliable turn is the stream turn."""
    yield from build_production_dag(sample_turn, monkeypatch, accelerated_turns=STREAM_TURN)


def test_a_walk_inside_the_accelerated_window_closes_from_the_first_reliable_turns_row(
    window_dag, monkeypatch
):
    """That row holds the turn before's result, so the turn before gets no row of its own."""
    first_reliable_row = open_stream(window_dag, SCORES_ANALYTIC_ID)
    settle(window_dag, first_reliable_row)
    first_reliable_row.end(window_dag)
    held_dag = _hold_callbacks(window_dag, monkeypatch)
    held_dag.store_old_rows(*range(1, STREAM_TURN))

    _walk_releasing_each_callback_at_the_next_save(held_dag, PRIOR_TURN, monkeypatch)

    assert held_dag.row(PRIOR_TURN) is None
    assert window_dag.scope(SCORES_ANALYTIC_ID, PRIOR_TURN) not in window_dag.orchestrator.nodes
    assert held_dag.has_final_ledger(PRIOR_TURN)


# --- The put_ledger rules ---


PLAYER_ID = 8
FIRST_RELIABLE_TURN = 3


@dataclass(frozen=True)
class _Saves:
    """Fleet ledgers and scores rows on one backend, wired as production wires them.

    Ledgers are saved with their callback deferred and never run, so what a save
    does to a row it does itself.
    """

    backend: FailingDeleteBackend
    fleet: FleetSnapshotPersistenceService
    rows: InferenceRowPersistenceService

    def save_ledger(
        self, persisted: PersistedFleetLedger, *, turn: int = PRIOR_TURN, **options: object
    ) -> None:
        self.fleet.put_ledger(
            GAME_ID,
            PERSPECTIVE,
            turn,
            PLAYER_ID,
            persisted,
            defer_ledger_persisted_notification=True,
            **options,
        )

    def store_row(self, turn: int = STREAM_TURN) -> None:
        self.rows.put_row_without_notify(GAME_ID, PERSPECTIVE, turn, PLAYER_ID, OLD_ROW)

    def has_row(self, turn: int = STREAM_TURN) -> bool:
        return self.rows.get_row(GAME_ID, PERSPECTIVE, turn, PLAYER_ID) is not None


def _wire_invalidation(
    rows: InferenceRowPersistenceService,
    fleet: FleetSnapshotPersistenceService,
    settings: GameSettings,
) -> None:
    InferenceInvalidationService(
        rows,
        fleet_persistence=fleet,
        stored_turn_facts=SettingsOnlyTurnFacts(fixed_turn_settings(settings)),
    ).wire_scores_invalidation_to_fleet_persistence()


@pytest.fixture
def saves(sample_turn) -> _Saves:
    backend = FailingDeleteBackend()
    fleet = FleetSnapshotPersistenceService(backend)
    rows = InferenceRowPersistenceService(backend)
    settings = replace(sample_turn.settings, acceleratedturns=FIRST_RELIABLE_TURN)
    _wire_invalidation(rows, fleet, settings)
    return _Saves(backend, fleet, rows)


def _approximate_ledger() -> PersistedFleetLedger:
    return PersistedFleetLedger(ledger=FleetAcquisitionLedger(player_id=PLAYER_ID))


def test_the_row_is_gone_when_the_ledger_file_is_written(saves, monkeypatch):
    saves.store_row()
    ledger_key = saves.fleet.ledger_key(GAME_ID, PERSPECTIVE, PRIOR_TURN, PLAYER_ID)
    had_row_at_write: list[bool] = []
    put = saves.backend.put

    def record_ledger_write(key: str, value: object) -> None:
        if key == ledger_key:
            had_row_at_write.append(saves.has_row())
        put(key, value)

    monkeypatch.setattr(saves.backend, "put", record_ledger_write)

    saves.save_ledger(final_fleet_ledger(PLAYER_ID))

    assert had_row_at_write == [False]


def test_an_approximate_save_leaves_the_row(saves):
    saves.store_row()

    saves.save_ledger(_approximate_ledger())

    assert saves.has_row()


def test_a_final_rewrite_at_the_same_generation_and_version_leaves_the_row(saves):
    saves.save_ledger(final_fleet_ledger(PLAYER_ID))
    saves.store_row()

    saves.save_ledger(final_fleet_ledger(PLAYER_ID))

    assert saves.has_row()


@pytest.mark.parametrize(
    "refusing_options",
    [{"expected_player_epoch": 1}, {"intent": FleetLedgerWriteIntent.REPLACE_NON_FINAL}],
    ids=["stale-epoch", "stored-ledger-is-final"],
)
def test_a_refused_save_leaves_the_row(saves, refusing_options):
    saves.save_ledger(final_fleet_ledger(PLAYER_ID))
    saves.store_row()

    with pytest.raises(DiscardedWorkRefused):
        saves.save_ledger(final_fleet_ledger(PLAYER_ID), evidence_generation=7, **refusing_options)

    assert saves.has_row()


def test_a_failed_drop_fails_the_save_and_leaves_the_old_ledger(saves):
    saves.save_ledger(_approximate_ledger())
    saves.store_row()
    saves.backend.failing_key = saves.rows.row_store_key(
        GAME_ID, PERSPECTIVE, STREAM_TURN, PLAYER_ID
    )

    with pytest.raises(RowsSupersededPartially):
        saves.save_ledger(final_fleet_ledger(PLAYER_ID))

    stored = saves.fleet.peek_ledger(GAME_ID, PERSPECTIVE, PRIOR_TURN, PLAYER_ID)
    assert stored is not None and not stored.provenance.is_final
    assert (
        saves.fleet.turn_invalidation_generation(GAME_ID, PERSPECTIVE, PLAYER_ID, PRIOR_TURN) == 0
    )


def test_a_save_below_the_first_reliable_turn_leaves_that_turns_row(saves):
    saves.store_row(FIRST_RELIABLE_TURN)

    saves.save_ledger(final_fleet_ledger(PLAYER_ID), turn=FIRST_RELIABLE_TURN - 1)

    assert saves.has_row(FIRST_RELIABLE_TURN)


@dataclass(frozen=True)
class _ScoresSaveUnderWay:
    """A scores save at the epoch of the stored prior ledger, and that ledger's replacement."""

    ladder: ShellLadder
    guard: ScoresEpochPersistGuard
    replace_prior_ledger: Callable[[], None]

    def write_row(self) -> None:
        scope = self.ladder.scope
        self.ladder.persistence.put_row_without_notify(
            GAME_ID, scope.perspective, scope.turn, self.ladder.player_id, OLD_ROW
        )


@pytest.fixture
def scores_save(ladder) -> _ScoresSaveUnderWay:
    fleet = fleet_persistence(ladder.ctx)
    _wire_invalidation(ladder.persistence, fleet, ladder.sample_turn.settings)
    fleet.on_ledger_persisted = None
    epoch = SCORES_PERSISTENCE_POLICY.invalidation_generation(ladder.ctx, ladder.scope)
    return _ScoresSaveUnderWay(
        ladder=ladder,
        guard=ScoresEpochPersistGuard(ctx=ladder.ctx, scope=ladder.scope, epoch=epoch),
        replace_prior_ledger=ladder.superseding_prior_fleet_ledger_write(),
    )


def test_a_row_written_while_the_ledger_save_waits_is_dropped_by_it(scores_save):
    with scores_save.guard.admitted():
        worker, replaced = scores_save.ladder.start_on_worker(scores_save.replace_prior_ledger)
        assert not replaced.wait(timeout=0.2)
        scores_save.write_row()
    worker.join(timeout=5)

    assert replaced.is_set()
    assert scores_save.ladder.persisted_summary() is None


def test_a_row_solved_before_the_ledger_save_is_refused_after_it(scores_save):
    scores_save.replace_prior_ledger()

    with pytest.raises(DiscardedWorkRefused), scores_save.guard.admitted():
        scores_save.write_row()

    assert scores_save.ladder.persisted_summary() is None
