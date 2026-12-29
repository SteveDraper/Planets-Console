"""What saving a re-run of one scores row does to the player's fleet and later turns.

Real streams on the production DAG. Every turn's row is solved and every ledger is
final first; then one stored row is marked as cut off below the game's level, so the
next scoreboard opened on its turn solves it again. The first
reliable turn of the game is 3 unless a test says otherwise, so row 3 also closes the
ledger of backfill turn 2.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace

import pytest
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.fleet.types import FleetEvidenceMark
from api.analytics.military_score_inference.search_effort import SearchEffortLevel
from api.analytics.military_score_inference.solver import STATUS_EXACT
from api.analytics.scores import compute_orchestration
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute.errors import ComputeScopeAbortedError
from api.compute.scope import ComputeScope
from api.compute.submission_open import SubmissionOpen

from tests.fleet_fixtures import final_fleet_ledger, unobserved_placeholder
from tests.production_dag_harness import (
    STREAM_TURN,
    ProductionDag,
    build_production_dag,
    wait_until,
)
from tests.production_dag_streams import (
    OpenStream,
    is_compute_settled,
    open_stream,
    run_until,
    settle,
)
from tests.scores_rerun_helpers import CUT_OFF, SavedRow, StoredRowStream, record_saves
from tests.turn_stored_harness_helpers import GAME_ID, PERSPECTIVE

BACKFILL_TURN = 2
FIRST_RELIABLE_TURN = 3
ORDINARY_TURN = 4
LEDGER_TURNS = frozenset(range(1, STREAM_TURN + 1))
EARLIER_SHIP = "earlier-ship"


@dataclass(frozen=True)
class StorageChange:
    operation: str
    key: str
    value: object = None


@dataclass
class Rerun:
    """A stored row to solve again, and what happened since the history was built.

    ``changes`` are the storage writes and deletes. ``saves`` are the rows saved by a
    solve.
    """

    row: StoredRowStream
    changes: list[StorageChange]
    saves: list[SavedRow]
    mark: FleetEvidenceMark

    @property
    def dag(self) -> ProductionDag:
        return self.row.dag

    def start(self, *, is_changed: bool) -> OpenStream:
        """Mark the row as cut off, open its scoreboard and hold the re-run before it solves.

        A changed answer is made by storing another status than the solve will find.
        """
        self.row.store_row("cut off", CUT_OFF, **({"status": STATUS_EXACT} if is_changed else {}))
        stream = self.row.open_and_hold()
        self.forget_changes()
        return stream

    def run(self, *, is_changed: bool) -> list[dict[str, object]]:
        """The whole re-run with only its scoreboard open; the terminals the row showed."""
        self.start(is_changed=is_changed)
        return self.finish(is_changed=is_changed)

    def finish(self, *, is_changed: bool = True) -> list[dict[str, object]]:
        """Settle and end the scoreboard; the terminals the row showed.

        The row must have been saved once, by the re-run and not by a run that replaced it.
        """
        terminals = self.row.finish()
        reruns = [saved.rerun for saved in self.saves if saved.turn == self.row.turn]
        assert [rerun and rerun.is_new_evidence for rerun in reruns] == [is_changed]
        return terminals

    def forget_changes(self) -> None:
        self.changes.clear()
        self.saves.clear()
        self.dag.executed_steps.clear()

    def ledger_key(self, turn: int) -> str:
        return self.dag.fleet.ledger_key(GAME_ID, PERSPECTIVE, turn, self.dag.player_id)

    def ledger_turns(self) -> set[int]:
        stored = self.dag.fleet.stored_ledger_turns_from(GAME_ID, PERSPECTIVE, 1)
        return set(stored.get(self.dag.player_id, frozenset()))

    def final_turns(self) -> set[int]:
        return {
            turn
            for turn in LEDGER_TURNS
            if self.dag.fleet.has_final_ledger(GAME_ID, PERSPECTIVE, turn, self.dag.player_id)
        }

    def has_earlier_ship(self, turn: int) -> bool:
        """Whether the ledger at ``turn`` was built on the ones before it."""
        stored = self.dag.fleet.peek_ledger(GAME_ID, PERSPECTIVE, turn, self.dag.player_id)
        assert stored is not None
        return EARLIER_SHIP in {record.record_id for record in stored.ledger.records}

    def deleted_ledger_turns(self) -> list[int]:
        """The turns whose ledger was deleted, in order."""
        by_key = {self.ledger_key(turn): turn for turn in LEDGER_TURNS}
        return [
            by_key[change.key]
            for change in self.changes
            if change.operation == "delete" and change.key in by_key
        ]

    def stored_marks(self) -> list[object]:
        """Each document written to the player's mark, in order."""
        key = self.dag.fleet.evidence_mark_key(GAME_ID, PERSPECTIVE, self.dag.player_id)
        return [change.value for change in self.changes if change.key == key]

    def solved_turns(self) -> list[int]:
        return [saved.turn for saved in self.saves]


