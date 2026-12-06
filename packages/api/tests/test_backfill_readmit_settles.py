"""A Backfill-on re-admit settles each live row where a fresh connect with Backfill on would.

On the production DAG (``production_dag_harness``), a table stream opened with
Backfill earlier turns off settles first. The setting then turns on and the
game's live rows are re-admitted (``submit_on_walks_for_live_streams``). Once
that work settles, each row's terminal paint, evidence gaps, settled label and
stored result equal what a fresh connect with Backfill on shows next, and that
connect finds nothing left to compute.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future
from dataclasses import dataclass, field

import pytest
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.fleet.fleet_table_stream_registry import (
    controller_for_scope as fleet_controller_for_scope,
)
from api.analytics.fleet.fleet_table_stream_scheduler import get_fleet_table_stream_scheduler
from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.military_score_inference.inference_table_stream_registry import (
    controller_for_scope as scores_controller_for_scope,
)
from api.analytics.on_walk_live import submit_on_walks_for_live_streams
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute.scope import ComputeScope
from api.streaming.table_stream.controller_base import TableStreamControllerBase
from api.streaming.table_stream.stream_scheduler import TableStreamScheduler

from tests.production_dag_harness import (
    STREAM_TURN,
    WAIT_SECONDS,
    ProductionDag,
    build_production_dag,
    wait_until,
)
from tests.scores_row_lifecycle_test_helpers import _session_for_player
from tests.table_stream_test_helpers import end_stream_inline
from tests.turn_stored_harness_helpers import GAME_ID, PERSPECTIVE, USERNAME

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")

_TERMINAL_TYPES = frozenset({"complete", "error"})

type _TableStreamScope = InferenceStreamScope | FleetTableStreamScope


@pytest.fixture
def dag(sample_turn, monkeypatch) -> Iterator[ProductionDag]:
    yield from build_production_dag(sample_turn, monkeypatch)


@dataclass(frozen=True)
class _StreamKind:
    """How a test opens, finds and ends one analytic's table stream at the stream turn."""

    open_events: Callable[[ProductionDag], Iterator[dict[str, object]]]
    scope: _TableStreamScope
    scheduler: Callable[[ProductionDag], TableStreamScheduler]
    controller_for_scope: Callable[[_TableStreamScope], TableStreamControllerBase | None]
    terminal_fields: tuple[str, ...]


_STREAM_KINDS = {
    SCORES_ANALYTIC_ID: _StreamKind(
        open_events=lambda dag: dag.game.stack.analytics.iter_scores_table_inference_stream(
            GAME_ID, PERSPECTIVE, STREAM_TURN, (dag.player_id,), username=USERNAME
        ),
        scope=InferenceStreamScope(GAME_ID, PERSPECTIVE, STREAM_TURN),
        scheduler=lambda dag: dag.scores_scheduler,
        controller_for_scope=scores_controller_for_scope,
        terminal_fields=("type", "status", "summary"),
    ),
    FLEET_ANALYTIC_ID: _StreamKind(
        open_events=lambda dag: dag.game.stack.analytics.iter_fleet_table_stream(
            GAME_ID, PERSPECTIVE, STREAM_TURN, (dag.player_id,), username=USERNAME
        ),
        scope=FleetTableStreamScope(GAME_ID, PERSPECTIVE, STREAM_TURN),
        scheduler=lambda _dag: get_fleet_table_stream_scheduler(),
        controller_for_scope=fleet_controller_for_scope,
        terminal_fields=("type", "isFinal"),
    ),
}


def _settled_label(evidence_gaps: list[str] | None) -> str | None:
    """The label a settled row shows: none for complete evidence, else Partial.

    Mirrors the settled branch of the frontend's ``analyticFreshness``. A row
    with no gaps painted (``None``) shows the turn-load label instead, which
    no settled row in these tests carries.
    """
    assert evidence_gaps is not None
    return "Partial" if evidence_gaps else None


@dataclass(frozen=True)
class _SettledRow:
    """What a settled row shows: its terminal, its last painted gaps and its label."""

    terminal: dict[str, object]
    evidence_gaps: list[str] | None
    label: str | None


