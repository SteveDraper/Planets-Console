"""Coordinate scores inference persistence invalidation and in-place stream reschedule."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from functools import partial

from api.analytics.fleet.compute_orchestration import wake_fleet_scope
from api.analytics.fleet.fleet_table_stream_registry import reschedule_fleet_table_player
from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope
from api.analytics.fleet.ledger_persisted_event import FleetLedgerPersistedEvent
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.fleet_walk_analytics import FLEET_WALK_ANALYTIC_IDS
from api.analytics.military_score_inference.inference_scheduler import (
    InferenceRowScheduler,
    get_inference_row_scheduler,
)
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.military_score_inference.inference_table_stream_registry import (
    cancel_inference_rows_queued,
    reschedule_all_inference_rows,
    reschedule_inference_row,
)
from api.analytics.off_mode import MarkPersist, off_mode_mark_persist
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.analytics.walk_row_reschedule import reschedule_walk_rows
from api.analytics.walk_shell_watch import LiveWalkShell
from api.callback_containment import FailureCollector
from api.compute.in_flight_settle import PlayerWork
from api.compute.orchestrator import ComputeOrchestrator
from api.compute.scope import ComputeScope
from api.concepts.accelerated_scoreboard import prior_chain_turn
from api.models.turn_write import TurnWrite
from api.services.evidence_bump import (
    BumpRecompute,
    DurableRecompute,
    FleetScopeWake,
    HeldRecompute,
    LiveRowWake,
    StaleLedgers,
    WakeTarget,
    claim_player_open_roots,
    ledger_deletes_for,
    player_game_live_walk_rows,
    player_live_walk_rows,
    resolve_durable_scores_evidence,
)
from api.services.in_flight_orchestrator import (
    InFlightOrchestrator,
    OrchestratorResolver,
    in_flight_orchestrator,
)
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.services.player_scores_row_sweep import RowsSuperseded, RowsSupersededPartially
from api.services.stored_turn_info_reader import TurnSettingsReader


def mask_change_bumps(
    deleted: RowsSuperseded,
    live_rows: Iterable[LiveWalkShell],
    *,
    player_id: int,
    request_perspective: int,
    request_turn: int,
) -> dict[int, int]:
    """The perspectives a hull mask change bumps, each with the turn to bump from.

    A perspective is affected when the sweep deleted rows of ``player_id`` there,
    when ``live_rows`` (the player's live rows in this game) hold a
    scoreboard row there, or when it is the request perspective (at
    ``request_turn``). Its bump turn is the earliest of its affected turns.
    Live fleet rows do not count: a fleet ledger below the earliest swept turn
    never read a swept row. Perspectives ascend.
    """
    affected = [(request_perspective, request_turn)]
    affected.extend(
        (perspective, host_turn)
        for perspective, by_player in deleted.rows.items()
        for host_turn in by_player.get(player_id, ())
    )
    affected.extend(
        (row.key.perspective, row.key.turn)
        for row in live_rows
        if row.stream.analytic_id == SCORES_ANALYTIC_ID
    )
    earliest: dict[int, int] = {}
    for perspective, turn in affected:
        earliest[perspective] = min(turn, earliest.get(perspective, turn))
    return dict(sorted(earliest.items()))


def _no_process_orchestrator() -> ComputeOrchestrator | None:
    """No orchestrator is wired, so none can be in flight."""
    return None


class InferenceInvalidationService:
    def __init__(
        self,
        persistence: InferenceRowPersistenceService,
        scheduler: InferenceRowScheduler | None = None,
        *,
        turn_settings: TurnSettingsReader,
        fleet_persistence: FleetSnapshotPersistenceService | None = None,
        orchestrator: OrchestratorResolver = _no_process_orchestrator,
    ) -> None:
        self._persistence = persistence
        self._scheduler = scheduler
        self._turn_settings = turn_settings
        self._fleet_persistence = fleet_persistence
        self._resolve_orchestrator = orchestrator
        # Cascade wake targets of each stored turn, kept by invalidate_for_turn_write
        # until the wake the fan-out always posts after it (wake_for_turn_write) pops them.
        self._turn_write_wakes: dict[TurnWrite, tuple[WakeTarget, ...]] = {}
        self._turn_write_wakes_lock = threading.Lock()

    def _current_orchestrator(self) -> InFlightOrchestrator:
        """Process orchestrator for this persist, or a stand-in when none exists.

        The stand-in does not start a worker pool. It has no in-flight roots
        and nothing to settle.
        """
        return in_flight_orchestrator(self._resolve_orchestrator())

    def _scheduler_instance(self) -> InferenceRowScheduler:
        if self._scheduler is not None:
            return self._scheduler
        return get_inference_row_scheduler()

    def _scope(self, game_id: int, perspective: int, host_turn: int) -> InferenceStreamScope:
        return InferenceStreamScope(
            game_id=game_id,
            perspective=perspective,
            turn_number=host_turn,
        )

    def cascade_superseded(
        self,
        report: RowsSuperseded,
        failures: FailureCollector,
    ) -> tuple[WakeTarget, ...]:
        """Delete the fleet ledgers ``report`` makes stale and bump their epochs; say what to wake.

        :func:`ledger_deletes_for` names the stale ledgers: when a player's
        first reliable row N is superseded, its ledgers at every backfill turn.
        Each player's are deleted in one hold with its player-epoch and
        turn-generation bumps (``delete_player_ledgers``), so a fleet write
        built before the delete is refused at ``put_ledger``. The fleet-age
        removal then runs here, with no lock held. The evidence mark, and so
        ``appliesFromTurn``, never moves.

        Returns the player's live fleet and scoreboard rows at those turns,
        scanned after the delete: their work was refused, and :meth:`wake`
        re-submits it when the dispatcher chooses. Each step is contained in
        ``failures``, so one player's failure leaves the other players'
        cascade in place; the dispatcher raises the first failure after its
        own work. Call it with no lock held.
        """
        fleet = self._fleet_persistence
        if fleet is None or not report.rows:
            return ()
        stale: list[StaleLedgers] = []
        failures.run(
            lambda: stale.extend(ledger_deletes_for(report, self._turn_settings)),
            "Superseded rows cascade",
        )
        targets: list[WakeTarget] = []
        for ledgers in stale:
            failures.run(
                partial(_delete_stale_ledgers, fleet, report.game_id, ledgers, targets),
                "Superseded rows cascade",
            )
        return tuple(targets)

    def _post_wake(self, targets: tuple[WakeTarget, ...]) -> None:
        """Run :meth:`wake` on the orchestrator's background lane when there is a target."""
        if targets:
            self._current_orchestrator().run_in_background_lane(partial(self.wake, targets))

    def invalidate_for_turn_write(self, write: TurnWrite) -> None:
        """Delete the scores rows a stored turn invalidates, then cascade what they superseded.

        The rows at :meth:`host_turns_for_turn_write` are deleted, and
        :meth:`cascade_superseded` runs on every row that went, the rows of a
        delete that failed partway included. Storing turn N or N+1 removes
        row N, so the cascade's deletes and bumps land here, in the fan-out's
        invalidator phase, before the scores re-admit. Its wake targets are
        kept for :meth:`wake_for_turn_write`. Both steps are contained, and
        the first failure is raised once the targets are kept.
        """
        failures = FailureCollector()
        superseded = _superseded_by(
            write.game_id, partial(self._persistence.invalidate_for_turn_write, write), failures
        )
        targets = self.cascade_superseded(superseded, failures)
        if targets:
            with self._turn_write_wakes_lock:
                self._turn_write_wakes[write] = (*self._turn_write_wakes.get(write, ()), *targets)
        if failures.first_error is not None:
            raise failures.first_error

    def cancel_for_turn_write(self, write: TurnWrite) -> None:
        """Cancel the open streams' row runs at the stored turn's host turns.

        Each run gets lifecycle CANCEL and a queued abort of its node
        (:meth:`~InferenceRowScheduler.cancel_run_queued`) through its
        stream's scheduler, the one :meth:`wake_for_turn_write` re-admits
        through: nothing plans, submits or drains, so this is safe inside an
        open root plan. The streams keep their scheduled rows for the wake.
        """
        for host_turn in self._persistence.host_turns_for_turn_write(write):
            cancel_inference_rows_queued(self._scope(write.game_id, write.perspective, host_turn))

    def wake_for_turn_write(self, write: TurnWrite) -> None:
        """Re-admit the open streams' rows at the stored turn's host turns, then wake the cascade's.

        ``force_schedule`` keeps a re-admitted row from painting a cached
        complete over its replaced node. The reschedule's own cancel finds no
        entry for a run :meth:`cancel_for_turn_write` already cancelled, so
        for those rows it only re-admits. The wake targets
        :meth:`invalidate_for_turn_write` kept for this write are then woken,
        even when a re-admit raised; they sit below the stored turn.
        """
        with self._turn_write_wakes_lock:
            cascade_wake = self._turn_write_wakes.pop(write, ())
        try:
            for host_turn in self._persistence.host_turns_for_turn_write(write):
                reschedule_all_inference_rows(
                    self._scope(write.game_id, write.perspective, host_turn),
                    force_schedule=True,
                )
        finally:
            self.wake(cascade_wake)

    def on_inference_evidence_updated(
        self,
        game_id: int,
        perspective: int,
        host_turn: int,
        player_id: int,
        *,
        durable: bool = False,
        backfill_earlier_turns: bool | None = None,
    ) -> set[int]:
        """Bump the player's fleet evidence after scores evidence changes, then wake.

        Existing ledger files stay readable and are not ensure-final when the
        mark moves.

        A durable bump (``durable=True``: a persisted scores row or a changed
        hull mask) follows :class:`DurableRecompute`. It settles the player's
        fleet and scoreboard work, advances the mark and the epoch in the same
        orchestrator lock hold, then reschedules the player's live rows at
        ``host_turn`` and later and each live row whose own root it stopped.
        ``backfill_earlier_turns`` overrides the stored setting for what it
        watches.

        Held admission (``durable=False``) follows :class:`HeldRecompute`: it
        bumps only the in-memory epoch, settles nothing, and wakes every known
        fleet turn of the player.

        Returns the ledger bump's known turns.
        """
        fleet = self._fleet_persistence
        if fleet is None:
            return set()
        recompute: BumpRecompute
        if durable:
            recompute = DurableRecompute(
                host_turn=host_turn,
                backfill_enabled=(
                    backfill_earlier_turns
                    if backfill_earlier_turns is not None
                    else fleet.backfill_earlier_turns_enabled(game_id)
                ),
            )
        else:
            recompute = HeldRecompute(game_id=game_id, perspective=perspective, player_id=player_id)
        return self._settle_bump_and_wake(
            fleet,
            game_id,
            perspective,
            host_turn,
            player_id,
            durable=durable,
            recompute=recompute,
        )

    def _settle_bump_and_wake(
        self,
        fleet: FleetSnapshotPersistenceService,
        game_id: int,
        perspective: int,
        host_turn: int,
        player_id: int,
        *,
        durable: bool,
        recompute: BumpRecompute,
    ) -> set[int]:
        """Settle, then bump the mark and the epoch in the same lock hold, then post the wake.

        The live rows that choose the settle policy are scanned first, with no
        lock. The ledger bump runs as the settle's ``then``, so no plan can
        register between the settle and the new mark and epoch. The rows to
        wake come from a second scan after that publish: a row that opened
        during the bump either planned against the new mark or had its work
        stopped by the settle. The bump runs in the same hold even when
        ``recompute`` settles nothing.

        The wake (each row's cancel and re-admit, whose submit may fetch
        missing chain turns from Planets.nu) runs on the orchestrator's
        background lane, never on this thread: a scores persist drain, a
        hull-mask request thread or a held-admission callback. Its post is
        queued behind the settle's abort listeners, so the listeners run
        first and the wake after them: outside a drain, this bump's own drain
        runs both; inside a scores persist callback, the active drain runs
        them after the callback returns. Every re-admit plans after the
        publish, against the bumped mark and epoch or newer ones. A wake
        target found by the scan may be stale by the time the lane runs it;
        :meth:`wake` skips a live row whose stream has ended since.

        A mark write that raises an ``Exception`` is contained and logged; the
        wake of the stopped rows is still posted, then that error is raised as
        it was. An interrupt in the mark write propagates at once, without the
        wake.
        """
        orchestrator = self._current_orchestrator()
        known_turns: set[int] = set()
        bump_failures = FailureCollector()

        def bump_known_turns() -> None:
            known_turns.update(
                fleet.invalidate_player_ledgers_from_turn(
                    game_id,
                    perspective,
                    host_turn,
                    player_id,
                    durable=durable,
                )
            )

        bump_contained = partial(bump_failures.run, bump_known_turns, "Fleet ledger bump")
        policy = recompute.settle_policy(player_live_walk_rows(game_id, perspective, player_id))
        if policy is None:
            bump_contained()
            stopped: frozenset[ComputeScope] = frozenset()
        else:
            stopped = orchestrator.settle_in_flight_work(
                PlayerWork(
                    game_id=game_id,
                    perspective=perspective,
                    player_id=player_id,
                    analytic_ids=FLEET_WALK_ANALYTIC_IDS,
                ),
                policy,
                then=bump_contained,
            )
        orchestrator.drain_post_lock_callbacks()
        targets = recompute.wake_targets(
            known_turns=frozenset(known_turns),
            stopped=stopped,
            live_rows=player_live_walk_rows(game_id, perspective, player_id),
        )
        orchestrator.run_in_background_lane(partial(self.wake, targets))
        if bump_failures.first_error is not None:
            raise bump_failures.first_error
        return known_turns

    def wake(self, targets: tuple[WakeTarget, ...]) -> None:
        """Run each wake target, on the thread its dispatcher chose.

        A bump and the persist and mask cascades run it on the orchestrator's
        background lane; a stored turn and a recompute, after open root plans.

        A live row reschedules through its own stream while that stream is
        still live. A fleet scope reschedules its open stream's row, or else,
        with no stream open (including one that ended after the scan), is
        submitted ``force_fresh``.
        """
        reschedule_walk_rows(target.row for target in targets if isinstance(target, LiveRowWake))
        for target in targets:
            if not isinstance(target, FleetScopeWake):
                continue
            scope = target.scope
            stream_woke = reschedule_fleet_table_player(
                FleetTableStreamScope(
                    game_id=scope.game_id,
                    perspective=scope.perspective,
                    turn_number=scope.turn,
                ),
                scope.player_id,
            )
            if not stream_woke:
                wake_fleet_scope(scope)

    def wire_fleet_invalidation_to_persistence(self) -> None:
        """Register fleet snapshot invalidation on inference row persistence writes."""
        if self._fleet_persistence is None:
            self._persistence.on_row_persisted = None
            return
        self._persistence.on_row_persisted = self.on_scores_row_persisted

    def wire_scores_invalidation_to_fleet_persistence(self) -> None:
        """Register per-player scores row invalidation on fleet ledger persist callbacks."""
        if self._fleet_persistence is None:
            return
        self._fleet_persistence.on_snapshot_persisted = None
        self._fleet_persistence.on_ledger_persisted = self.on_fleet_ledger_persisted

    def on_scores_row_persisted(
        self,
        game_id: int,
        perspective: int,
        host_turn: int,
        player_id: int,
        *,
        on_walk: bool,
        superseded: RowsSuperseded,
    ) -> None:
        """Durable scores evidence: cascade what the write overwrote, then stamp or bump the mark.

        :meth:`cascade_superseded` runs first, on ``superseded`` (the stored row
        the persist overwrote), so the bump's wake plans against the cascade's
        bumped epoch and is not refused. Its failure is contained: the
        classification and any bump still run, the cascade's wake is posted to
        the background lane, and then the first cascade failure is raised.
        """
        failures = FailureCollector()
        cascade_wake = self.cascade_superseded(superseded, failures)
        try:
            self._stamp_or_bump(game_id, perspective, host_turn, player_id, on_walk=on_walk)
        finally:
            self._post_wake(cascade_wake)
        if failures.first_error is not None:
            raise failures.first_error

    def _stamp_or_bump(
        self,
        game_id: int,
        perspective: int,
        host_turn: int,
        player_id: int,
        *,
        on_walk: bool,
    ) -> None:
        """Stamp the mark for one durable scores persist, or bump it and wake.

        ``off_mode_mark_persist`` classifies. A stamp leaves the mark
        unchanged. First persist and bump both advance it: an absent mark
        becomes generation 1, and an existing mark increments. Ledger files
        stay in place.

        ``on_walk`` is the producing execution's walk membership, carried on
        its persist payload, so a persist whose node ended after the write was
        admitted still stamps for its walk. The live node is not read.

        The carried submission choice on an unconsumed root at this host turn
        classifies stamp versus bump, and that root is consumed under one
        orchestrator lock. A host turn with no unconsumed root does not
        consume. A bump then follows :class:`DurableRecompute` with the current
        backfill record (``on_inference_evidence_updated``).
        """
        orchestrator = self._current_orchestrator()
        fleet = self._fleet_persistence
        if fleet is None:
            # No fleet service: no mark to classify and no fleet to wake.
            # An unconsumed root is still consumed so the one-shot cannot apply again.
            claim_player_open_roots(
                orchestrator,
                game_id=game_id,
                perspective=perspective,
                player_id=player_id,
                open_turn=host_turn,
            )
            return

        mark = fleet.evidence_mark(game_id, perspective, player_id)
        roots = claim_player_open_roots(
            orchestrator,
            game_id=game_id,
            perspective=perspective,
            player_id=player_id,
            open_turn=host_turn,
        )
        evidence = resolve_durable_scores_evidence(
            roots,
            host_turn=host_turn,
            wake_backfill=fleet.backfill_earlier_turns_enabled(game_id),
        )
        # The carried choice classifies the mark. An absent carried choice
        # leaves the open turn unset, so the open-turn rule cannot stamp.
        # A persist produced on a walk stamps the generation it started with instead.
        carried = evidence.decision_backfill
        mark_persist = off_mode_mark_persist(
            on_walk=on_walk,
            mark=mark,
            backfill_enabled=False if carried is None else carried,
            open_turn=evidence.open_turn,
            host_turn=host_turn,
        )
        if mark_persist is MarkPersist.STAMP:
            return
        self.on_inference_evidence_updated(
            game_id,
            perspective,
            host_turn,
            player_id,
            durable=True,
            backfill_earlier_turns=evidence.wake_backfill,
        )

    def on_fleet_ledger_persisted(self, event: FleetLedgerPersistedEvent) -> None:
        """Drop one player's scores@N inference row when fleet@(N-1) is persisted.

        Only a fleet turn that is scores@N's prior chain turn
        (``prior_chain_turn``) reaches it: at the first reliable scoreboard turn
        of an accelerated game scores@N reads no fleet ledger, so the persist
        leaves its row alone. The fleet turn's settings decide; a turn that is
        not stored raises ``NotFoundError``.

        The row is always deleted. Own-DAG elision (``is_fleet_persist_elided``)
        skips only the reschedule, for a scores dependent of that fleet scope on
        the same orchestrator DAG that has not dispatched, and only for that
        fleet node's own write.

        The row delete and the elision check run on the persisting thread. The
        delete's report is cascaded (:meth:`cascade_superseded`) before the
        elision check; the deleted row is never row N here, since row N has no
        prior chain turn, so that cascade deletes nothing. Its failure is
        contained and raised after the reschedule is posted. The row's
        re-admit, whose submit may fetch missing chain turns, is posted to the
        orchestrator's background lane, so it runs after the delete.
        """
        host_turn = event.fleet_turn + 1
        settings = self._turn_settings(event.game_id, event.perspective, event.fleet_turn)
        if prior_chain_turn(settings, host_turn) != event.fleet_turn:
            return
        failures = FailureCollector()
        superseded = self._persistence.delete_row(
            event.game_id, event.perspective, host_turn, event.player_id
        )
        self._post_wake(self.cascade_superseded(superseded, failures))
        scope = self._scope(event.game_id, event.perspective, host_turn)
        if self._scheduler_instance().should_reschedule_scores_row_after_fleet_persist(
            scope, event
        ):
            self._current_orchestrator().run_in_background_lane(
                partial(reschedule_inference_row, scope, event.player_id)
            )
        if failures.first_error is not None:
            raise failures.first_error

    def on_fleet_snapshot_persisted(
        self,
        game_id: int,
        perspective: int,
        fleet_turn: int,
    ) -> None:
        """Legacy roster-level invalidation after explicit ``put_snapshot`` only.

        Production scores coupling uses ``on_fleet_ledger_persisted`` per player.
        """
        host_turn = fleet_turn + 1
        self._persistence.delete_host_turn_document(game_id, perspective, host_turn)
        reschedule_all_inference_rows(
            self._scope(game_id, perspective, host_turn),
            force_schedule=True,
        )

    def bind_scheduler(self, scheduler: InferenceRowScheduler) -> None:
        self._scheduler = scheduler

    def on_hull_mask_changed(
        self,
        game_id: int,
        perspective: int,
        host_turn: int,
        player_id: int,
        *,
        deleted: RowsSuperseded,
    ) -> None:
        """Cascade the change's swept rows, then bump the player's fleet evidence where it matters.

        The change's sweep already deleted the player's stored scores rows;
        ``deleted`` names them. :meth:`cascade_superseded` runs on them first,
        and its wake is posted to the background lane after the bumps. One
        lock-free scan of the player's live rows in this game
        (:func:`player_game_live_walk_rows`) and
        :func:`mask_change_bumps` choose the perspectives and their turns: those
        with swept rows or live scoreboard rows of the player, and the request
        perspective at ``host_turn``. Each gets one durable bump
        (:meth:`on_inference_evidence_updated`), in turn, from its earliest
        affected turn. The bump invalidates the fleet ledgers built from that
        turn on, and its wake reschedules the player's live rows there from
        that turn on, on the orchestrator's background lane.

        The cascade and every bump run even when an earlier step fails; the
        first failure is raised after the last bump.
        """
        failures = FailureCollector()
        cascade_wake = self.cascade_superseded(deleted, failures)
        bumps = mask_change_bumps(
            deleted,
            player_game_live_walk_rows(game_id, player_id),
            player_id=player_id,
            request_perspective=perspective,
            request_turn=host_turn,
        )
        for bump_perspective, bump_turn in bumps.items():
            failures.run(
                partial(
                    self.on_inference_evidence_updated,
                    game_id,
                    bump_perspective,
                    bump_turn,
                    player_id,
                    durable=True,
                ),
                "Hull mask bump",
            )
        self._post_wake(cascade_wake)
        if failures.first_error is not None:
            raise failures.first_error

    def recompute_host_turn(
        self,
        game_id: int,
        perspective: int,
        host_turn: int,
    ) -> None:
        """Delete the host turn's scores rows and cascade them, then invalidate and re-admit.

        :meth:`cascade_superseded` runs on every row the delete removed, the
        rows of a delete that failed partway included, before the fleet
        invalidation and the re-admit. Its wake goes through
        ``run_after_root_plans`` after the re-admit, even when that raised. A
        failed delete or cascade is contained, and raised once the rest has run.
        """
        failures = FailureCollector()
        superseded = _superseded_by(
            game_id,
            partial(self._persistence.delete_host_turn_document, game_id, perspective, host_turn),
            failures,
        )
        cascade_wake = self.cascade_superseded(superseded, failures)
        try:
            if self._fleet_persistence is not None:
                self._fleet_persistence.invalidate_for_turn_write(
                    game_id,
                    perspective,
                    host_turn,
                )
            scope = self._scope(game_id, perspective, host_turn)
            scheduler = self._scheduler_instance()
            # Reschedule while still paused, so no cancelled row's tier_solve is
            # dispatched; then release pause, even when the reschedule raises.
            try:
                reschedule_all_inference_rows(scope, force_schedule=True)
            finally:
                scheduler.clear_global_pause_for_replaced_rows(scope)
        finally:
            if cascade_wake:
                self._current_orchestrator().run_after_root_plans(partial(self.wake, cascade_wake))
        if failures.first_error is not None:
            raise failures.first_error


def _superseded_by(
    game_id: int,
    mutate: Callable[[], RowsSuperseded],
    failures: FailureCollector,
) -> RowsSuperseded:
    """Run one row mutation contained in ``failures``; what it superseded, even partway."""
    superseded = RowsSuperseded.empty(game_id)

    def mutate_and_keep_report() -> None:
        nonlocal superseded
        try:
            superseded = mutate()
        except RowsSupersededPartially as partial_failure:
            superseded = partial_failure.report
            raise

    failures.run(mutate_and_keep_report, "Superseded rows delete")
    return superseded


def _delete_stale_ledgers(
    fleet: FleetSnapshotPersistenceService,
    game_id: int,
    ledgers: StaleLedgers,
    targets: list[WakeTarget],
) -> None:
    """Delete one player's stale ledgers; add its live rows there to ``targets``, then notify."""
    deleted = fleet.delete_player_ledgers(
        game_id, ledgers.perspective, ledgers.player_id, ledgers.turns
    )
    targets.extend(
        LiveRowWake(row=row)
        for row in player_live_walk_rows(game_id, ledgers.perspective, ledgers.player_id)
        if row.key.turn in ledgers.turns
    )
    if deleted.deferred_notification is not None:
        deleted.deferred_notification()