@pytest.fixture
def first_reliable_turn() -> int:
    """The first reliable turn of the accelerated game; a test's parameter replaces it."""
    return FIRST_RELIABLE_TURN


@pytest.fixture
def dag(sample_turn, monkeypatch, first_reliable_turn) -> Iterator[ProductionDag]:
    yield from build_production_dag(sample_turn, monkeypatch, accelerated_turns=first_reliable_turn)


def _build_history(dag: ProductionDag, first_reliable_turn: int) -> None:
    """Solve every turn's row and store every turn's ledger as final.

    Ledgers chain from turn 1 and again from the first reliable turn. Each of those
    two gets ``EARLIER_SHIP``, which no turn shows, so a later ledger has it only
    when it was built on the ledger before it.
    """
    _open_and_settle_fleet(dag, 2)
    _add_earlier_ship(dag, 1)
    dag.fleet.delete_player_ledgers(GAME_ID, PERSPECTIVE, dag.player_id, (2,))
    for turn in range(2, STREAM_TURN + 1):
        _open_and_settle_fleet(dag, turn)
        if turn == first_reliable_turn:
            _add_earlier_ship(dag, turn)


def _add_earlier_ship(dag: ProductionDag, turn: int) -> None:
    stored = dag.fleet.peek_ledger(GAME_ID, PERSPECTIVE, turn, dag.player_id)
    assert stored is not None
    stored.ledger.records.append(
        unobserved_placeholder(EARLIER_SHIP, "warship", built_scoreboard_turn=turn)
    )
    dag.fleet.put_ledger(GAME_ID, PERSPECTIVE, turn, dag.player_id, stored)


def _open_and_settle_fleet(dag: ProductionDag, turn: int) -> None:
    stream = open_stream(dag, FLEET_ANALYTIC_ID, turn=turn)
    settle(dag, stream)
    stream.end(dag)


def _drop_the_mark(dag: ProductionDag) -> None:
    """Leave the history as one saved before the player had a mark: all at generation 0."""
    storage = dag.game.storage
    for turn in LEDGER_TURNS:
        keys = [dag.fleet.ledger_key(GAME_ID, PERSPECTIVE, turn, dag.player_id)]
        if dag.scores_rows.has_row(GAME_ID, PERSPECTIVE, turn, dag.player_id):
            keys.append(dag.scores_rows.row_store_key(GAME_ID, PERSPECTIVE, turn, dag.player_id))
        for key in keys:
            storage.put(key, {**storage.get(key), "evidenceGeneration": 0})
    dag.fleet.delete_evidence_mark(GAME_ID, PERSPECTIVE, dag.player_id)


