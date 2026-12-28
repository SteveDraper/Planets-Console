"""How a scoreboard stream submits a run that improves a stored row, and shows it failing.

Real scores streams on the production DAG. The row is solved once, then marked as
cut off. The next stream schedules it with the session's ``improves_stored_row``
set directly.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace

import pytest
from api.analytics.fleet.evidence_mark_store import FleetEvidenceMarkStore
from api.analytics.military_score_inference import inference_table_stream_controller
from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
from api.analytics.military_score_inference.inference_table_stream_controller import (
    InferenceTableStreamController,
)
from api.analytics.military_score_inference.search_effort import RowSearchEffort, SearchEffortLevel
from api.analytics.scores import compute_orchestration
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute.submission_open import SubmissionOpen
from api.exceptions import CoreAPIError
from api.serialization.inference_row_persistence import PersistedInferenceRow

from tests.production_dag_harness import (
    STREAM_TURN,
    ProductionDag,
    build_production_dag,
    wait_until,
)
from tests.production_dag_streams import OpenStream, open_stream, run_until, settle
from tests.turn_stored_harness_helpers import GAME_ID, PERSPECTIVE

CUT_OFF = RowSearchEffort(SearchEffortLevel.FAST, is_cut_off=True)
FINISHED = RowSearchEffort(SearchEffortLevel.THOROUGH, is_cut_off=False)


class _SolveFailed(RuntimeError):
    pass


@pytest.fixture
def dag(sample_turn, monkeypatch) -> Iterator[ProductionDag]:
    yield from build_production_dag(sample_turn, monkeypatch)


@dataclass
class StoredRowStream:
    """The production DAG with a stored row that every new stream schedules anyway."""

    dag: ProductionDag
    monkeypatch: pytest.MonkeyPatch
    stream: OpenStream | None = None
    is_schedule_forced: bool = False

    @property
    def scope(self):
        return self.dag.scope(SCORES_ANALYTIC_ID, STREAM_TURN)

    @property
    def node(self):
        return self.dag.orchestrator.nodes[self.scope]

    def stored_row(self) -> PersistedInferenceRow | None:
        return self.dag.scores_rows.get_row(GAME_ID, PERSPECTIVE, STREAM_TURN, self.dag.player_id)

    def store_row(self, summary: str, effort: RowSearchEffort) -> None:
        stored = self.stored_row()
        assert stored is not None
        self.dag.scores_rows.put_row_without_notify(
            GAME_ID,
            PERSPECTIVE,
            STREAM_TURN,
            self.dag.player_id,
            replace(stored, summary=summary, search_effort=effort),
        )

    def delete_row(self) -> None:
        self.dag.scores_rows.delete_row(GAME_ID, PERSPECTIVE, STREAM_TURN, self.dag.player_id)

    def mark(self):
        return self.dag.fleet.evidence_mark(GAME_ID, PERSPECTIVE, self.dag.player_id)

    def schedule_stored_row(self, *, improves_stored_row: bool) -> None:
        """Make each stream schedule the stored row, with its session's flag set as given."""
        self.is_schedule_forced = True
        real_resolve = InferenceTableStreamController.resolve_row_admission
        real_plan = inference_table_stream_controller.build_inference_row_plan

        def build_plan(**fields):
            plan = real_plan(**fields)
            plan.session.improves_stored_row = improves_stored_row
            return plan

        def resolve(controller, player_id, *, force_schedule=False):
            return real_resolve(
                controller, player_id, force_schedule=force_schedule or self.is_schedule_forced
            )

        self.monkeypatch.setattr(
            inference_table_stream_controller, "build_inference_row_plan", build_plan
        )
        self.monkeypatch.setattr(InferenceTableStreamController, "resolve_row_admission", resolve)

    def open_and_hold(self) -> OpenStream:
        """Open a stream and run everything but the row's own solve, which stays queued."""
        self.stream = open_stream(self.dag, SCORES_ANALYTIC_ID)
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


@pytest.fixture
def row(dag, monkeypatch) -> StoredRowStream:
    """The stream turn's row, solved once by a stream that has ended, now stored as cut off."""
    first = open_stream(dag, SCORES_ANALYTIC_ID)
    settle(dag, first)
    first.end(dag)
    stored = StoredRowStream(dag, monkeypatch)
    stored.store_row("cut off", CUT_OFF)
    dag.executed_steps.clear()
    return stored


def _log_records_of(caplog, error: Exception) -> list[object]:
    return [record for record in caplog.records if record.exc_info and record.exc_info[1] is error]


# --- The submit ---


@pytest.mark.parametrize("has_mark", [True, False], ids=["marked", "no-mark"])
@pytest.mark.parametrize("backfill_enabled", [True, False], ids=["backfill-on", "backfill-off"])
def test_a_rerun_is_submitted_past_its_stored_row_and_outside_the_walk(
    row, backfill_enabled, has_mark
) -> None:
    row.dag.set_backfill_earlier_turns(backfill_enabled)
    if not has_mark:
        row.dag.game.storage.delete(
            FleetEvidenceMarkStore.key(GAME_ID, PERSPECTIVE, row.dag.player_id)
        )
    mark = row.mark()
    row.schedule_stored_row(improves_stored_row=True)

    row.open_and_hold()

    assert row.node.runs_when_satisfied is True
    assert row.node.submission_open == SubmissionOpen(
        open_turn=STREAM_TURN, backfill_earlier_turns=False, on_walk=False
    )
    assert row.dag.is_mark_stored() is has_mark
    assert row.mark() == mark
    assert row.dag.executed_steps == []


