"""Coordinate scores inference persistence invalidation and in-place stream reschedule."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import partial

from api.analytics.fleet.compute_orchestration import wake_fleet_scope
from api.analytics.fleet.fleet_table_stream_registry import reschedule_fleet_table_player
from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope
from api.analytics.fleet.ledger_persisted_event import (
    DependentRowDrop,
    FleetLedgerPersistedEvent,
)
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
from api.callback_containment import ContainmentLabel, FailureCollector, run_contained
from api.compute.in_flight_settle import PlayerWork
from api.compute.orchestrator import ComputeOrchestrator
from api.compute.scope import ComputeScope
from api.concepts.accelerated_scoreboard import (
    first_reliable_accelerated_scoreboard_turn,
    prior_chain_turn,
)
from api.concepts.ship_id_holds import OPENING_TURN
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
    failed_fleet_rows,
    is_fleet_row,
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
from api.services.inference_row_persistence_service import (
    InferenceRowPersistenceService,
    RerunPersist,
)
from api.services.player_scores_row_sweep import RowsSuperseded, RowsSupersededTally
from api.services.scores_rerun import SavedRerun
from api.services.stored_turn_info_reader import StoredTurnFacts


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


@dataclass(frozen=True)
class SettledBump:
    """One settled fleet evidence bump: the ledger bump's known turns and what to wake."""

    known_turns: frozenset[int]
    wake: tuple[WakeTarget, ...]


@dataclass(frozen=True)
class ScoresTurnWritePlan:
    """The scores host turns one stored turn invalidates, computed once for the whole fan-out.

    ``host_turns`` are always W and W-1 (from 1); W+1 joins them when board
    W+1 depends on W, or as the fail-safe when that lookup failed.
    ``bumps_roster_for_opening_turn`` marks a write of turn 1 in an accelerated
    game, or of turn 1 whose settings lookup failed (the fail-safe): fleet reads
    turn 1 there without requiring it, so every roster player's in-flight fleet
    work is stale. ``lookup_failures`` holds the failed lookups, raised by the
    fan-out once it has run.
    """

    write: TurnWrite
    host_turns: tuple[int, ...]
    lookup_failures: tuple[Exception, ...] = ()
    bumps_roster_for_opening_turn: bool = False

    @property
    def widens_to_next_turn(self) -> bool:
        """True when the plan includes host turn W+1."""
        return self.write.turn_number + 1 in self.host_turns


def _contained_lookup[T](
    lookup: Callable[[], T], label: ContainmentLabel, failures: list[Exception]
) -> T | None:
    """Run ``lookup`` contained; its value, or None with its failure added to ``failures``."""
    found: list[T] = []
    failure = run_contained(lambda: found.append(lookup()), label)
    if failure is not None:
        failures.append(failure)
        return None
    return found[0]


def _no_process_orchestrator() -> ComputeOrchestrator | None:
    """No orchestrator is wired, so none can be in flight."""
    return None


