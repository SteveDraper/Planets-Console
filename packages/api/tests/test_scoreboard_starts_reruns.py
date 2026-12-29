"""When opening a scoreboard solves a stored row again, and at which search effort level.

Real streams on the production DAG. Every row starts out solved and saved. A test gives
the stored rows the effort it needs, sets the game's level and opens a table.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace

import pytest
from api.analytics.export_types import ExportScope, ExportScopeOverrides
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.military_score_inference.inference_admission import (
    resolve_inference_admission_skip,
)
from api.analytics.military_score_inference.inference_row_runner import TierJobContinue
from api.analytics.military_score_inference.search_effort import RowSearchEffort
from api.analytics.scores import compute_orchestration
from api.analytics.scores.exports import ensure_scores_export
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.analytics.turn_roster import iter_turn_players
from api.compute.export_ensure import admit_export_scope_at_background
from api.compute.submission_open import SubmissionOpen
from api.models.search_effort_level import SearchEffortLevel
from api.serialization.inference_row_persistence import PersistedInferenceRow

from tests.production_dag_harness import (
    STREAM_TURN,
    ProductionDag,
    build_production_dag,
    wait_until,
)
from tests.production_dag_streams import (
    OpenStream,
    is_compute_settled,
    is_settled,
    open_stream,
    run_until,
    settle,
)
from tests.scores_rerun_helpers import (
    CUT_OFF,
    SavedRow,
    StoredRowStream,
    cut_every_search_off,
    record_saves,
)
from tests.turn_stored_harness_helpers import GAME_ID, PERSPECTIVE

FAST, BALANCED, THOROUGH = SearchEffortLevel
PRIOR_TURN = STREAM_TURN - 1


@pytest.fixture
def dag(sample_turn, monkeypatch) -> Iterator[ProductionDag]:
    yield from build_production_dag(sample_turn, monkeypatch)


@pytest.fixture
def row(dag, monkeypatch) -> StoredRowStream:
    """The stream turn's row, solved once by a stream that has ended."""
    first = open_stream(dag, SCORES_ANALYTIC_ID)
    settle(dag, first)
    first.end(dag)
    dag.executed_steps.clear()
    return StoredRowStream(dag, monkeypatch)


@pytest.fixture
def saves(row, monkeypatch) -> list[SavedRow]:
    """The rows saved after ``row`` was."""
    return record_saves(row.dag, monkeypatch)


def _scores_turns_run(dag: ProductionDag) -> set[int]:
    return {
        scope.turn for scope, _step in dag.executed_steps if scope.analytic_id == SCORES_ANALYTIC_ID
    }


# --- Which rows a level solves again ---


FAST_CUT_OFF, BALANCED_CUT_OFF, THOROUGH_CUT_OFF = (
    RowSearchEffort(level, is_cut_off=True) for level in SearchEffortLevel
)
FAST_FINISHED = RowSearchEffort(FAST, is_cut_off=False)
NO_SEARCH = None


@dataclass(frozen=True)
class Scoreboard:
    """The stream turn's scoreboard, showing the two players whose builds are inferred."""

    dag: ProductionDag
    player_ids: tuple[int, ...]

    def stored(self, player_id: int) -> PersistedInferenceRow:
        stored = self.dag.scores_rows.get_row(GAME_ID, PERSPECTIVE, STREAM_TURN, player_id)
        assert stored is not None
        return stored

    def store_efforts(self, efforts: tuple[RowSearchEffort | None, ...]) -> None:
        """Give each player's stored row its effort, in ``player_ids`` order."""
        for player_id, effort in zip(self.player_ids, efforts, strict=True):
            self.dag.scores_rows.put_row_without_notify(
                GAME_ID,
                PERSPECTIVE,
                STREAM_TURN,
                player_id,
                replace(self.stored(player_id), summary="stored", search_effort=effort),
            )

    def open(self) -> OpenStream:
        """Open the scoreboard, settle it until every row shows a terminal, and end it."""
        stream = open_stream(self.dag, SCORES_ANALYTIC_ID, player_ids=self.player_ids)

        def finished_players() -> set[object]:
            return {event["playerId"] for event in stream.events if event.get("type") == "complete"}

        run_until(
            self.dag,
            lambda: finished_players() == set(self.player_ids) and is_settled(self.dag, stream),
        )
        stream.end(self.dag)
        return stream


