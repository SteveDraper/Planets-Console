"""What a saved re-run of a scores row does to the player's later work.

A re-run solves a stored row again at a higher search effort level. Saving it is a
third kind of scoreboard persist: it neither stamps nor bumps the player's evidence
mark, and it does not run the superseded-row cascade.

- The same answer leaves every ledger, the mark and running work alone. Like a
  stamp, it wakes the player's failed live fleet rows from its turn on.
- Another answer makes the fleet at the affected turns stale
  (:func:`rerun_affected_turns`). One orchestrator lock hold stops the player's
  work there, reopens the mark and deletes those ledgers. A stopped node does not
  requeue on its old plan, which would store a ledger with no prior fleet. One
  wake then rebuilds the turn's own fleet and restarts the live rows.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from functools import partial

from api.analytics.export_types import ExportScope
from api.analytics.fleet.compute_scope import fleet_compute_scope
from api.analytics.fleet.persistence import DeletedLedgers, FleetSnapshotPersistenceService
from api.analytics.fleet_walk_analytics import FLEET_WALK_ANALYTIC_IDS
from api.analytics.scores.epoch import scores_compute_scope
from api.analytics.walk_row_reschedule import reschedule_walk_rows
from api.analytics.walk_shell_watch import LiveWalkShell
from api.callback_containment import FailureCollector
from api.compute.in_flight_settle import PlayerWork
from api.compute.orchestrator_state import ComputeRequest
from api.compute.scope import ComputeScope
from api.compute.submission_open import SubmissionOpen
from api.services.evidence_bump import (
    RerunSettlePolicy,
    failed_fleet_rows,
    player_live_walk_rows,
    rerun_affected_turns,
)
from api.services.in_flight_orchestrator import InFlightOrchestrator
from api.services.inference_row_persistence_service import RerunPersist
from api.services.stored_turn_info_reader import TurnSettingsReader


@dataclass(frozen=True)
class SavedRerun:
    """One saved re-run: the row it replaced, its outcome, and what it acts through.

    Call :meth:`follow_up` with no lock held.
    """

    game_id: int
    perspective: int
    host_turn: int
    player_id: int
    persist: RerunPersist
    fleet: FleetSnapshotPersistenceService
    orchestrator: InFlightOrchestrator
    settings_for: TurnSettingsReader

    def follow_up(self) -> None:
        """Do what the saved answer asks for."""
        if self.persist.is_new_evidence:
            self._replace_later_fleet()
        else:
            self._wake_failed_fleet_rows()

    def _wake_failed_fleet_rows(self) -> None:
        rows = failed_fleet_rows(self._live_rows(), self.orchestrator, host_turn=self.host_turn)
        if rows:
            self.orchestrator.run_in_background_lane(partial(reschedule_walk_rows, rows))

    def _replace_later_fleet(self) -> None:
        """Stop the affected work and delete the affected ledgers in one step, then wake.

        A failed delete or notification is contained, the wake is still posted, and
        the first failure is raised after it. The turn's settings are read before any
        lock. The live rows are scanned after the delete, so a row that opened during
        it either planned on the new state or had its work stopped.
        """
        affected = rerun_affected_turns(
            self.settings_for(self.game_id, self.perspective, self.host_turn), self.host_turn
        )
        failures = FailureCollector()
        reopened: list[DeletedLedgers] = []

        def reopen_ledgers() -> None:
            reopened.append(
                self.fleet.reopen_player_ledgers(
                    self.game_id, self.perspective, self.player_id, affected
                )
            )

        self.orchestrator.settle_in_flight_work(
            PlayerWork(
                game_id=self.game_id,
                perspective=self.perspective,
                player_id=self.player_id,
                analytic_ids=FLEET_WALK_ANALYTIC_IDS,
            ),
            RerunSettlePolicy(kept_scope=self._own_scope(), affected=affected),
            then=partial(failures.run, reopen_ledgers, "Fleet ledgers delete"),
        )
        self.orchestrator.drain_post_lock_callbacks()
        for deleted in reopened:
            if deleted.deferred_notification is not None:
                failures.run(deleted.deferred_notification, "Fleet ledgers delete")
        rows = tuple(row for row in self._live_rows() if affected.includes(row.key.turn))
        self.orchestrator.run_in_background_lane(partial(self._wake, rows))
        if failures.first_error is not None:
            raise failures.first_error

    def _own_scope(self) -> ComputeScope:
        return scores_compute_scope(
            ExportScope(
                game_id=self.game_id,
                perspective=self.perspective,
                turn=self.host_turn,
                player_id=self.player_id,
            )
        )

    def _live_rows(self) -> tuple[LiveWalkShell, ...]:
        return player_live_walk_rows(self.game_id, self.perspective, self.player_id)

    def _wake(self, rows: Iterable[LiveWalkShell]) -> None:
        """Rebuild the turn's own fleet, then restart ``rows``; runs on the background lane.

        The fleet goes first, so that no later row plans it as a catch-up hop, which
        stores no final ledger. It is submitted outside the Backfill walk under
        either setting, so planning it never moves the mark, and ``force_fresh``,
        so it does not join the finished node.

        The scoreboard row whose stream still has this run installed is left out: a
        reschedule would cancel the run. Any other stream shows the replaced answer
        and is restarted. The rows restart even when the submit raises.
        """
        try:
            self.orchestrator.submit_deferring_turn_fetch(
                ComputeRequest(
                    scope=fleet_compute_scope(
                        game_id=self.game_id,
                        perspective=self.perspective,
                        turn=self.host_turn,
                        player_id=self.player_id,
                    ),
                    force_fresh=True,
                    ctx=self.persist.query_context,
                    submission_open=SubmissionOpen(
                        open_turn=self.host_turn, backfill_earlier_turns=False
                    ),
                )
            )
        finally:
            reschedule_walk_rows(
                row
                for row in rows
                if self.persist.run_id not in row.stream.controller.scheduled_run_ids()
            )
