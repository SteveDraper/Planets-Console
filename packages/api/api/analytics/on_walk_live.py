"""Re-admit live fleet and scoreboard rows when Backfill earlier turns turns on.

A turn with no live stream stays quiet. Each stream re-admits only the players
it was opened for, and never a player eliminated on its turn: that player has
no walk, so the row is left as it is. One player does not wait for another.

Each live row gets exactly the admission a fresh connect with the setting on
would give it (``readmit_player``): a row connect would schedule (no stored
result, or one whose evidence the walk would complete) is rescheduled, which
paints it as connect would, accepts it and submits its on-walk; a row connect
would finish from what is stored is left alone. A player's scoreboard row is
re-admitted before its fleet row, so the fleet walk's graft of that
scoreboard joins the scoreboard's run instead of racing it.

A player who still has a non-terminal fleet or scoreboard node from an
off-setting walk is re-admitted after that node completes, and only while
the setting is still on and that stream's own controller is still attached:
a stream reopened at the same scope admits its own rows. A failed off-setting
node is terminal for the wait. A running off-setting scoreboard does not
absorb the on-walk by attach.

Each player's re-admits run on that player's own background thread, off the
thread that turned the setting on and off the orchestrator listener that saw
the blocker finish. A re-admit may fetch missing earlier turns from
Planets.nu before it plans the walk, so one player's slow fetch does not hold
another player's re-admit, the settings write, or the listener. These threads
hold a turn-fetch permit for each whole re-admit (``permit_turn_fetch``), so
they fill their own chains, and re-admits held until a submit's root plans
close fill there too. A shell whose re-admit raises is logged and skipped, so
one player's failure does not stop the others. A stream with no query
context is skipped quietly. The setting stays stored: a stream attached while
the setting is on admits its own rows.
"""

from __future__ import annotations

import logging
import threading
import weakref
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from typing import NamedTuple

from api.analytics.export_context import AnalyticQueryContext
from api.analytics.fleet.eliminated_player import player_has_on_walk_root
from api.analytics.fleet_walk_analytics import (
    FLEET_WALK_ANALYTIC_IDS,
    FLEET_WALK_READMIT_ORDER,
)
from api.analytics.walk_shell_watch import live_walk_shells
from api.compute.orchestrator import ComputeOrchestrator
from api.compute.orchestrator_observers import ScopeLifecycleSnapshot
from api.compute.runtime import get_compute_orchestrator
from api.compute.scope import ComputeScope
from api.streaming.table_stream.registry_catalog import LiveTableStream

logger = logging.getLogger(__name__)


class _PlayerKey(NamedTuple):
    game_id: int
    perspective: int
    player_id: int

    @classmethod
    def of(cls, scope: ComputeScope) -> _PlayerKey:
        return cls(scope.game_id, scope.perspective, scope.player_id)


@dataclass(frozen=True)
class _LiveShell:
    """One player's on-walk root on one live stream, with the stream's query context."""

    compute_scope: ComputeScope
    stream: LiveTableStream
    ctx: AnalyticQueryContext

    @property
    def readmit_rank(self) -> int:
        """The shell's place in its player's re-admits (``FLEET_WALK_READMIT_ORDER``)."""
        return FLEET_WALK_READMIT_ORDER.index(self.compute_scope.analytic_id)