def _record_changes(dag: ProductionDag, monkeypatch) -> list[StorageChange]:
    storage = dag.game.storage
    real_put, real_delete = storage.put, storage.delete
    changes: list[StorageChange] = []

    def put(key, value) -> None:
        real_put(key, value)
        changes.append(StorageChange("put", key, value))

    def delete(key) -> None:
        real_delete(key)
        changes.append(StorageChange("delete", key))

    monkeypatch.setattr(storage, "put", put)
    monkeypatch.setattr(storage, "delete", delete)
    return changes


@pytest.fixture
def rerun_at(
    dag, monkeypatch, first_reliable_turn, backfill_enabled, has_mark
) -> Callable[[int], Rerun]:
    """Build the history, then hand out the re-run of one turn's row."""
    _build_history(dag, first_reliable_turn)
    if not has_mark:
        _drop_the_mark(dag)
    dag.set_backfill_earlier_turns(backfill_enabled)
    mark = dag.fleet.stored_evidence_mark(GAME_ID, PERSPECTIVE, dag.player_id)
    assert mark.is_absent is not has_mark
    changes = _record_changes(dag, monkeypatch)
    saves = record_saves(dag, monkeypatch)

    def rerun_of(turn: int) -> Rerun:
        rerun = Rerun(StoredRowStream(dag, monkeypatch, turn=turn), changes, saves, mark)
        assert rerun.final_turns() == LEDGER_TURNS
        return rerun

    return rerun_of


BOTH_SETTINGS = pytest.mark.parametrize(
    "backfill_enabled", [True, False], ids=["backfill-on", "backfill-off"]
)
BOTH_MARKS = pytest.mark.parametrize("has_mark", [True, False], ids=["marked", "no-mark"])


# --- An unchanged answer ---


@BOTH_SETTINGS
@BOTH_MARKS
@pytest.mark.parametrize("turn", [BACKFILL_TURN, FIRST_RELIABLE_TURN, ORDINARY_TURN])
def test_an_unchanged_answer_changes_only_the_row_file(rerun_at, turn) -> None:
    rerun = rerun_at(turn)

    terminals = rerun.run(is_changed=False)

    row_key = rerun.dag.scores_rows.row_store_key(GAME_ID, PERSPECTIVE, turn, rerun.dag.player_id)
    assert [(change.operation, change.key) for change in rerun.changes] == [("put", row_key)]
    assert {scope.analytic_id for scope, _step in rerun.dag.executed_steps} == {SCORES_ANALYTIC_ID}
    assert [event["type"] for event in terminals] == ["complete"]
    assert rerun.row.stored_row().summary == terminals[0]["summary"] != "cut off"
    assert rerun.row.mark() == rerun.mark
    assert rerun.row.node.open_turn_consumed is True
    assert rerun.final_turns() == LEDGER_TURNS


# --- A changed answer ---


@BOTH_SETTINGS
@BOTH_MARKS
def test_a_changed_answer_rebuilds_its_turn_and_drops_only_later_ledgers(rerun_at) -> None:
    rerun = rerun_at(ORDINARY_TURN)
    dag = rerun.dag
    assert dag.orchestrator.nodes[dag.scope(FLEET_ANALYTIC_ID, ORDINARY_TURN)].state == "complete"

    terminals = rerun.run(is_changed=True)

    assert rerun.deleted_ledger_turns() == [4, 5, 6]
    assert rerun.ledger_turns() == {1, 2, 3, 4}
    assert rerun.final_turns() == {1, 2, 3, 4}
    assert rerun.has_earlier_ship(ORDINARY_TURN)
    assert rerun.row.mark().evidence_generation == 1
    assert rerun.solved_turns() == [ORDINARY_TURN]
    assert rerun.row.node.state == "complete"
    assert [(event["type"], event["status"]) for event in terminals] == [
        ("complete", rerun.row.stored_row().status)
    ]
    assert rerun.row.stored_row().status != STATUS_EXACT


