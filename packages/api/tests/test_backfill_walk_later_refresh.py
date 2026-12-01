"""A Backfill walk's later-file refresh, driven through the process orchestrator.

Approximate fleet files are seeded from the ensure baseline through the turn
after the shell. The shell is submitted with Backfill earlier turns on, and
the walk runs its real fleet and scores steps and persists on the process
orchestrator and pool. The walk player is the viewpoint owner, whose scores
steps close on admission without a solve, so every hop finalizes.

Every living fleet save runs the later-file refresh. A refresh put is a
ledger put made inside that refresh, so each hop's own leg writes are not
counted. A turn the walk hops is left to its own hop: no refresh puts. A
later turn the walk does not hop is rewritten by the last fleet hop's two
saves (observation and finalization) only. Publishes are counted at
``publish_saved_host_turn_ledger``, the entry every save publishes through to
an open fleet stream at the saved turn.
"""

from __future__ import annotations

import threading
from collections import Counter
from dataclasses import dataclass

import pytest
from api.analytics.fleet import approximate_fleet, fleet_table_stream_scheduler
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService, PutLedgerResult
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute.orchestrator import ComputeRequest
from api.compute.runtime import get_compute_orchestrator
from api.concepts.accelerated_scoreboard import accelerated_ensure_floor
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.storage.memory_asset import MemoryAssetBackend

from tests.export_chain_test_fixtures import enable_backfill_earlier_turns
from tests.off_mode_catch_up_helpers import context_at_turn, store_generation
from tests.on_walk_helpers import fleet_persistence, shell_scope
from tests.scores_exports_helpers import first_player_id
from tests.walk_band_helpers import (
    SHELL_TURN,
    WALK_GENERATION,
    WALK_TIMEOUT_SECONDS,
    WALK_TURNS,
)

# A hop's living saves: its observation persist and its finalization.
SAVES_PER_HOP = 2


class _RefreshingThread(threading.local):
    """Whether this thread is inside a later-file refresh."""

    is_refreshing = False


class _LaterFileWrites:
    """Refresh puts and publishes per host turn, and how many refreshes have ended."""

    def __init__(self) -> None:
        self.refresh_puts: Counter[int] = Counter()
        self.publishes: Counter[int] = Counter()
        self._refreshes_ended = 0
        self._changed = threading.Condition()
        self._thread = _RefreshingThread()

    def record(self, monkeypatch, persistence: FleetSnapshotPersistenceService) -> None:
        put_ledger = persistence.put_ledger
        refresh = approximate_fleet.refresh_following_approximate_fleets

        def counted_put(*args, **kwargs) -> PutLedgerResult:
            if self._thread.is_refreshing:
                turn_number = args[2]
                with self._changed:
                    self.refresh_puts[turn_number] += 1
            return put_ledger(*args, **kwargs)

        def counted_refresh(**kwargs) -> None:
            self._thread.is_refreshing = True
            try:
                refresh(**kwargs)
            finally:
                self._thread.is_refreshing = False
                with self._changed:
                    self._refreshes_ended += 1
                    self._changed.notify_all()

        def counted_publish(*, turn_number: int, **_kwargs) -> None:
            with self._changed:
                self.publishes[turn_number] += 1

        monkeypatch.setattr(persistence, "put_ledger", counted_put)
        monkeypatch.setattr(
            approximate_fleet, "refresh_following_approximate_fleets", counted_refresh
        )
        monkeypatch.setattr(
            fleet_table_stream_scheduler, "publish_saved_host_turn_ledger", counted_publish
        )

    def wait_for_refreshes(self, count: int) -> None:
        """Wait for ``count`` refreshes; a node completes before its persist's refresh runs."""
        with self._changed:
            assert self._changed.wait_for(
                lambda: self._refreshes_ended >= count, timeout=WALK_TIMEOUT_SECONDS
            )


@dataclass(frozen=True)
class _WalkShape:
    """A shell's walk: the turns it hops for fleet, and the later turns it only refreshes."""

    root_analytic_id: str
    fleet_hop_turns: tuple[int, ...]
    refreshed_turns: tuple[int, ...]


_FLEET_ROOTED = _WalkShape(
    root_analytic_id=FLEET_ANALYTIC_ID,
    fleet_hop_turns=WALK_TURNS,
    refreshed_turns=(SHELL_TURN + 1,),
)
# The scoreboard shell's top fleet hop is the turn below the shell.
_SCOREBOARD_ROOTED = _WalkShape(
    root_analytic_id=SCORES_ANALYTIC_ID,
    fleet_hop_turns=WALK_TURNS[:-1],
    refreshed_turns=(SHELL_TURN, SHELL_TURN + 1),
)


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="every hop's living save rewrites every later approximate file, so a walk's "
    "refresh puts and publishes grow with each hop below them",
)
@pytest.mark.parametrize(
    "walk", [_FLEET_ROOTED, _SCOREBOARD_ROOTED], ids=["fleet-rooted", "scoreboard-rooted"]
)
def test_a_walk_leaves_each_hop_turn_to_its_own_hop(sample_turn, monkeypatch, walk: _WalkShape):
    scores_rows = InferenceRowPersistenceService(MemoryAssetBackend(initial={}))
    host, ctx = context_at_turn(sample_turn, SHELL_TURN + 1, persistence=scores_rows)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)
    persistence = fleet_persistence(ctx)
    assert accelerated_ensure_floor(host.settings, SHELL_TURN) == WALK_TURNS[0]
    for turn in range(WALK_TURNS[0], SHELL_TURN + 2):
        store_generation(
            persistence,
            ctx.game_id,
            ctx.perspective,
            turn,
            player_id,
            WALK_GENERATION,
            ship_id=turn,
        )
    writes = _LaterFileWrites()
    writes.record(monkeypatch, persistence)
    orchestrator = get_compute_orchestrator()

    shell = orchestrator.submit(
        ComputeRequest(
            scope=shell_scope(ctx, walk.root_analytic_id, SHELL_TURN, player_id), ctx=ctx
        )
    ).wait(timeout=WALK_TIMEOUT_SECONDS)

    assert shell.state == "complete"
    fleet_hop_turns = tuple(
        sorted(scope.turn for scope in orchestrator.nodes if scope.analytic_id == FLEET_ANALYTIC_ID)
    )
    assert fleet_hop_turns == walk.fleet_hop_turns
    writes.wait_for_refreshes(SAVES_PER_HOP * len(fleet_hop_turns))
    hop_turn_refresh_puts = {turn: writes.refresh_puts[turn] for turn in fleet_hop_turns}
    later_turn_writes = {
        turn: (writes.refresh_puts[turn], writes.publishes[turn]) for turn in walk.refreshed_turns
    }
    assert hop_turn_refresh_puts == dict.fromkeys(fleet_hop_turns, 0), hop_turn_refresh_puts
    assert all(
        puts <= SAVES_PER_HOP and publishes <= SAVES_PER_HOP
        for puts, publishes in later_turn_writes.values()
    ), later_turn_writes