def submit_on_walks_for_live_streams(
    game_id: int,
    *,
    orchestrator: ComputeOrchestrator | None = None,
) -> list[Future[None]]:
    """Re-admit each roster player's row on each live fleet or scoreboard stream.

    Returns without waiting for any re-admit, with one future per player that
    resolves once that player's shells have been re-admitted or skipped. A
    player waiting on an off-setting walk shares the pending waiter's future.
    No live stream does not create an orchestrator. Homeworld streams are not
    scanned.
    """
    shells = _live_shells(game_id)
    if not shells:
        return []
    orch = orchestrator if orchestrator is not None else get_compute_orchestrator()
    by_player: dict[_PlayerKey, list[_LiveShell]] = {}
    for shell in shells:
        by_player.setdefault(_PlayerKey.of(shell.compute_scope), []).append(shell)
    submitted: list[Future[None]] = []
    for player, player_shells in by_player.items():
        if _has_off_setting_walk(orch, player):
            submitted.append(_pending_on_walks(orch).wait(orch, player, player_shells))
        else:
            player_submitted: Future[None] = Future()
            _start_submit(orch, player, player_shells, player_submitted)
            submitted.append(player_submitted)
    return submitted


class _PendingOnWalks:
    """One orchestrator's pending off-setting waiters, at most one per player.

    Each pending waiter's outcome listener on the orchestrator holds the
    waiter, and the waiter holds this registry. Nothing else holds it
    strongly, so a waiter whose blocker never becomes terminal lives no
    longer than its orchestrator.
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.waiters: dict[_PlayerKey, _OffSettingWalkWaiter] = {}

    def wait(
        self,
        orchestrator: ComputeOrchestrator,
        player: _PlayerKey,
        shells: list[_LiveShell],
    ) -> Future[None]:
        """Re-admit ``shells`` once the player's off-setting nodes are terminal.

        A later wait for a pending player replaces the shells that waiter
        re-admits and returns that waiter's future.
        """
        with self.lock:
            pending = self.waiters.get(player)
            if pending is not None:
                pending.shells = shells
                return pending.submitted
            waiter = _OffSettingWalkWaiter(self, orchestrator, player, shells)
            self.waiters[player] = waiter
        waiter.start()
        return waiter.submitted


class _OffSettingWalkWaiter:
    """Re-admits one player's shells once that player's off-setting nodes are terminal.

    A blocker that clears starts one background re-admit of each live shell, and
    ``submitted`` resolves when it ends. The pending entry is removed when the
    waiter finishes, and its listener is unregistered.

    The listener is registered before the first check, and the listener and
    that check share one ``_try_finish``, so a node that completes in between
    is re-admitted once. A parked node stays a blocker. A failed node is
    terminal. A non-terminal off-setting scoreboard is a blocker, so the
    on-walk is not attached to the node that walk opened.
    """

    def __init__(
        self,
        pending: _PendingOnWalks,
        orchestrator: ComputeOrchestrator,
        player: _PlayerKey,
        shells: list[_LiveShell],
    ) -> None:
        self._pending = pending
        self._orchestrator = orchestrator
        self._player = player
        self.shells = shells
        self.submitted: Future[None] = Future()
        self._unregister: Callable[[], None] | None = None

    def start(self) -> None:
        unregister = self._orchestrator.observers.register_scope_outcome_listener(self._on_outcome)
        with self._pending.lock:
            self._unregister = unregister
            is_pending = self._is_pending_locked()
        if not is_pending:
            unregister()
            return
        self._try_finish()

    def _is_pending_locked(self) -> bool:
        return self._pending.waiters.get(self._player) is self

    def _on_outcome(self, snapshot: ScopeLifecycleSnapshot) -> None:
        if (
            snapshot.state in {"complete", "failed"}
            and snapshot.scope.analytic_id in FLEET_WALK_ANALYTIC_IDS
            and _PlayerKey.of(snapshot.scope) == self._player
        ):
            self._try_finish()

    def _try_finish(self) -> None:
        if _has_off_setting_walk(self._orchestrator, self._player):
            return
        with self._pending.lock:
            if not self._is_pending_locked():
                return
            del self._pending.waiters[self._player]
            shells = self.shells
            unregister = self._unregister
        if unregister is not None:
            unregister()
        _start_submit(self._orchestrator, self._player, shells, self.submitted)


_pending_lock = threading.Lock()
_pending_by_orchestrator: weakref.WeakKeyDictionary[
    ComputeOrchestrator, weakref.ref[_PendingOnWalks]
] = weakref.WeakKeyDictionary()


def _pending_on_walks(orchestrator: ComputeOrchestrator) -> _PendingOnWalks:
    """Return the orchestrator's pending registry, creating it when none is alive.

    The map holds the orchestrator and its registry only weakly. A waiter
    holds its shells, and a live stream's controller can hold the
    orchestrator, so a strong registry here would keep an abandoned
    orchestrator alive. A registry with no pending waiter may be dropped and
    is created again on the next wait.
    """
    with _pending_lock:
        registry_ref = _pending_by_orchestrator.get(orchestrator)
        pending = registry_ref() if registry_ref is not None else None
        if pending is None:
            pending = _PendingOnWalks()
            _pending_by_orchestrator[orchestrator] = weakref.ref(pending)
        return pending


def _start_submit(
    orchestrator: ComputeOrchestrator,
    player: _PlayerKey,
    shells: list[_LiveShell],
    submitted: Future[None],
) -> None:
    """Re-admit one player's ``shells`` on a new thread and resolve ``submitted`` when done."""

    def run() -> None:
        try:
            _readmit_shells(orchestrator, shells)
        except Exception as exc:
            logger.exception(
                "On-walk re-admits failed for game %s perspective %s player %s",
                player.game_id,
                player.perspective,
                player.player_id,
            )
            submitted.set_exception(exc)
            return
        submitted.set_result(None)

    threading.Thread(
        target=run,
        name=f"on-walk-submit-{player.game_id}-{player.perspective}-{player.player_id}",
        daemon=True,
    ).start()


