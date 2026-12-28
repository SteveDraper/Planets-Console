"""A stored scores row that a real scoreboard stream solves again (a re-run).

Production DAG (``production_dag_harness``) helpers. The test sets the session's
``improves_stored_row`` itself, on the runs its turn's streams start.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import pytest
from api.analytics.military_score_inference import inference_table_stream_controller
from api.analytics.military_score_inference.inference_table_stream_controller import (
    InferenceTableStreamController,
)
from api.analytics.military_score_inference.search_effort import RowSearchEffort, SearchEffortLevel
from api.analytics.scores import compute_orchestration
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.serialization.inference_row_persistence import PersistedInferenceRow

from tests.production_dag_harness import STREAM_TURN, ProductionDag
from tests.production_dag_streams import OpenStream, open_stream, run_until, settle
from tests.turn_stored_harness_helpers import GAME_ID, PERSPECTIVE

CUT_OFF = RowSearchEffort(SearchEffortLevel.FAST, is_cut_off=True)


@dataclass
class StoredRowStream:
    """The production DAG with a stored row that its turn's new streams schedule anyway."""

    dag: ProductionDag
    monkeypatch: pytest.MonkeyPatch
    turn: int = STREAM_TURN
    stream: OpenStream | None = None
    is_schedule_forced: bool = False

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

    def schedule_stored_row(self, *, improves_stored_row: bool) -> None:
        """Make the turn's streams schedule the stored row, with its session's flag set as given.

        Clear ``is_schedule_forced`` to give later admissions back their own decision.
        """
        self.is_schedule_forced = True
        real_resolve = InferenceTableStreamController.resolve_row_admission
        real_plan = inference_table_stream_controller.build_inference_row_plan

        def build_plan(**fields):
            plan = real_plan(**fields)
            if self._is_forced_at(plan.session.turn_number):
                plan.session.improves_stored_row = improves_stored_row
            return plan

        def resolve(controller, player_id, *, force_schedule=False):
            return real_resolve(
                controller,
                player_id,
                force_schedule=force_schedule or self._is_forced_at(controller.scope.turn_number),
            )

        self.monkeypatch.setattr(
            inference_table_stream_controller, "build_inference_row_plan", build_plan
        )
        self.monkeypatch.setattr(InferenceTableStreamController, "resolve_row_admission", resolve)

    def _is_forced_at(self, turn: int) -> bool:
        return self.is_schedule_forced and turn == self.turn

    def open_and_hold(self) -> OpenStream:
        """Open a stream and run everything but the row's own solve, which stays queued."""
        self.stream = open_stream(self.dag, SCORES_ANALYTIC_ID, turn=self.turn)
        run_until(
            self.dag,
            lambda: self.node.state == "running",
            hold=lambda scope, _step: scope == self.scope,
        )
        return self.stream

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