class InferenceInvalidationService:
    def __init__(
        self,
        persistence: InferenceRowPersistenceService,
        scheduler: InferenceRowScheduler | None = None,
        *,
        stored_turn_facts: StoredTurnFacts,
        fleet_persistence: FleetSnapshotPersistenceService | None = None,
        orchestrator: OrchestratorResolver = _no_process_orchestrator,
    ) -> None:
        self._persistence = persistence
        self._scheduler = scheduler
        self._stored_turn_facts = stored_turn_facts
        self._fleet_persistence = fleet_persistence
        self._resolve_orchestrator = orchestrator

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
        return _delete_listed_ledgers(
            fleet,
            report.game_id,
            partial(ledger_deletes_for, report, self._stored_turn_facts.settings),
            failures,
            "Superseded rows cascade",
        )

    def _delete_fleet_ledgers_from(
        self, game_id: int, perspective: int, turn: int, failures: FailureCollector
    ) -> tuple[LiveRowWake, ...]:
        """Delete every stored fleet ledger at ``turn`` and later; say which fleet rows lost one.

        Each player's ledgers go in one hold with the bumps of its player epoch
        and of the generations at its own stored turns
        (``delete_player_ledgers``), so a fleet write built before the delete
        is refused. A player with no stored ledger there gets no bump.

        Returns the live fleet rows whose own ledger was listed, a row whose
        node is still live included: its re-admit joins that node. The caller
        re-admits the scoreboard rows itself and wakes these after them. The
        listing and each player's delete are contained in ``failures``. Call it
        with no lock held.
        """
        fleet = self._fleet_persistence
        if fleet is None:
            return ()

        def stored_ledgers() -> tuple[StaleLedgers, ...]:
            by_player = fleet.stored_ledger_turns_from(game_id, perspective, turn)
            return tuple(
                StaleLedgers(perspective=perspective, player_id=player_id, turns=turns)
                for player_id, turns in sorted(by_player.items())
            )

        targets = _delete_listed_ledgers(
            fleet, game_id, stored_ledgers, failures, "Fleet ledgers delete"
        )
        return tuple(target for target in targets if is_fleet_row(target.row))

    def _post_wake(self, targets: tuple[WakeTarget, ...]) -> None:
        """Run :meth:`wake` on the orchestrator's background lane when there is a target."""
        if targets:
            self._current_orchestrator().run_in_background_lane(partial(self.wake, targets))

    def plan_turn_write(self, write: TurnWrite) -> ScoresTurnWritePlan:
        """The scores host turns stored turn W invalidates; never raises.

        Always W and W-1 (from 1). W+1 joins them when its stored board depends
        on W (``StoredTurnFacts.board_depends_on_prior``, a raw decode of W+1):
        that board's change columns are derived from W, so a row admitted on it
        before W was stored is stale. A failed lookup is logged and kept on the
        plan, and widens the plan to W+1 as a fail-safe.

        A write of turn 1 also reads its stored settings: in an accelerated game,
        or when that lookup failed, the plan bumps the roster
        (``bumps_roster_for_opening_turn``).
        """
        turn_number = write.turn_number
        host_turns = [host_turn for host_turn in (turn_number, turn_number - 1) if host_turn >= 1]
        failures: list[Exception] = []
        depends = _contained_lookup(
            partial(
                self._stored_turn_facts.board_depends_on_prior,
                write.game_id,
                write.perspective,
                turn_number + 1,
            ),
            "Turn-stored prior-dependence lookup",
            failures,
        )
        if depends is None or depends:
            host_turns.append(turn_number + 1)
        bumps_roster = False
        if turn_number == OPENING_TURN:
            accelerated = _contained_lookup(
                partial(self._is_accelerated, write),
                "Turn-stored opening-turn settings lookup",
                failures,
            )
            bumps_roster = accelerated is None or accelerated
        return ScoresTurnWritePlan(
            write=write,
            host_turns=tuple(host_turns),
            lookup_failures=tuple(failures),
            bumps_roster_for_opening_turn=bumps_roster,
        )

    def _is_accelerated(self, write: TurnWrite) -> bool:
        """Whether the written turn's stored settings start the game accelerated."""
        settings = self._stored_turn_facts.settings(
            write.game_id, write.perspective, write.turn_number
        )
        return first_reliable_accelerated_scoreboard_turn(settings) is not None

    def invalidate_for_turn_write(
        self, plan: ScoresTurnWritePlan, failures: FailureCollector
    ) -> tuple[WakeTarget, ...]:
        """Make everything stored turn W invalidates stale, and say which live rows to wake.

        In order: the opening-turn roster bump, the widened plan's epoch bump,
        the scores rows and their cascade, the scores cancel, then the fleet
        ledgers at W and later. The cancel comes before the ledger delete, so
        no fleet work planned after the delete can close from a stale scores
        write of a cancelled run.

        Only a widened plan bumps: for every owner on boards W and W+1
        (``StoredTurnFacts.board_owner_ids``), the player epoch (which
        ``put_ledger`` checks) and the turn generation at W (the scores epoch's
        fleet term for row W+1, since W is its prior chain turn). The bump runs
        before any row is deleted, so a scores write in flight on the stale
        board W+1 either lands before the bump and is deleted, or is refused by
        its epoch guard. A plan that did not widen bumps nothing, so ordinary
        writes do not abort in-flight fleet work.

        A plan that ``bumps_roster_for_opening_turn`` first bumps the player
        epoch alone (no turn generation) of every roster player: the players of
        stored turn 1 (``StoredTurnFacts.roster_player_ids``) and the owners on
        boards 1 and 2. That covers a player with no stored ledger, whom the
        ledger delete does not bump: its in-flight fleet put, built without
        turn 1, is refused by its stale epoch and re-run by the wake and the
        stale-epoch requeue. A failed roster lookup goes to ``failures``, and the
        bump still runs over the players the other lookups read.

        The rows at the plan's host turns are then deleted, and
        :meth:`cascade_superseded` runs on every row that went, the rows of a
        delete that failed partway included. :meth:`cancel_for_turn_write` and
        :meth:`_delete_fleet_ledgers_from` follow. Returns the live rows whose
        ledgers the cascade or that delete removed, for
        :meth:`wake_for_turn_write`. Never raises: the plan's lookup failure
        and each step's failure go to ``failures``, and every step runs when
        another failed.
        """
        write = plan.write
        for lookup_failure in plan.lookup_failures:
            failures.record(lookup_failure)
        if plan.bumps_roster_for_opening_turn:
            self._bump_roster_for_opening_turn(write, failures)
        if plan.widens_to_next_turn:
            failures.run(
                partial(self._bump_for_widened_turn_write, write), "Turn-stored fleet epoch bump"
            )
        superseded = _superseded_by(
            write.game_id,
            partial(
                self._persistence.delete_host_turn_documents,
                write.game_id,
                write.perspective,
                plan.host_turns,
            ),
            failures,
        )
        cascade_wake = self.cascade_superseded(superseded, failures)
        failures.run(partial(self.cancel_for_turn_write, plan), "Turn-stored scores cancel")
        return cascade_wake + self._delete_fleet_ledgers_from(
            write.game_id, write.perspective, write.turn_number, failures
        )

    def _bump_roster_for_opening_turn(self, write: TurnWrite, failures: FailureCollector) -> None:
        """Bump the player epoch of every roster player of turns 1 and 2, each lookup contained."""
        fleet = self._fleet_persistence
        if fleet is None:
            return
        facts = self._stored_turn_facts
        game_id, perspective = write.game_id, write.perspective
        roster: set[int] = set()
        lookups = (
            partial(facts.roster_player_ids, game_id, perspective, OPENING_TURN),
            partial(facts.board_owner_ids, game_id, perspective, OPENING_TURN),
            partial(facts.board_owner_ids, game_id, perspective, OPENING_TURN + 1),
        )
        for lookup in lookups:
            failures.run(lambda lookup=lookup: roster.update(lookup()), "Turn-stored roster lookup")

        def bump_roster() -> None:
            for player_id in sorted(roster):
                fleet.bump_player_and_turn_invalidations(game_id, perspective, player_id, ())

        failures.run(bump_roster, "Turn-stored roster epoch bump")

    def _bump_for_widened_turn_write(self, write: TurnWrite) -> None:
        """Bump the player epoch and the turn generation at W of each owner on boards W and W+1."""
        fleet = self._fleet_persistence
        if fleet is None:
            return
        facts = self._stored_turn_facts
        owner_ids = facts.board_owner_ids(
            write.game_id, write.perspective, write.turn_number
        ) | facts.board_owner_ids(write.game_id, write.perspective, write.turn_number + 1)
        for owner_id in sorted(owner_ids):
            fleet.bump_player_and_turn_invalidations(
                write.game_id, write.perspective, owner_id, (write.turn_number,)
            )

    def cancel_for_turn_write(self, plan: ScoresTurnWritePlan) -> None:
        """Cancel the open streams' row runs at the plan's host turns.

        Each run gets lifecycle CANCEL and a queued abort of its node
        (:meth:`~InferenceRowScheduler.cancel_run_queued`) through its
        stream's scheduler, the one :meth:`wake_for_turn_write` re-admits
        through: nothing plans, submits or drains, so this is safe inside an
        open root plan. The streams keep their scheduled rows for the wake.
        A widened plan cancels row W+1 too, including a row whose own ensure
        stored W; the wake restarts it once.
        """
        write = plan.write
        for host_turn in plan.host_turns:
            cancel_inference_rows_queued(self._scope(write.game_id, write.perspective, host_turn))

    def wake_for_turn_write(
        self, plan: ScoresTurnWritePlan, ledger_wake: tuple[WakeTarget, ...]
    ) -> None:
        """Re-admit the scoreboard rows at the plan's host turns, then the rows that lost a ledger.

        ``force_schedule`` keeps a re-admitted row from painting a cached
        complete over its replaced node. The reschedule's own cancel finds no
        entry for a run :meth:`cancel_for_turn_write` already cancelled, so
        for those rows it only re-admits. ``ledger_wake``, the targets
        :meth:`invalidate_for_turn_write` returned, are then woken, even when a
        re-admit raised. Scoreboard rows go first, so a fleet row's graft of
        its scoreboard joins that run.
        """
        write = plan.write
        try:
            for host_turn in plan.host_turns:
                reschedule_all_inference_rows(
                    self._scope(write.game_id, write.perspective, host_turn),
                    force_schedule=True,
                )
        finally:
            self.wake(ledger_wake)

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

        A durable bump (``durable=True``: a changed hull mask) follows
        :class:`DurableRecompute`. It settles the player's fleet and scoreboard
        work, advances the mark and the epoch in the same orchestrator lock
        hold, then reschedules the player's live rows at ``host_turn`` and
        later and each live row whose own root it stopped.
        ``backfill_earlier_turns`` overrides the stored setting for what it
        watches.

        Held admission (``durable=False``) follows :class:`HeldRecompute`: it
        bumps only the in-memory epoch, settles nothing, and wakes every known
        fleet turn of the player.

        The wake (each row's cancel and re-admit, whose submit may fetch
        missing chain turns from Planets.nu) runs on the orchestrator's
        background lane, never on this thread: a hull-mask request thread or a
        held-admission callback. Its post is queued behind the settle's abort
        listeners, so the listeners run first and the wake after them. A mark
        write that raises an ``Exception`` is contained and logged; the wake
        is still posted, then that error is raised as it was. An interrupt in
        the mark write propagates at once, without the wake.

        Returns the ledger bump's known turns.
        """
        fleet = self._fleet_persistence
        if fleet is None:
            return set()
        failures = FailureCollector()
        bump = self._settle_and_bump(
            fleet,
            game_id,
            perspective,
            host_turn,
            player_id,
            durable=durable,
            backfill_earlier_turns=backfill_earlier_turns,
            failures=failures,
        )
        self._post_wake(bump.wake)
        if failures.first_error is not None:
            raise failures.first_error
        return set(bump.known_turns)

    def _settle_and_bump(
        self,
        fleet: FleetSnapshotPersistenceService,
        game_id: int,
        perspective: int,
        host_turn: int,
        player_id: int,
        *,
        durable: bool,
        backfill_earlier_turns: bool | None,
        failures: FailureCollector,
    ) -> SettledBump:
        """Settle, then bump the mark and the epoch in the same lock hold; what to wake.

        ``durable`` and ``backfill_earlier_turns`` choose the
        :class:`BumpRecompute` (see :meth:`on_inference_evidence_updated`).
        The live rows that choose the settle policy are scanned first, with no
        lock. The ledger bump runs as the settle's ``then``, so no plan can
        register between the settle and the new mark and epoch. The rows to
        wake come from a second scan after that publish: a row that opened
        during the bump either planned against the new mark or had its work
        stopped by the settle. The bump runs in the same hold even when the
        recompute settles nothing.

        Nothing is woken here. The caller posts the wake to the orchestrator's
        background lane after this returns, so it queues behind the settle's
        abort listeners: outside a drain, this bump's own drain runs both;
        inside a scores persist callback, the active drain runs them after the
        callback returns. Every re-admit plans after the publish, against the
        bumped mark and epoch or newer ones. A wake target found by the scan
        may be stale by the time the lane runs it; :meth:`wake` skips a live
        row whose stream has ended since.

        A mark write that raises an ``Exception`` is contained in
        ``failures``, and the wake targets are still returned. An interrupt
        in the mark write propagates at once.
        """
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
        orchestrator = self._current_orchestrator()
        known_turns: set[int] = set()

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

        bump_contained = partial(failures.run, bump_known_turns, "Fleet ledger bump")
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
        frozen_known_turns = frozenset(known_turns)
        return SettledBump(
            known_turns=frozen_known_turns,
            wake=recompute.wake_targets(
                known_turns=frozen_known_turns,
                stopped=stopped,
                live_rows=player_live_walk_rows(game_id, perspective, player_id),
            ),
        )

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
        """Have a final fleet save drop the scores row that read it, then reschedule that row."""
        if self._fleet_persistence is None:
            return
        self._fleet_persistence.plan_dependent_row_drop = self.plan_scores_row_drop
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
        rerun: RerunPersist | None,
    ) -> None:
        """Durable scores evidence: cascade what the write overwrote, then stamp or bump the mark.

        A re-run (``rerun``) does neither: it consumes the open root at its turn, and
        :class:`SavedRerun` does the rest.

        :meth:`cascade_superseded` runs first, on ``superseded`` (the stored row
        the persist overwrote), so the bump's wake plans against the cascade's
        bumped epoch and is not refused. Its failure is contained: the
        classification and any bump still run.

        :meth:`_stamp_or_bump` returns what the stamp or the bump wakes, and
        this posts one wake to the background lane: the cascade's rows, then
        those rows that the cascade did not name. The cascade's rows are posted
        even when the classification raises. The first contained failure, the
        cascade's or the bump's mark write, is raised after the post.
        """
        if rerun is not None:
            self._follow_up_rerun(game_id, perspective, host_turn, player_id, rerun)
            return
        failures = FailureCollector()
        cascade_wake = self.cascade_superseded(superseded, failures)
        evidence_wake: tuple[WakeTarget, ...] = ()
        try:
            evidence_wake = self._stamp_or_bump(
                game_id, perspective, host_turn, player_id, on_walk=on_walk, failures=failures
            )
        finally:
            self._post_wake(
                cascade_wake
                + tuple(target for target in evidence_wake if target not in cascade_wake)
            )
        if failures.first_error is not None:
            raise failures.first_error

    def _follow_up_rerun(
        self, game_id: int, perspective: int, host_turn: int, player_id: int, rerun: RerunPersist
    ) -> None:
        orchestrator = self._current_orchestrator()
        claim_player_open_roots(
            orchestrator,
            game_id=game_id,
            perspective=perspective,
            player_id=player_id,
            open_turn=host_turn,
        )
        if self._fleet_persistence is None:
            return
        SavedRerun(
            game_id=game_id,
            perspective=perspective,
            host_turn=host_turn,
            player_id=player_id,
            persist=rerun,
            fleet=self._fleet_persistence,
            orchestrator=orchestrator,
            settings_for=self._stored_turn_facts.settings,
        ).follow_up()

    def _stamp_or_bump(
        self,
        game_id: int,
        perspective: int,
        host_turn: int,
        player_id: int,
        *,
        on_walk: bool,
        failures: FailureCollector,
    ) -> tuple[WakeTarget, ...]:
        """Stamp or bump the mark; the live rows to wake, which the caller posts.

        ``off_mode_mark_persist`` classifies. A stamp leaves the mark
        unchanged and wakes the player's live fleet rows at ``host_turn``
        and later whose own node is ``failed`` (:func:`failed_fleet_rows`),
        their node state read here, on the persisting thread. First persist
        and bump both advance the mark: an absent mark becomes generation 1,
        and an existing mark increments. Ledger files stay in place. A bump
        settles and bumps (:meth:`_settle_and_bump`) and wakes what
        :class:`DurableRecompute` names; its mark write's failure goes to
        ``failures``.

        ``on_walk`` is the producing execution's walk membership, carried on
        its persist payload, so a persist whose node ended after the write was
        admitted still stamps for its walk. The live node is not read.

        The carried submission choice on an unconsumed root at this host turn
        classifies stamp versus bump, and that root is consumed under one
        orchestrator lock. A host turn with no unconsumed root does not
        consume. A bump then uses the current backfill record.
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
            return ()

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
            failed_rows = failed_fleet_rows(
                player_live_walk_rows(game_id, perspective, player_id),
                orchestrator,
                host_turn=host_turn,
            )
            return tuple(LiveRowWake(row=row) for row in failed_rows)
        return self._settle_and_bump(
            fleet,
            game_id,
            perspective,
            host_turn,
            player_id,
            durable=True,
            backfill_earlier_turns=evidence.wake_backfill,
            failures=failures,
        ).wake

    def _scores_turn_reading(self, game_id: int, perspective: int, fleet_turn: int) -> int | None:
        """The turn whose scores rows read the ledgers of ``fleet_turn``, or None.

        That is the turn whose ``prior_chain_turn`` is ``fleet_turn``. The first
        reliable scoreboard turn of an accelerated game reads no fleet ledger.
        The fleet turn's settings decide; a turn that is not stored raises
        ``NotFoundError``.
        """
        host_turn = fleet_turn + 1
        settings = self._stored_turn_facts.settings(game_id, perspective, fleet_turn)
        return host_turn if prior_chain_turn(settings, host_turn) == fleet_turn else None

    def plan_scores_row_drop(
        self, game_id: int, perspective: int, fleet_turn: int, player_id: int, /
    ) -> DependentRowDrop | None:
        """The delete of the player's scores row that read the ``fleet_turn`` ledger, or None.

        The fleet save runs it in its generation-lock hold
        (:meth:`FleetSnapshotPersistenceService.put_ledger`); a failed delete fails
        that save.

        The delete's report is not cascaded (:meth:`cascade_superseded`). Only the
        first reliable turn's row makes fleet ledgers stale, and that row reads no
        fleet ledger (:meth:`_scores_turn_reading`), so it is never the row dropped.
        """
        host_turn = self._scores_turn_reading(game_id, perspective, fleet_turn)
        if host_turn is None:
            return None

        def drop_scores_row() -> None:
            self._persistence.delete_row(game_id, perspective, host_turn, player_id)

        return drop_scores_row

    def on_fleet_ledger_persisted(self, event: FleetLedgerPersistedEvent) -> None:
        """Reschedule one player's scores@N row after the fleet@(N-1) save that dropped it.

        A ledger that no scores row reads (:meth:`_scores_turn_reading`) reschedules
        nothing. Own-DAG elision (``is_fleet_persist_elided``) skips a scores
        dependent of that fleet scope on the same orchestrator DAG that has not
        dispatched, and only for that fleet node's own write.

        The elision check runs on the persisting thread, after the fleet node
        completes: it reads the node's state and published ledger. The re-admit,
        whose submit may fetch missing chain turns, is posted to the
        orchestrator's background lane.
        """
        host_turn = self._scores_turn_reading(event.game_id, event.perspective, event.fleet_turn)
        if host_turn is None:
            return
        scope = self._scope(event.game_id, event.perspective, host_turn)
        if self._scheduler_instance().should_reschedule_scores_row_after_fleet_persist(
            scope, event
        ):
            self._current_orchestrator().run_in_background_lane(
                partial(reschedule_inference_row, scope, event.player_id)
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
        and its wake is posted to the background lane after the bumps, even
        when the live-row scan or the bump selection raises. One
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
        try:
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
        finally:
            self._post_wake(cascade_wake)
        if failures.first_error is not None:
            raise failures.first_error

    def recompute_host_turn(
        self,
        game_id: int,
        perspective: int,
        host_turn: int,
    ) -> None:
        """Delete the host turn's scores rows and the fleet ledgers from it on, then re-admit.

        :meth:`cascade_superseded` runs on every row the delete removed, the
        rows of a delete that failed partway included, then
        :meth:`_delete_fleet_ledgers_from`, then the scoreboard re-admit. The
        live rows that lost a ledger are woken through ``run_after_root_plans``
        after the re-admit, even when that raised. A failed delete or cascade
        is contained, and raised once the rest has run.
        """
        failures = FailureCollector()
        superseded = _superseded_by(
            game_id,
            partial(self._persistence.delete_host_turn_document, game_id, perspective, host_turn),
            failures,
        )
        ledger_wake = self.cascade_superseded(
            superseded, failures
        ) + self._delete_fleet_ledgers_from(game_id, perspective, host_turn, failures)
        try:
            scope = self._scope(game_id, perspective, host_turn)
            scheduler = self._scheduler_instance()
            # Reschedule while still paused, so no cancelled row's tier_solve is
            # dispatched; then release pause, even when the reschedule raises.
            try:
                reschedule_all_inference_rows(scope, force_schedule=True)
            finally:
                scheduler.clear_global_pause_for_replaced_rows(scope)
        finally:
            if ledger_wake:
                self._current_orchestrator().run_after_root_plans(partial(self.wake, ledger_wake))
        if failures.first_error is not None:
            raise failures.first_error


def _superseded_by(
    game_id: int,
    mutate: Callable[[], RowsSuperseded],
    failures: FailureCollector,
) -> RowsSuperseded:
    """Run one row mutation contained in ``failures``; what it superseded, even partway."""
    tally = RowsSupersededTally(RowsSuperseded.empty(game_id))
    failures.run(partial(tally.record, mutate), "Superseded rows delete")
    return tally.report


def _delete_listed_ledgers(
    fleet: FleetSnapshotPersistenceService,
    game_id: int,
    list_ledgers: Callable[[], tuple[StaleLedgers, ...]],
    failures: FailureCollector,
    label: ContainmentLabel,
) -> tuple[LiveRowWake, ...]:
    """Delete the ledgers ``list_ledgers`` names, player by player; the live rows there.

    The listing and each player's delete are contained in ``failures``.
    """
    stale: list[StaleLedgers] = []
    failures.run(lambda: stale.extend(list_ledgers()), label)
    targets: list[LiveRowWake] = []
    for ledgers in stale:
        failures.run(partial(_delete_stale_ledgers, fleet, game_id, ledgers, targets), label)
    return tuple(targets)


def _delete_stale_ledgers(
    fleet: FleetSnapshotPersistenceService,
    game_id: int,
    ledgers: StaleLedgers,
    targets: list[LiveRowWake],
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