@BOTH_SETTINGS
@BOTH_MARKS
@pytest.mark.parametrize("opened_table", [SCORES_ANALYTIC_ID, FLEET_ANALYTIC_ID])
def test_the_turn_after_a_changed_answer_solves_again_when_opened(rerun_at, opened_table) -> None:
    rerun = rerun_at(ORDINARY_TURN)
    rerun.run(is_changed=True)
    rerun.forget_changes()

    later = open_stream(rerun.dag, opened_table, turn=ORDINARY_TURN + 1)
    settle(rerun.dag, later)
    later.end(rerun.dag)
    _open_and_settle_fleet(rerun.dag, ORDINARY_TURN + 1)

    assert rerun.solved_turns() == [ORDINARY_TURN + 1]
    assert rerun.final_turns() == {1, 2, 3, 4, 5}
    assert rerun.has_earlier_ship(ORDINARY_TURN + 1)


@BOTH_SETTINGS
@BOTH_MARKS
def test_the_first_reliable_row_takes_the_backfill_ledgers_in_the_same_step(rerun_at) -> None:
    rerun = rerun_at(FIRST_RELIABLE_TURN)

    rerun.run(is_changed=True)

    first_ledger_write = rerun.changes.index(
        next(
            change
            for change in rerun.changes
            if change.operation == "put" and change.key == rerun.ledger_key(FIRST_RELIABLE_TURN)
        )
    )
    deletes = [
        change.key for change in rerun.changes[:first_ledger_write] if change.operation == "delete"
    ]
    assert deletes == [rerun.ledger_key(turn) for turn in (2, 3, 4, 5, 6)]
    assert [mark["appliesFromTurn"] for mark in rerun.stored_marks()] == [
        FIRST_RELIABLE_TURN,
        FIRST_RELIABLE_TURN + 1,
    ]
    assert rerun.row.mark().evidence_generation == 1
    assert rerun.ledger_turns() == rerun.final_turns() == {1, FIRST_RELIABLE_TURN}
    assert rerun.solved_turns() == [FIRST_RELIABLE_TURN]


@BOTH_SETTINGS
@BOTH_MARKS
def test_a_backfill_row_leaves_everything_from_the_first_reliable_turn_on(rerun_at) -> None:
    rerun = rerun_at(BACKFILL_TURN)
    dag = rerun.dag
    dag.fleet.delete_player_ledgers(GAME_ID, PERSPECTIVE, dag.player_id, (STREAM_TURN,))
    rerun.start(is_changed=True)
    later = open_stream(dag, FLEET_ANALYTIC_ID)
    later_scope = dag.scope(FLEET_ANALYTIC_ID, STREAM_TURN)
    run_until(
        dag,
        lambda: dag.orchestrator.nodes[later_scope].state == "running",
        hold=lambda scope, _step: scope in {later_scope, rerun.row.scope},
    )
    in_flight = dag.orchestrator.nodes[later_scope]
    mark = rerun.row.mark()
    rerun.forget_changes()

    run_until(
        dag,
        lambda: rerun.row.node.state == "complete" and rerun.final_turns() >= {BACKFILL_TURN},
        hold=lambda scope, _step: scope == later_scope,
    )

    assert dag.orchestrator.nodes[later_scope] is in_flight
    assert in_flight.state == "running"
    assert rerun.deleted_ledger_turns() == [BACKFILL_TURN]
    assert rerun.stored_marks() == []
    assert rerun.row.mark() == mark
    assert rerun.solved_turns() == [BACKFILL_TURN]
    settle(dag, later)
    later.end(dag)
    rerun.finish()
    assert rerun.final_turns() == LEDGER_TURNS


@BOTH_SETTINGS
@BOTH_MARKS
def test_a_bump_after_a_changed_backfill_row_keeps_the_ledgers_before_it_on_the_mark(
    rerun_at,
) -> None:
    rerun = rerun_at(BACKFILL_TURN)
    dag = rerun.dag
    rerun.run(is_changed=True)
    assert rerun.row.mark() == rerun.mark

    dag.fleet.invalidate_player_ledgers_from_turn(
        GAME_ID, PERSPECTIVE, STREAM_TURN, dag.player_id, durable=True
    )

    assert rerun.final_turns() == LEDGER_TURNS - {STREAM_TURN}