@pytest.fixture
def scoreboard(dag) -> Scoreboard:
    """The scoreboard after its first opening has solved and saved every row."""
    turn = dag.game.turns.turn_at(STREAM_TURN)
    roster = {player.id for player in iter_turn_players(turn)}
    load_turn = dag.game.query_context(STREAM_TURN).load_turn
    built = Scoreboard(
        dag,
        tuple(
            score.ownerid
            for score in turn.scores
            if score.ownerid in roster
            and resolve_inference_admission_skip(
                turn, score.ownerid, perspective=PERSPECTIVE, load_scoreboard_turn=load_turn
            )
            is None
        ),
    )
    built.open()
    dag.executed_steps.clear()
    return built


@pytest.mark.parametrize("backfill_enabled", [True, False], ids=["backfill-on", "backfill-off"])
@pytest.mark.parametrize(
    ("efforts", "level", "solved_efforts"),
    [
        ((FAST_CUT_OFF, BALANCED_CUT_OFF), FAST, ()),
        ((FAST_CUT_OFF, BALANCED_CUT_OFF), BALANCED, (FAST_CUT_OFF,)),
        ((FAST_CUT_OFF, BALANCED_CUT_OFF), THOROUGH, (FAST_CUT_OFF, BALANCED_CUT_OFF)),
        ((BALANCED_CUT_OFF, THOROUGH_CUT_OFF), THOROUGH, (BALANCED_CUT_OFF,)),
        ((BALANCED_CUT_OFF, FAST_FINISHED), THOROUGH, (BALANCED_CUT_OFF,)),
        ((BALANCED_CUT_OFF, NO_SEARCH), THOROUGH, (BALANCED_CUT_OFF,)),
    ],
)
def test_a_scoreboard_solves_again_only_the_rows_cut_off_below_its_level(
    scoreboard, monkeypatch, efforts, level, solved_efforts, backfill_enabled
) -> None:
    dag = scoreboard.dag
    scoreboard.store_efforts(efforts)
    before = {player_id: scoreboard.stored(player_id) for player_id in scoreboard.player_ids}
    dag.set_backfill_earlier_turns(backfill_enabled)
    dag.search_effort_level = level
    saves = record_saves(dag, monkeypatch)

    stream = scoreboard.open()

    solved_players = {
        player_id for player_id, stored in before.items() if stored.search_effort in solved_efforts
    }
    assert sorted(saved.player_id for saved in saves) == sorted(solved_players)
    assert all(saved.rerun is not None for saved in saves)
    assert {scope.player_id for scope, _step in dag.executed_steps} == solved_players
    for player_id, stored_before in before.items():
        stored = scoreboard.stored(player_id)
        shown = [
            event["summary"]
            for event in stream.events
            if event.get("type") in {"stored_row", "complete"} and event["playerId"] == player_id
        ]
        if player_id in solved_players:
            assert stored.search_effort == RowSearchEffort(level, is_cut_off=False)
            assert shown == ["stored", stored.summary]
            assert stored.summary != "stored"
        else:
            assert stored == stored_before
            assert shown == ["stored"]


# --- A level that changes while a run or a stream is open ---


@pytest.mark.parametrize(
    ("is_cut_off", "levels_solved"),
    [(True, [BALANCED, THOROUGH]), (False, [BALANCED])],
    ids=["cut-off", "finished"],
)
def test_a_run_saves_the_level_it_started_at_and_the_next_opening_uses_the_new_one(
    row, saves, monkeypatch, is_cut_off, levels_solved
) -> None:
    if is_cut_off:
        cut_every_search_off(monkeypatch)
    row.store_row("cut off", CUT_OFF)
    row.dag.search_effort_level = BALANCED
    row.open_and_hold()

    row.dag.search_effort_level = THOROUGH
    row.finish()

    assert row.stored_row().search_effort == RowSearchEffort(BALANCED, is_cut_off)

    reopened = open_stream(row.dag, SCORES_ANALYTIC_ID)
    settle(row.dag, reopened)
    reopened.end(row.dag)

    assert row.stored_row().search_effort == RowSearchEffort(levels_solved[-1], is_cut_off)
    assert [saved.rerun is not None for saved in saves] == [True] * len(levels_solved)