@dataclass
class _OpenStream:
    """A real table stream for the harness player, consumed on its own thread."""

    kind: _StreamKind
    events: list[dict[str, object]] = field(default_factory=list)
    thread: threading.Thread | None = None

    def has_terminal_after(self, start: int) -> bool:
        return any(event.get("type") in _TERMINAL_TYPES for event in self.events[start:])

    def settled_row(self, start: int = 0) -> _SettledRow:
        """The row as the client holds it after the events read since ``start``."""
        events = self.events[start:]
        terminal = next(event for event in reversed(events) if event.get("type") in _TERMINAL_TYPES)
        evidence_gaps = next(
            (event["evidenceGaps"] for event in reversed(events) if "evidenceGaps" in event),
            None,
        )
        return _SettledRow(
            terminal={name: terminal.get(name) for name in self.kind.terminal_fields},
            evidence_gaps=evidence_gaps,
            label=_settled_label(evidence_gaps),
        )

    def end(self, dag: ProductionDag) -> None:
        """End the stream as its client leaving would, and join its consumer."""
        controller = self.kind.controller_for_scope(self.kind.scope)
        assert controller is not None
        end_stream_inline(self.kind.scheduler(dag), self.kind.scope, controller.stream_token)
        assert self.thread is not None
        self.thread.join(timeout=WAIT_SECONDS)
        assert not self.thread.is_alive(), "the stream consumer did not end with the stream"


def _open_stream(dag: ProductionDag, analytic_id: str) -> _OpenStream:
    """Connect a stream as the SPA does; return once its controller is attached."""
    kind = _STREAM_KINDS[analytic_id]
    stream = _OpenStream(kind=kind)
    events = kind.open_events(dag)

    def consume() -> None:
        try:
            for event in events:
                stream.events.append(event)
        finally:
            events.close()

    stream.thread = threading.Thread(target=consume, name=f"{analytic_id}-stream", daemon=True)
    stream.thread.start()
    wait_until(lambda: kind.controller_for_scope(kind.scope) is not None)
    return stream


def _is_compute_idle(dag: ProductionDag) -> bool:
    return all(node.state in {"complete", "failed"} for node in dag.orchestrator.nodes.values())


def _run_until(
    dag: ProductionDag,
    predicate: Callable[[], bool],
    *,
    hold: Callable[[ComputeScope, str], bool] = lambda *_: False,
) -> None:
    """Run queued steps but the held ones on this thread until ``predicate`` holds."""
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        dag.run_recorded(hold=hold)
        if predicate():
            return
        assert time.monotonic() < deadline, f"not settled within {WAIT_SECONDS}s"
        time.sleep(0.01)


def _settle(dag: ProductionDag, stream: _OpenStream, start: int = 0) -> None:
    """Run until compute is idle and the stream has read a terminal since ``start``."""
    _run_until(dag, lambda: _is_compute_idle(dag) and stream.has_terminal_after(start))


def _turn_backfill_on_and_settle(dag: ProductionDag, stream: _OpenStream) -> int:
    """Turn Backfill on as its toggle does, then settle the re-admits; return the event mark."""
    start = len(stream.events)
    dag.set_backfill_earlier_turns(True)
    readmits: Iterable[Future[None]] = submit_on_walks_for_live_streams(
        GAME_ID, orchestrator=dag.orchestrator
    )
    _run_until(
        dag,
        lambda: (
            all(future.done() for future in readmits)
            and _is_compute_idle(dag)
            and stream.has_terminal_after(start)
        ),
    )
    return start


def _stored_result(dag: ProductionDag, analytic_id: str) -> object:
    if analytic_id == SCORES_ANALYTIC_ID:
        return dag.scores_rows.get_row(GAME_ID, PERSPECTIVE, STREAM_TURN, dag.player_id)
    return dag.fleet.peek_ledger(GAME_ID, PERSPECTIVE, STREAM_TURN, dag.player_id)


def _fresh_connect_row(dag: ProductionDag, analytic_id: str) -> _SettledRow:
    """The row a fresh connect with Backfill on shows once its own work settles."""
    fresh = _open_stream(dag, analytic_id)
    _settle(dag, fresh)
    row = fresh.settled_row()
    fresh.end(dag)
    return row


def _delete_stored_scores_row(dag: ProductionDag) -> None:
    dag.scores_rows.delete_row(GAME_ID, PERSPECTIVE, STREAM_TURN, dag.player_id)