# --- Work in flight when the answer changes ---


# The ledger before the in-flight turn has the earlier ship, and the re-run deletes it.
# A backfill turn has one only when the first reliable turn is 4 or later.
LATER_TURN_IN_FLIGHT = (FIRST_RELIABLE_TURN, ORDINARY_TURN, STREAM_TURN)
BACKFILL_TURN_IN_FLIGHT = (4, 4, 3)
IN_FLIGHT_CASE = ("first_reliable_turn", "turn", "in_flight_turn")


def _start_with_open_fleet_in_flight(rerun: Rerun, fleet_turn: int) -> OpenStream:
    """Hold the re-run and the fleet row at ``fleet_turn``, whose own ledger is missing."""
    dag = rerun.dag
    assert rerun.has_earlier_ship(fleet_turn - 1)
    assert rerun.has_earlier_ship(fleet_turn)
    dag.fleet.delete_player_ledgers(GAME_ID, PERSPECTIVE, dag.player_id, (fleet_turn,))
    rerun.start(is_changed=True)
    fleet = open_stream(dag, FLEET_ANALYTIC_ID, turn=fleet_turn)
    fleet_scope = dag.scope(FLEET_ANALYTIC_ID, fleet_turn)
    _run_until_with_both_held(
        rerun, fleet_turn, lambda: not dag.orchestrator.nodes[fleet_scope].is_terminal
    )
    return fleet


def _run_until_with_both_held(rerun: Rerun, fleet_turn: int, predicate: Callable[[], bool]) -> None:
    held = {rerun.dag.scope(FLEET_ANALYTIC_ID, fleet_turn), rerun.row.scope}
    run_until(rerun.dag, predicate, hold=lambda scope, _step: scope in held)


def _let_the_rerun_abort_running_fleet(rerun: Rerun, fleet_turn: int) -> None:
    """Hold the running fleet step at ``fleet_turn`` until the re-run has aborted it."""
    nodes = rerun.dag.orchestrator.nodes
    fleet_scope = rerun.dag.scope(FLEET_ANALYTIC_ID, fleet_turn)
    _run_until_with_both_held(rerun, fleet_turn, lambda: nodes[fleet_scope].state == "running")
    running_fleet = nodes[fleet_scope]
    rerun_node = rerun.row.node
    run_until(
        rerun.dag,
        lambda: running_fleet.is_terminal or rerun_node.is_terminal,
        hold=lambda scope, _step: scope == fleet_scope,
    )
    assert isinstance(running_fleet.error, ComputeScopeAbortedError)


@pytest.mark.parametrize(
    (*IN_FLIGHT_CASE, "backfill_enabled", "has_mark"),
    [
        pytest.param(*LATER_TURN_IN_FLIGHT, True, True, id="later-turn-backfill-on-marked"),
        pytest.param(*LATER_TURN_IN_FLIGHT, False, True, id="later-turn-backfill-off-marked"),
        pytest.param(*LATER_TURN_IN_FLIGHT, False, False, id="later-turn-backfill-off-no-mark"),
        pytest.param(*BACKFILL_TURN_IN_FLIGHT, True, True, id="backfill-turn-backfill-on-marked"),
    ],
)
def test_an_open_fleet_row_in_flight_ends_with_the_players_earlier_ships(
    rerun_at, turn, in_flight_turn
) -> None:
    rerun = rerun_at(turn)
    fleet = _start_with_open_fleet_in_flight(rerun, in_flight_turn)
    _let_the_rerun_abort_running_fleet(rerun, in_flight_turn)

    settle(rerun.dag, fleet)
    fleet.end(rerun.dag)
    rerun.finish()

    assert rerun.has_earlier_ship(in_flight_turn)
    assert turn in rerun.final_turns()


