"""A stored scores row that a real scoreboard stream solves again (a re-run).

Production DAG (``production_dag_harness``) helpers. The harness solves at the
default level, so a stream re-runs a row stored as ``CUT_OFF``, below that level.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import pytest
from api.analytics.military_score_inference.search_effort import RowSearchEffort
from api.analytics.scores import compute_orchestration
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.models.search_effort_level import SearchEffortLevel
from api.serialization.inference_row_persistence import PersistedInferenceRow
from api.services.inference_row_persistence_service import RerunPersist

from tests.production_dag_harness import STREAM_TURN, ProductionDag
from tests.production_dag_streams import OpenStream, open_stream, run_until, settle
from tests.turn_stored_harness_helpers import GAME_ID, PERSPECTIVE

CUT_OFF = RowSearchEffort(SearchEffortLevel.FAST, is_cut_off=True)


@dataclass
class StoredRowStream:
    """The production DAG with a stored row, and the scoreboard stream opened on its turn."""

    dag: ProductionDag
    monkeypatch: pytest.MonkeyPatch
    turn: int = STREAM_TURN
    stream: OpenStream | None = None

    @property
    def scope(self):
        return self.dag.scope(SCORES_ANALYTIC_ID, self.turn)

    @property
    def node(self):
        return self.dag.orchestrator.nodes[self.scope]

    def stored_row(self) -> PersistedInferenceRow | None:
        return self.dag.scores_rows.get_row(GAME_ID, PERSPECTIVE, self.turn, self.dag.player_id)

    def store_row(self, summary: str, effort: RowSearchEffort, **evidence: object) -> None:
        """Replace the stored row; ``evidence`` fields make it another answer."""
        stored = self.stored_row()
        assert stored is not None
        self.dag.scores_rows.put_row_without_notify(
            GAME_ID,
            PERSPECTIVE,
            self.turn,
            self.dag.player_id,
            replace(stored, summary=summary, search_effort=effort, **evidence),
        )

    def delete_row(self) -> None:
        self.dag.scores_rows.delete_row(GAME_ID, PERSPECTIVE, self.turn, self.dag.player_id)

    def mark(self):
        return self.dag.fleet.evidence_mark(GAME_ID, PERSPECTIVE, self.dag.player_id)

    def open_and_hold(self, *, is_rerun: bool = True) -> OpenStream:
        """Open a stream and run everything but the row's own solve, which stays queued.

        Returns once the stream has submitted its row. A running node alone does not
        show that: it can be running for an earlier stream. The stream must have admitted
        the row as a re-run, or not, as ``is_rerun`` says.
        """
        stream = open_stream(self.dag, SCORES_ANALYTIC_ID, turn=self.turn)
        self.stream = stream
        run_until(
            self.dag,
            lambda: (
                any(event.get("type") == "work_accepted" for event in stream.events)
                and self.node.state == "running"
            ),
            hold=lambda scope, _step: scope == self.scope,
        )
        assert self.node.runs_when_satisfied is is_rerun
        return stream

    def fail_the_solve(self, error: Exception) -> None:
        def fail(*_args, **_kwargs):
            raise error

        self.monkeypatch.setattr(compute_orchestration, "run_inference_tier_job", fail)

    def finish(self) -> list[dict[str, object]]:
        """Settle the stream, end it, and return its terminals."""
        assert self.stream is not None
        settle(self.dag, self.stream)
        self.stream.end(self.dag)
        return self.terminals()

    def terminals(self) -> list[dict[str, object]]:
        assert self.stream is not None
        return [event for event in self.stream.events if event.get("type") in {"complete", "error"}]


def cut_every_search_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make each solve from now on end as one its limits cut off."""
    solve = compute_orchestration.run_inference_tier_job

    def solve_and_cut_off(run, callbacks):
        outcome = solve(run, callbacks)
        run.ladder.ladder_state.search_cut_off = True
        return outcome

    monkeypatch.setattr(compute_orchestration, "run_inference_tier_job", solve_and_cut_off)


@dataclass(frozen=True)
class SavedRow:
    """A row one solve saved, and how its persist was reported."""

    turn: int
    player_id: int
    rerun: RerunPersist | None


def record_saves(dag: ProductionDag, monkeypatch) -> list[SavedRow]:
    """Record each row a solve saves from now on, in order."""
    follow_up = dag.scores_rows.on_row_persisted
    assert follow_up is not None
    saves: list[SavedRow] = []

    def on_row_persisted(game_id, perspective, host_turn, player_id, *, rerun, **report) -> None:
        saves.append(SavedRow(host_turn, player_id, rerun))
        follow_up(game_id, perspective, host_turn, player_id, rerun=rerun, **report)

    monkeypatch.setattr(dag.scores_rows, "on_row_persisted", on_row_persisted)
    return saves
