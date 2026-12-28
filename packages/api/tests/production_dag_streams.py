"""Real fleet and scores table streams on the production DAG (``production_dag_harness``).

``open_stream`` connects one for the harness player at the stream turn, unless told
other players or another turn, read on its own thread. ``settle`` runs queued compute on the test
thread until the stream's work has settled (``is_settled``), and
``OpenStream.settled_row`` is what its client then shows.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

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
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute.scope import ComputeScope
from api.streaming.table_stream.controller_base import TableStreamControllerBase
from api.streaming.table_stream.stream_scheduler import TableStreamScheduler

from tests.production_dag_harness import (
    STREAM_TURN,
    WAIT_SECONDS,
    ProductionDag,
    are_scheduled_rows_read,
    wait_until,
)
from tests.table_stream_test_helpers import end_stream_inline
from tests.turn_stored_harness_helpers import GAME_ID, PERSPECTIVE, USERNAME

_TERMINAL_TYPES = frozenset({"complete", "error"})

type _TableStreamScope = InferenceStreamScope | FleetTableStreamScope


@dataclass(frozen=True)
class StreamKind:
    """How a test opens, finds and ends one analytic's table stream at a turn."""

    open_events: Callable[[ProductionDag, int, tuple[int, ...]], Iterator[dict[str, object]]]
    scope_at: Callable[[int], _TableStreamScope]
    scheduler: Callable[[ProductionDag], TableStreamScheduler]
    controller_for_scope: Callable[[_TableStreamScope], TableStreamControllerBase | None]
    terminal_fields: tuple[str, ...]