@pytest.mark.parametrize(("backfill_enabled", "has_mark"), [(True, False)])
def test_a_later_turns_walk_that_makes_the_first_mark_replaces_the_rerun(rerun_at) -> None:
    """The walk rebuilds the prior ledger, which deletes the row, so its stream solves it anew."""
    rerun = rerun_at(ORDINARY_TURN)
    fleet = _start_with_open_fleet_in_flight(rerun, STREAM_TURN)
    _run_until_with_both_held(rerun, STREAM_TURN, lambda: not rerun.row.node.runs_when_satisfied)
    assert rerun.row.stored_row() is None

    settle(rerun.dag, fleet)
    fleet.end(rerun.dag)
    rerun.row.finish()

    assert rerun.solved_turns() == [ORDINARY_TURN, ORDINARY_TURN + 1, STREAM_TURN]
    assert all(saved.rerun is None for saved in rerun.saves)
    assert rerun.final_turns() == LEDGER_TURNS


@pytest.mark.parametrize(("backfill_enabled", "has_mark"), [(True, False)])
@pytest.mark.parametrize(IN_FLIGHT_CASE, [BACKFILL_TURN_IN_FLIGHT])
def test_a_backfill_turns_walk_that_makes_the_first_mark_builds_from_turn_1(
    rerun_at, turn, in_flight_turn
) -> None:
    """The re-run still saves its row; the walk replaces every ledger the ship was in."""
    rerun = rerun_at(turn)
    fleet = _start_with_open_fleet_in_flight(rerun, in_flight_turn)
    _let_the_rerun_abort_running_fleet(rerun, in_flight_turn)

    settle(rerun.dag, fleet)
    fleet.end(rerun.dag)
    rerun.finish()

    assert rerun.final_turns() == {1, 2, in_flight_turn, turn}
    assert not any(rerun.has_earlier_ship(built) for built in (1, 2, in_flight_turn))


@pytest.mark.parametrize("backfill_enabled", [False])
@BOTH_MARKS
@pytest.mark.parametrize(IN_FLIGHT_CASE, [BACKFILL_TURN_IN_FLIGHT])
def test_with_backfill_off_an_open_backfill_turn_waits_for_a_walk_to_get_its_earlier_ships(
    rerun_at, turn, in_flight_turn
) -> None:
    """The deleted ledger before it is below the mark's start, so the chain stops there."""
    rerun = rerun_at(turn)
    dag = rerun.dag
    fleet = _start_with_open_fleet_in_flight(rerun, in_flight_turn)
    _let_the_rerun_abort_running_fleet(rerun, in_flight_turn)

    settle(dag, fleet)
    fleet.end(dag)
    rerun.finish()

    assert not rerun.has_earlier_ship(in_flight_turn)
    assert in_flight_turn not in rerun.final_turns()

    dag.set_backfill_earlier_turns(True)
    _open_and_settle_fleet(dag, in_flight_turn)
    assert in_flight_turn in rerun.final_turns()
    assert rerun.has_earlier_ship(in_flight_turn)