def _readmit_shells(orchestrator: ComputeOrchestrator, shells: list[_LiveShell]) -> None:
    """Re-admit one player's live shells in ``FLEET_WALK_READMIT_ORDER``, each contained."""
    for shell in sorted(shells, key=lambda shell: shell.readmit_rank):
        if not shell.stream.is_live():
            continue
        # Re-check the stored setting immediately before the re-admit so a
        # thread that lost the race to a toggle-off leaves the row alone; the
        # submission open is resolved separately at submit.
        if not shell.ctx.backfill_earlier_turns_enabled():
            continue
        scope = shell.compute_scope
        try:
            with orchestrator.permit_turn_fetch(), orchestrator.permit_opening_turn_fetch():
                shell.stream.controller.readmit_player(scope.player_id)
        except Exception:
            logger.exception(
                "On-walk re-admit failed for game %s perspective %s turn %s player %s (%s)",
                scope.game_id,
                scope.perspective,
                scope.turn,
                scope.player_id,
                scope.analytic_id,
            )


def _has_off_setting_walk(orchestrator: ComputeOrchestrator, player: _PlayerKey) -> bool:
    """Whether the player has a non-terminal fleet or scores node opened with the setting off."""
    return any(
        not submission_open.backfill_earlier_turns
        for submission_open in orchestrator.non_terminal_submission_opens_for_player(
            game_id=player.game_id,
            perspective=player.perspective,
            player_id=player.player_id,
            analytic_ids=FLEET_WALK_ANALYTIC_IDS,
        )
    )


def _live_shells(game_id: int) -> list[_LiveShell]:
    """The game's live walk shells that have an on-walk to re-admit.

    A stream with no query context has nothing to submit with, and a player
    eliminated on the shell turn has no walk.
    """
    shells: list[_LiveShell] = []
    for walk_shell in live_walk_shells():
        key = walk_shell.key
        controller = walk_shell.stream.controller
        ctx = controller.query_context
        if key.game_id != game_id or ctx is None:
            continue
        if not player_has_on_walk_root(controller.turn, key.player_id):
            continue
        shells.append(
            _LiveShell(
                compute_scope=walk_shell.own_scope,
                stream=walk_shell.stream,
                ctx=ctx,
            )
        )
    return shells