def test_an_open_stream_keeps_its_level(row, saves) -> None:
    row.dag.search_effort_level = BALANCED
    row.store_row("cut off", RowSearchEffort(BALANCED, is_cut_off=True))
    stream = open_stream(row.dag, SCORES_ANALYTIC_ID)
    settle(row.dag, stream)

    row.dag.search_effort_level = THOROUGH
    row.dag.controller.readmit_player(row.dag.player_id)
    row.dag.controller.reschedule_player(row.dag.player_id)
    run_until(row.dag, lambda: is_compute_settled(row.dag))
    stream.end(row.dag)

    assert saves == []
    assert row.dag.executed_steps == []


@dataclass
class HandedOver:
    """A re-run at Balanced, between two tiers, whose ladder a stream opened at Thorough takes."""

    row: StoredRowStream
    solved_runs: list[tuple[str, SearchEffortLevel]]


@pytest.fixture
def handed_over(row, saves, monkeypatch) -> HandedOver:
    """The first stream has ended after one tier; the second has its row scheduled."""
    cut_every_search_off(monkeypatch)
    solve = compute_orchestration.run_inference_tier_job
    solved_runs: list[tuple[str, SearchEffortLevel]] = []

    def solve_two_tiers(run, callbacks):
        solved_runs.append((run.run_id, run.session.search_effort_level))
        return TierJobContinue() if len(solved_runs) == 1 else solve(run, callbacks)

    monkeypatch.setattr(compute_orchestration, "run_inference_tier_job", solve_two_tiers)
    row.store_row("cut off", CUT_OFF)
    row.dag.search_effort_level = BALANCED
    first = row.open_and_hold()
    run_until(
        row.dag,
        lambda: len(solved_runs) == 1,
        hold=lambda scope, _step: scope == row.scope and len(solved_runs) == 1,
    )
    first.end(row.dag)
    row.dag.search_effort_level = THOROUGH
    row.open_and_hold()
    return HandedOver(row, solved_runs)


def test_a_run_handed_to_a_stream_at_another_level_saves_the_level_it_started_at(
    handed_over, saves
) -> None:
    row = handed_over.row

    row.finish()

    (first_run, first_level), (second_run, second_level) = handed_over.solved_runs
    assert first_run != second_run
    assert (first_level, second_level) == (BALANCED, THOROUGH)
    assert row.stored_row().search_effort == RowSearchEffort(BALANCED, is_cut_off=True)
    assert [saved.rerun and saved.rerun.run_id for saved in saves] == [second_run]


def test_a_handed_over_run_that_is_overtaken_shows_the_stored_row(handed_over, saves) -> None:
    """The row can still gain from the stream's level, but its run has ended without solving."""
    row = handed_over.row
    row.store_row("saved meanwhile", RowSearchEffort(BALANCED, is_cut_off=True))

    terminals = row.finish()

    assert len(handed_over.solved_runs) == 1
    assert {(event["type"], event.get("summary")) for event in terminals} == {
        ("complete", "saved meanwhile")
    }
    assert saves == []


@pytest.mark.parametrize("level", [FAST, BALANCED])
def test_backfill_turned_on_during_a_rerun_ends_the_row_on_the_one_its_walk_solves(
    dag, monkeypatch, level
) -> None:
    """The reopened row awaits its walk, so its run joins the re-run's node and is not overtaken."""
    dag.set_backfill_earlier_turns(False)
    first = open_stream(dag, SCORES_ANALYTIC_ID)
    settle(dag, first)
    first.end(dag)
    row = StoredRowStream(dag, monkeypatch)
    row.store_row("cut off", CUT_OFF)
    rerun_stream = row.open_and_hold()
    rerun_node = row.node

    dag.set_backfill_earlier_turns(True)
    rerun_stream.end(dag)
    dag.search_effort_level = level
    reopened = open_stream(dag, SCORES_ANALYTIC_ID)
    wait_until(lambda: any(event.get("type") == "work_accepted" for event in reopened.events))
    assert row.node is rerun_node
    assert row.stored_row().summary == "cut off"
    settle(dag, reopened)
    reopened.end(dag)

    stored = row.stored_row()
    terminals = [event for event in reopened.events if event.get("type") in {"complete", "error"}]
    assert {event["type"] for event in terminals} == {"complete"}
    assert reopened.settled_row().terminal["summary"] == stored.summary != "cut off"
    assert stored.search_effort == RowSearchEffort(level, is_cut_off=False)