def test_an_ordinary_run_keeps_the_games_backfill_choice(row) -> None:
    row.schedule_stored_row(improves_stored_row=False)
    row.delete_row()

    row.open_and_hold()

    assert row.node.runs_when_satisfied is False
    assert row.node.submission_open.backfill_earlier_turns is True


def test_a_rerun_overtaken_by_a_better_row_paints_that_row_without_solving(row) -> None:
    row.fail_the_solve(AssertionError("the re-run solved"))
    row.schedule_stored_row(improves_stored_row=True)
    row.open_and_hold()
    row.store_row("saved at a higher level", FINISHED)
    # Admission finishes a row that no level can improve from storage.
    row.is_schedule_forced = False

    terminals = row.finish()

    assert {(event["type"], event["summary"]) for event in terminals} == {
        ("complete", "saved at a higher level")
    }
    assert row.stored_row().summary == "saved at a higher level"


# --- A failed solve ---


@pytest.mark.parametrize(
    "error",
    [_SolveFailed("solver broke"), CoreAPIError("the client may read this")],
    ids=["withheld-message", "client-message"],
)
def test_a_failed_rerun_repaints_the_stored_row_and_logs_once(row, caplog, error) -> None:
    row.fail_the_solve(error)
    row.schedule_stored_row(improves_stored_row=True)
    row.open_and_hold()

    terminals = row.finish()

    assert row.node.state == "failed"
    assert [(event["type"], event["summary"]) for event in terminals] == [("complete", "cut off")]
    assert "evidenceGaps" in terminals[0]
    assert row.stored_row().summary == "cut off"
    assert len(_log_records_of(caplog, error)) == 1


@pytest.mark.parametrize("improves_stored_row", [True, False], ids=["row-deleted", "ordinary-run"])
def test_a_failure_with_nothing_to_repaint_shows_its_error(
    row, caplog, improves_stored_row
) -> None:
    """A re-run whose stored row is gone, and any run that is not a re-run."""
    error = _SolveFailed("solver broke")
    row.fail_the_solve(error)
    row.schedule_stored_row(improves_stored_row=improves_stored_row)
    row.delete_row()
    row.open_and_hold()

    terminals = row.finish()

    assert [(event["type"], event["detail"]) for event in terminals] == [
        ("error", "Inference tier solve failed")
    ]
    assert len(_log_records_of(caplog, error)) == 1


def test_a_failed_rerun_whose_stored_row_cannot_be_read_shows_its_error(row) -> None:
    row.fail_the_solve(_SolveFailed("solver broke"))
    row.schedule_stored_row(improves_stored_row=True)
    row.open_and_hold()
    rows = row.dag.scores_rows
    key = rows.row_store_key(GAME_ID, PERSPECTIVE, STREAM_TURN, row.dag.player_id)
    row.dag.game.storage.put(key, "not a row")

    terminals = row.finish()

    assert [event["type"] for event in terminals] == ["error"]


# --- A failed submit ---


@pytest.mark.allows_contained_callback_errors
@pytest.mark.parametrize("fails_on_the_lane", [False, True], ids=["caller", "lane"])
@pytest.mark.parametrize(
    "error",
    [_SolveFailed("submit broke"), CoreAPIError("the client may read this")],
    ids=["withheld-message", "client-message"],
)
def test_a_rerun_whose_submit_fails_repaints_the_stored_row_and_logs_once(
    row, caplog, fails_on_the_lane, error
) -> None:
    row.schedule_stored_row(improves_stored_row=True)
    stream = row.open_and_hold()

    def fail_submit(_scheduler, binding, _root_scope, **_kwargs) -> None:
        if fails_on_the_lane:
            binding.orchestrator.observers.require_turn_fetch_permit()
        raise error

    row.monkeypatch.setattr(InferenceRowScheduler, "_submit_tier_solve", fail_submit)
    row.dag.controller.reschedule_player(row.dag.player_id)
    wait_until(lambda: bool(row.terminals()))
    stream.end(row.dag)

    assert [(event["type"], event["summary"]) for event in row.terminals()] == [
        ("complete", "cut off")
    ]
    assert row.stored_row().summary == "cut off"
    assert len(_log_records_of(caplog, error)) == 1


# --- A cancelled re-run ---


def test_a_cancelled_rerun_paints_no_error_and_keeps_the_stored_row(row) -> None:
    row.schedule_stored_row(improves_stored_row=True)
    stream = row.open_and_hold()

    row.dag.controller.cancel_player_row(row.dag.player_id)
    wait_until(lambda: row.node.state == "failed")
    row.dag.run_recorded()
    stream.end(row.dag)

    assert row.terminals() == []
    assert row.stored_row().summary == "cut off"