@BOTH_SETTINGS
@BOTH_MARKS
@pytest.mark.parametrize(
    IN_FLIGHT_CASE,
    [
        pytest.param(*LATER_TURN_IN_FLIGHT, id="later-turn"),
        pytest.param(*BACKFILL_TURN_IN_FLIGHT, id="backfill-turn"),
    ],
)
def test_fleet_work_in_flight_that_no_row_shows_stores_no_ledger_without_earlier_ships(
    rerun_at, turn, in_flight_turn
) -> None:
    rerun = rerun_at(turn)
    dag = rerun.dag
    assert rerun.has_earlier_ship(in_flight_turn - 1)
    dag.fleet.delete_player_ledgers(GAME_ID, PERSPECTIVE, dag.player_id, (in_flight_turn,))
    rerun.start(is_changed=True)
    fleet = dag.orchestrator.submit(
        replace(
            dag.request(FLEET_ANALYTIC_ID, in_flight_turn),
            force_fresh=True,
            submission_open=SubmissionOpen(open_turn=in_flight_turn, backfill_earlier_turns=False),
        )
    )
    assert not dag.orchestrator.nodes[fleet.scope].is_terminal

    run_until(
        dag,
        lambda: rerun.row.node.is_terminal and turn in rerun.final_turns(),
        hold=lambda scope, _step: scope == fleet.scope,
    )
    rerun.finish()

    assert in_flight_turn not in rerun.ledger_turns()
    assert isinstance(dag.orchestrator.nodes[fleet.scope].error, ComputeScopeAbortedError)

    dag.set_backfill_earlier_turns(True)
    _open_and_settle_fleet(dag, in_flight_turn)
    assert rerun.has_earlier_ship(in_flight_turn)


@BOTH_SETTINGS
@BOTH_MARKS
@pytest.mark.parametrize("is_own_ledger_missing", [False, True], ids=["built", "missing"])
def test_a_later_ledger_saved_just_before_the_delete_goes_too(
    rerun_at, monkeypatch, is_own_ledger_missing
) -> None:
    rerun = rerun_at(ORDINARY_TURN)
    dag = rerun.dag
    missing = {5, 6} | ({ORDINARY_TURN} if is_own_ledger_missing else set())
    dag.fleet.delete_player_ledgers(GAME_ID, PERSPECTIVE, dag.player_id, missing)
    rerun.start(is_changed=True)
    real_settle = dag.orchestrator.settle_in_flight_work

    def save_then_settle(*args, **kwargs):
        dag.fleet.put_ledger(
            GAME_ID, PERSPECTIVE, STREAM_TURN, dag.player_id, final_fleet_ledger(dag.player_id)
        )
        return real_settle(*args, **kwargs)

    monkeypatch.setattr(dag.orchestrator, "settle_in_flight_work", save_then_settle)

    rerun.finish()

    assert rerun.deleted_ledger_turns()[-1] == STREAM_TURN
    assert rerun.ledger_turns() == {1, 2, 3, ORDINARY_TURN}


@pytest.mark.parametrize(("backfill_enabled", "has_mark"), [(True, True)])
def test_the_fleet_age_removals_are_sent_with_no_lock_held(rerun_at) -> None:
    rerun = rerun_at(ORDINARY_TURN)
    dag = rerun.dag
    rerun.start(is_changed=True)
    were_locks_free: dict[int, bool] = {}

    def take_both_locks() -> None:
        dag.orchestrator.peek_scope_view(rerun.row.scope)
        dag.fleet.player_invalidation_generation(GAME_ID, PERSPECTIVE, dag.player_id)

    def on_changed(event) -> None:
        other_thread = threading.Thread(target=take_both_locks, daemon=True)
        other_thread.start()
        other_thread.join(timeout=2.0)
        were_locks_free[event.turn] = not other_thread.is_alive()

    dag.fleet.on_fleet_age_identity_changed = on_changed

    rerun.finish()

    assert were_locks_free == {4: True, 5: True, 6: True}


# --- The wake ---


def _terminal_count(stream: OpenStream) -> int:
    return sum(event.get("type") == "complete" for event in stream.events)