STREAM_KINDS = {
    SCORES_ANALYTIC_ID: StreamKind(
        open_events=lambda dag, turn, player_ids: (
            dag.game.stack.analytics.iter_scores_table_inference_stream(
                GAME_ID, PERSPECTIVE, turn, player_ids, username=USERNAME
            )
        ),
        scope_at=lambda turn: InferenceStreamScope(GAME_ID, PERSPECTIVE, turn),
        scheduler=lambda dag: dag.scores_scheduler,
        controller_for_scope=scores_controller_for_scope,
        terminal_fields=("type", "status", "summary"),
    ),
    FLEET_ANALYTIC_ID: StreamKind(
        open_events=lambda dag, turn, player_ids: dag.game.stack.analytics.iter_fleet_table_stream(
            GAME_ID, PERSPECTIVE, turn, player_ids, username=USERNAME
        ),
        scope_at=lambda turn: FleetTableStreamScope(GAME_ID, PERSPECTIVE, turn),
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
class SettledRow:
    """What a settled row shows: its terminal, its last painted gaps and its label."""

    terminal: dict[str, object]
    evidence_gaps: list[str] | None
    label: str | None


@dataclass
class OpenStream:
    """A real table stream, consumed on its own thread."""

    kind: StreamKind
    scope: _TableStreamScope
    events: list[dict[str, object]] = field(default_factory=list)
    thread: threading.Thread | None = None

    def has_ended(self) -> bool:
        """Whether the consumer has read the stream to its end."""
        return self.thread is not None and not self.thread.is_alive()

    def has_terminal_after(self, start: int) -> bool:
        return any(event.get("type") in _TERMINAL_TYPES for event in self.events[start:])

    def settled_row(self, start: int = 0) -> SettledRow:
        """The row as the client holds it after the events read since ``start``.

        A read past an earlier terminal (``start > 0``) refuses while the
        consumer is still reading: the stream may hand over the scheduled run's
        terminal just after ``is_settled`` holds (``are_scheduled_rows_read``),
        so only a stream that has ended (``end``) shows its settled row.
        """
        assert start == 0 or self.has_ended(), (
            "read a row settled past an earlier terminal only after end() joined the consumer"
        )
        events = self.events[start:]
        terminal = next(event for event in reversed(events) if event.get("type") in _TERMINAL_TYPES)
        evidence_gaps = next(
            (event["evidenceGaps"] for event in reversed(events) if "evidenceGaps" in event),
            None,
        )
        return SettledRow(
            terminal={name: terminal.get(name) for name in self.kind.terminal_fields},
            evidence_gaps=evidence_gaps,
            label=_settled_label(evidence_gaps),
        )

    def end(self, dag: ProductionDag) -> None:
        """End the stream as its client leaving would, and join its consumer."""
        controller = self.kind.controller_for_scope(self.scope)
        assert controller is not None
        end_stream_inline(self.kind.scheduler(dag), self.scope, controller.stream_token)
        assert self.thread is not None
        self.thread.join(timeout=WAIT_SECONDS)
        assert self.has_ended(), "the stream consumer did not end with the stream"


def open_stream(
    dag: ProductionDag,
    analytic_id: str,
    *,
    turn: int = STREAM_TURN,
    player_ids: tuple[int, ...] | None = None,
) -> OpenStream:
    """Connect a stream as the SPA does; return once its controller is attached.

    It shows the harness player's row alone unless ``player_ids`` names the rows.
    """
    kind = STREAM_KINDS[analytic_id]
    stream = OpenStream(kind=kind, scope=kind.scope_at(turn))
    events = kind.open_events(dag, turn, player_ids or (dag.player_id,))

    def consume() -> None:
        try:
            for event in events:
                stream.events.append(event)
        finally:
            events.close()

    stream.thread = threading.Thread(target=consume, name=f"{analytic_id}-stream", daemon=True)
    stream.thread.start()
    wait_until(lambda: kind.controller_for_scope(stream.scope) is not None)
    return stream


def record_held_wakes(dag: ProductionDag, monkeypatch) -> list[object]:
    """Record each held-solution update in place of the wake it would start."""
    held: list[object] = []
    monkeypatch.setattr(dag.scores_scheduler, "_on_held_solutions_updated", held.append)
    return held


def is_compute_idle(dag: ProductionDag) -> bool:
    return all(node.state in {"complete", "failed"} for node in dag.orchestrator.nodes.values())


def run_until(
    dag: ProductionDag,
    predicate: Callable[[], bool],
    *,
    hold: Callable[[ComputeScope, str], bool] = lambda *_: False,
) -> None:
    """Run queued steps but the held ones on this thread until ``predicate`` holds.

    Polls under one ``WAIT_SECONDS`` deadline; a timeout says whether the
    background lane still had work pending.
    """
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        dag.run_recorded(hold=hold)
        if predicate():
            return
        assert time.monotonic() < deadline, (
            f"not settled within {WAIT_SECONDS}s (background lane "
            f"{'idle' if is_background_lane_idle(dag) else 'still has work pending'})"
        )
        time.sleep(0.01)


def is_background_lane_idle(dag: ProductionDag) -> bool:
    """Whether no background lane item is pending, read without waiting."""
    return dag.orchestrator.drain_background_lane(timeout=0)


def is_compute_settled(dag: ProductionDag) -> bool:
    """Whether compute is idle with no background lane item pending.

    Reads without waiting, so ``run_until``'s loop does the waiting. A lane
    item may submit more work before it stops counting as pending, so idle is
    read again after the lane.
    """
    return is_compute_idle(dag) and is_background_lane_idle(dag) and is_compute_idle(dag)


def is_settled(dag: ProductionDag, stream: OpenStream, start: int = 0) -> bool:
    """Whether the stream's work has settled since ``start``, as far as this thread can see.

    The stream has read a terminal since ``start``; compute is settled
    (``is_compute_settled``); and the stream has read the terminal of each
    row's scheduled run, so a terminal of an earlier run cannot pass for it.
    """
    controller = stream.kind.controller_for_scope(stream.scope)
    return (
        stream.has_terminal_after(start)
        and is_compute_settled(dag)
        and controller is not None
        and are_scheduled_rows_read(controller)
    )


def settle(dag: ProductionDag, stream: OpenStream, start: int = 0) -> None:
    """Run queued compute until the stream's work has settled since ``start`` (``is_settled``)."""
    run_until(dag, lambda: is_settled(dag, stream, start))
