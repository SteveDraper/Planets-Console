"""A save that stalls while a newer run solves and saves the same scores row.

Real scores streams on the production DAG. A row is solved at Balanced, and its save is
held on a worker thread. The scoreboard is reopened at Thorough and the row's run is
replaced, so the held save belongs to a run that no longer holds the scope.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from dataclasses import dataclass, replace

import pytest
from api.analytics.military_score_inference.inference_row_runner import TierJobRowComplete
from api.analytics.military_score_inference.search_effort import RowSearchEffort, SearchEffortLevel
from api.analytics.scores import compute_orchestration
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID

from tests.production_dag_harness import (
    STREAM_TURN,
    WAIT_SECONDS,
    ProductionDag,
    build_production_dag,
    wait_until,
)
from tests.production_dag_streams import OpenStream, open_stream, settle
from tests.scores_held_worker_helpers import WorkerGate
from tests.scores_rerun_helpers import CUT_OFF, SavedRow, StoredRowStream, record_saves
from tests.turn_stored_harness_helpers import GAME_ID, PERSPECTIVE


@pytest.fixture
def dag(sample_turn, monkeypatch) -> Iterator[ProductionDag]:
    yield from build_production_dag(sample_turn, monkeypatch)


@pytest.fixture
def row(dag, monkeypatch) -> StoredRowStream:
    """The stream turn's row, stored by a stream that has ended.

    From here on, a solved row's summary is the level it was solved at.
    """
    first = open_stream(dag, SCORES_ANALYTIC_ID)
    settle(dag, first)
    first.end(dag)
    solve = compute_orchestration.run_inference_tier_job

    def solve_naming_the_level(run, callbacks):
        outcome = solve(run, callbacks)
        if not isinstance(outcome, TierJobRowComplete):
            return outcome
        row_complete = outcome.row_complete
        wire_payload = replace(row_complete.wire_payload, summary=run.search_effort_level.value)
        return replace(outcome, row_complete=replace(row_complete, wire_payload=wire_payload))

    monkeypatch.setattr(compute_orchestration, "run_inference_tier_job", solve_naming_the_level)
    return StoredRowStream(dag, monkeypatch)


@dataclass
class HeldSave:
    """The older run's save, held on ``worker`` until ``release``."""

    gate: WorkerGate
    worker: threading.Thread

    def release(self) -> None:
        assert self.worker.is_alive(), "the held save went on before its release"
        self.gate.release.set()
        self.worker.join(timeout=WAIT_SECONDS)
        assert not self.worker.is_alive()


def _start_row(row: StoredRowStream, level: SearchEffortLevel, *, is_rerun: bool) -> OpenStream:
    """Open the scoreboard at ``level`` on a cut-off row or on none, and queue its solve."""
    if is_rerun:
        row.store_row("cut off", CUT_OFF)
    else:
        row.delete_row()
    row.dag.search_effort_level = level
    return row.open_and_hold(is_rerun=is_rerun)


def _solve_and_hold_the_save_before_the_lock(row: StoredRowStream, monkeypatch) -> HeldSave:
    """Solve the queued row on a worker, which waits as its save enters the row service."""
    gate = WorkerGate(hold_seconds=WAIT_SECONDS)
    rows = row.dag.scores_rows
    save = rows.persist_row_complete_guarded

    def hold_the_first_save(*args, **kwargs) -> None:
        if not gate.held.is_set():
            gate.hold()
        save(*args, **kwargs)

    monkeypatch.setattr(rows, "persist_row_complete_guarded", hold_the_first_save)
    worker = threading.Thread(target=row.dag.run_recorded, daemon=True)
    worker.start()
    assert gate.held.wait(WAIT_SECONDS)
    return HeldSave(gate, worker)


def _reopen(row: StoredRowStream, stream: OpenStream, level: SearchEffortLevel) -> OpenStream:
    """Close the scoreboard, open it at ``level``, and replace the run whose save is held."""
    dag = row.dag
    stream.end(dag)
    dag.search_effort_level = level
    reopened = open_stream(dag, SCORES_ANALYTIC_ID)
    wait_until(lambda: dag.player_id in dag.controller.scheduled_rows)
    dag.controller.reschedule_player(dag.player_id)
    return reopened


def _fleet_evidence(row: StoredRowStream) -> tuple[object, ...]:
    """The player's evidence mark and every stored ledger."""
    fleet = row.dag.fleet
    return (
        row.mark(),
        *(
            fleet.peek_ledger(GAME_ID, PERSPECTIVE, turn, row.dag.player_id)
            for turn in range(1, STREAM_TURN + 1)
        ),
    )


@pytest.mark.parametrize("is_rerun", [True, False], ids=["re-run", "first-solve"])
def test_a_save_held_before_the_lock_writes_nothing_after_a_newer_run_has_saved(
    row, monkeypatch, is_rerun
) -> None:
    dag = row.dag
    stream = _start_row(row, SearchEffortLevel.BALANCED, is_rerun=is_rerun)
    saves: list[SavedRow] = record_saves(dag, monkeypatch)
    held = _solve_and_hold_the_save_before_the_lock(row, monkeypatch)
    reopened = _reopen(row, stream, SearchEffortLevel.THOROUGH)
    settle(dag, reopened)
    saved_row = row.stored_row()
    assert saved_row is not None and saved_row.search_effort.level is SearchEffortLevel.THOROUGH
    evidence = _fleet_evidence(row)

    held.release()
    settle(dag, reopened)
    reopened.end(dag)

    assert row.stored_row() == saved_row
    assert [saved.turn for saved in saves] == [STREAM_TURN]
    assert _fleet_evidence(row) == evidence
    assert reopened.settled_row().terminal["summary"] == saved_row.summary == "thorough"


@pytest.mark.parametrize("stored_level", [SearchEffortLevel.BALANCED, SearchEffortLevel.FAST])
def test_a_rerun_saves_over_a_row_stored_at_its_level_or_lower_while_it_solved(
    row, monkeypatch, stored_level
) -> None:
    _start_row(row, SearchEffortLevel.BALANCED, is_rerun=True)
    saves = record_saves(row.dag, monkeypatch)
    solve = compute_orchestration.run_inference_tier_job

    def store_then_solve(run, callbacks):
        row.store_row("stored while it solved", RowSearchEffort(stored_level, is_cut_off=False))
        return solve(run, callbacks)

    monkeypatch.setattr(compute_orchestration, "run_inference_tier_job", store_then_solve)

    terminals = row.finish()

    assert row.stored_row().summary == terminals[-1]["summary"] == "balanced"
    assert [saved.turn for saved in saves] == [STREAM_TURN]