@BOTH_SETTINGS
@BOTH_MARKS
def test_an_open_fleet_row_at_the_same_turn_repaints_from_the_rebuilt_ledger(rerun_at) -> None:
    rerun = rerun_at(ORDINARY_TURN)
    dag = rerun.dag
    rerun.start(is_changed=True)
    fleet = open_stream(dag, FLEET_ANALYTIC_ID, turn=ORDINARY_TURN)
    run_until(
        dag,
        lambda: fleet.has_terminal_after(0),
        hold=lambda scope, _step: scope == rerun.row.scope,
    )
    start = len(fleet.events)

    settle(dag, fleet, start)
    fleet.end(dag)
    rerun.finish()

    assert fleet.settled_row(start).terminal == {"type": "complete", "isFinal": True}
    assert rerun.final_turns() == {1, 2, 3, ORDINARY_TURN}
    assert rerun.solved_turns() == [ORDINARY_TURN]


@BOTH_SETTINGS
@pytest.mark.parametrize("has_mark", [True])
def test_the_wake_submits_the_turns_own_fleet_before_it_restarts_a_later_row(
    rerun_at, monkeypatch
) -> None:
    rerun = rerun_at(ORDINARY_TURN)
    dag = rerun.dag
    later = open_stream(dag, FLEET_ANALYTIC_ID)
    settle(dag, later)
    rerun.start(is_changed=True)
    submitted: list[ComputeScope] = []
    submit = dag.orchestrator.submit

    def record_submit(request):
        submitted.append(request.scope)
        return submit(request)

    monkeypatch.setattr(dag.orchestrator, "submit", record_submit)

    rerun.finish()
    later.end(dag)

    assert submitted[0] == dag.scope(FLEET_ANALYTIC_ID, ORDINARY_TURN)
    assert dag.scope(FLEET_ANALYTIC_ID, STREAM_TURN) in submitted


@BOTH_SETTINGS
@BOTH_MARKS
def test_a_scoreboard_reopened_at_a_lower_level_repaints_from_the_new_row(
    rerun_at, monkeypatch
) -> None:
    """Opened again during the solve, it paints the stored row as finished, then the new one."""
    rerun = rerun_at(ORDINARY_TURN)
    dag = rerun.dag
    first = rerun.start(is_changed=True)
    reopened: list[OpenStream] = []
    solve = compute_orchestration.run_inference_tier_job

    def reopen_then_solve(run, callbacks):
        if not reopened:
            first.end(dag)
            dag.search_effort_level = SearchEffortLevel.FAST
            reopened.append(open_stream(dag, SCORES_ANALYTIC_ID, turn=ORDINARY_TURN))
            wait_until(lambda: reopened[0].has_terminal_after(0))
        return solve(run, callbacks)

    monkeypatch.setattr(compute_orchestration, "run_inference_tier_job", reopen_then_solve)

    run_until(dag, lambda: is_compute_settled(dag) and _terminal_count(reopened[0]) == 2)
    reopened[0].end(dag)

    summaries = [event["summary"] for event in reopened[0].events if event["type"] == "complete"]
    assert summaries == ["cut off", rerun.row.stored_row().summary]
    assert summaries[1] != "cut off"
    assert rerun.solved_turns() == [ORDINARY_TURN]


@BOTH_SETTINGS
@BOTH_MARKS
@pytest.mark.allows_contained_callback_errors
def test_a_failed_delete_still_rebuilds_the_turn_and_shows_the_new_row(
    rerun_at, monkeypatch
) -> None:
    rerun = rerun_at(ORDINARY_TURN)
    dag = rerun.dag
    rerun.start(is_changed=True)
    storage = dag.game.storage
    working_delete = storage.delete

    def fail_the_next_turn(key) -> None:
        if key == rerun.ledger_key(ORDINARY_TURN + 1):
            raise OSError("disk failure")
        working_delete(key)

    monkeypatch.setattr(storage, "delete", fail_the_next_turn)

    terminals = rerun.finish()

    assert isinstance(rerun.row.node.error, OSError)
    assert ORDINARY_TURN in rerun.final_turns()
    assert rerun.deleted_ledger_turns() == [ORDINARY_TURN]
    assert terminals[-1]["type"] == "complete"
    assert terminals[-1]["summary"] == rerun.row.stored_row().summary != "cut off"