@pytest.mark.parametrize(
    ("analytic_id", "after_off_setting_settles"),
    [
        (SCORES_ANALYTIC_ID, lambda _dag: None),
        (SCORES_ANALYTIC_ID, _delete_stored_scores_row),
        (FLEET_ANALYTIC_ID, lambda _dag: None),
    ],
    ids=["scores prior fleet incomplete", "scores no stored row", "fleet prior fleet incomplete"],
)
def test_a_toggled_row_settles_as_a_fresh_connect_shows_it(
    dag, analytic_id, after_off_setting_settles
):
    dag.set_backfill_earlier_turns(False)
    stream = _open_stream(dag, analytic_id)
    _settle(dag, stream)
    assert stream.settled_row().evidence_gaps == ["prior_fleet_incomplete"]
    after_off_setting_settles(dag)

    start = _turn_backfill_on_and_settle(dag, stream)

    toggled = stream.settled_row(start)
    stored = _stored_result(dag, analytic_id)
    stream.end(dag)
    fresh = _fresh_connect_row(dag, analytic_id)
    assert toggled == fresh
    assert toggled.evidence_gaps == []
    assert toggled.label is None
    # The fresh connect served the stored result: the toggle left it no work.
    assert _stored_result(dag, analytic_id) == stored


def _uninstall_the_row_by_a_failed_reschedule(dag: ProductionDag, monkeypatch) -> None:
    """Fail one reschedule of the row, which closes it with an error and installs no run."""
    controller = scores_controller_for_scope(_STREAM_KINDS[SCORES_ANALYTIC_ID].scope)
    assert controller is not None
    schedule = controller.schedule_player_row

    def fail_once(player_id, admission):
        monkeypatch.setattr(controller, "schedule_player_row", schedule)
        raise RuntimeError("tier ladder failed")

    monkeypatch.setattr(controller, "schedule_player_row", fail_once)
    assert controller.reschedule_player(dag.player_id) is True
    assert dag.player_id not in controller.scheduled_rows


@pytest.mark.allows_contained_callback_errors
def test_a_foreign_run_is_replaced_and_its_waiting_fleet_dependent_completes(dag, monkeypatch):
    """A background run holds the row's scope with no row run installed.

    The re-admit cancels it, which aborts its scores node; the row's own run
    replaces the node, the row reads a terminal, and the fleet node that was
    waiting on the scores scope completes final.
    """
    stream = _open_stream(dag, SCORES_ANALYTIC_ID)
    _settle(dag, stream)
    _uninstall_the_row_by_a_failed_reschedule(dag, monkeypatch)
    _delete_stored_scores_row(dag)
    dag.fleet.delete_ledger(GAME_ID, PERSPECTIVE, STREAM_TURN, dag.player_id)
    ensured: dict[str, list[str]] = {}

    def ensure_fleet() -> None:
        handles = dag.orchestrator.ensure_scopes(
            (dag.request(FLEET_ANALYTIC_ID, STREAM_TURN),), timeout=WAIT_SECONDS
        )
        ensured["states"] = [handle.state for handle in handles]

    ensurer = threading.Thread(target=ensure_fleet, name="ensure", daemon=True)
    ensurer.start()
    scores_scope = dag.scope(SCORES_ANALYTIC_ID, STREAM_TURN)
    fleet_scope = dag.scope(FLEET_ANALYTIC_ID, STREAM_TURN)
    _run_until(
        dag,
        lambda: (
            (node := dag.orchestrator.nodes.get(fleet_scope)) is not None
            and node.state == "waiting_deps"
        ),
        hold=lambda scope, _step_kind: scope == scores_scope,
    )
    assert dag.orchestrator.nodes[scores_scope].state == "running"
    controller = scores_controller_for_scope(_STREAM_KINDS[SCORES_ANALYTIC_ID].scope)
    assert controller is not None
    foreign = _session_for_player(controller.turn, player_id=dag.player_id)
    dag.scores_scheduler.enqueue_tier_ladder(foreign)
    holder = dag.scores_scheduler.row_run_for_player(controller.scope, dag.player_id)
    assert holder is not None and holder.run_id == foreign.run_id
    assert dag.player_id not in controller.scheduled_rows
    replaced_scores = dag.orchestrator.nodes[scores_scope]
    waiting_fleet = dag.orchestrator.nodes[fleet_scope]

    start = _turn_backfill_on_and_settle(dag, stream)
    ensurer.join(timeout=WAIT_SECONDS)

    assert foreign.cancel_token.is_cancelled()
    assert replaced_scores.state == "failed"
    assert dag.orchestrator.nodes[scores_scope] is not replaced_scores
    assert dag.orchestrator.nodes[fleet_scope] is waiting_fleet
    assert waiting_fleet.state == "complete"
    assert ensured["states"] == ["complete"]
    assert dag.fleet.has_final_ledger(GAME_ID, PERSPECTIVE, STREAM_TURN, dag.player_id)
    assert dag.player_id in controller.scheduled_rows
    toggled = stream.settled_row(start)
    assert toggled.terminal["type"] == "complete"
    assert toggled.evidence_gaps == []
    stream.end(dag)