# --- A re-run admitted again, and a row that is not one ---


def test_a_rerun_cancelled_and_admitted_again_is_still_a_rerun(row, saves) -> None:
    row.store_row("cut off", CUT_OFF)
    row.open_and_hold()
    cancelled = row.node

    row.dag.controller.reschedule_player(row.dag.player_id)
    row.finish()

    assert row.node is not cancelled
    assert row.node.runs_when_satisfied is True
    assert row.node.submission_open == SubmissionOpen(
        open_turn=STREAM_TURN, backfill_earlier_turns=False, on_walk=False
    )
    assert [saved.rerun is not None for saved in saves] == [True]


def test_a_cut_off_row_that_awaits_its_walk_is_solved_by_the_walk(row, saves) -> None:
    dag = row.dag
    row.store_row("cut off", CUT_OFF)
    dag.fleet.delete_player_ledgers(GAME_ID, PERSPECTIVE, dag.player_id, (PRIOR_TURN,))

    row.open_and_hold(is_rerun=False)
    assert row.node.submission_open.on_walk is True
    row.finish()

    assert [(saved.turn, saved.rerun) for saved in saves] == [(STREAM_TURN, None)]
    assert row.stored_row().search_effort == RowSearchEffort(BALANCED, is_cut_off=False)


# --- What never starts one ---


def test_an_export_ensure_solves_a_missing_row_at_the_games_level(row, saves) -> None:
    row.delete_row()
    row.dag.search_effort_level = THOROUGH

    _ensure_the_export(row.dag)

    assert [saved.rerun for saved in saves] == [None]
    assert row.stored_row().search_effort == RowSearchEffort(THOROUGH, is_cut_off=False)


def _open_the_fleet_table(dag: ProductionDag) -> None:
    stream = open_stream(dag, FLEET_ANALYTIC_ID)
    settle(dag, stream)
    stream.end(dag)


def _ensure_the_export(dag: ProductionDag) -> None:
    ctx = dag.game.query_context(STREAM_TURN)
    scope = ExportScope(GAME_ID, PERSPECTIVE, STREAM_TURN, dag.player_id)
    satisfied: list[bool] = []
    ensurer = threading.Thread(target=lambda: satisfied.append(ensure_scores_export(ctx, scope)))
    ensurer.start()
    dag.run_until(ensurer)
    assert satisfied == [True]


def _read_as_an_agent(dag: ProductionDag) -> None:
    """The MCP adapter's ensure and read tools."""
    ctx = dag.game.query_context(STREAM_TURN)
    overrides = ExportScopeOverrides(player_id=dag.player_id)
    assert admit_export_scope_at_background(ctx, SCORES_ANALYTIC_ID, overrides) == (
        "already_satisfied"
    )
    assert ctx.hatch_read(SCORES_ANALYTIC_ID, ["$"], overrides).status == "ok"


@pytest.mark.parametrize("read", [_open_the_fleet_table, _ensure_the_export, _read_as_an_agent])
def test_only_a_scoreboard_starts_a_rerun(
    row, saves, read: Callable[[ProductionDag], None]
) -> None:
    row.store_row("cut off", CUT_OFF)
    row.dag.search_effort_level = THOROUGH

    read(row.dag)
    run_until(row.dag, lambda: is_compute_settled(row.dag))

    assert saves == []
    assert _scores_turns_run(row.dag) == set()
    assert row.stored_row().summary == "cut off"


def test_a_backfill_walk_uses_a_cut_off_row_as_it_is(row, saves, monkeypatch) -> None:
    dag = row.dag
    earlier = StoredRowStream(dag, monkeypatch, turn=PRIOR_TURN)
    earlier.store_row("cut off", CUT_OFF)
    dag.fleet.delete_player_ledgers(GAME_ID, PERSPECTIVE, dag.player_id, (PRIOR_TURN,))
    dag.search_effort_level = THOROUGH

    row.open_and_hold(is_rerun=False)
    row.finish()

    assert dag.fleet.has_final_ledger(GAME_ID, PERSPECTIVE, PRIOR_TURN, dag.player_id)
    assert [saved.turn for saved in saves] == [STREAM_TURN]
    assert earlier.stored_row().summary == "cut off"
