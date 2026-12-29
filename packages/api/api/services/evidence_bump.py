"""What a change in one player's evidence settles, wakes and makes stale.

A durable bump (a persisted scores row, or a changed hull mask) moves one
player's evidence mark, so that player's in-flight fleet and scoreboard work
must not stamp the old one. :class:`DurableRecompute` watches and wakes only
the player's live fleet and scoreboard rows, under either **Backfill earlier
turns** setting:

- :class:`BumpSettlePolicy` keeps only a running off-walk node on a watched
  turn and aborts everything else. Watched turns are the live-row turns with
  the setting off, and none with it on (:func:`bump_watched_turns`).
- The settle publishes the new mark and epoch in its own lock hold.
- The wake reschedules live rows at the evidence host turn and later, plus each
  live row whose own root the settle stopped. A rescheduled row re-admits with
  its stream's query context, which submits the replacement walk.

Held admission (:class:`HeldRecompute`) settles nothing and wakes every known
fleet turn. A stamped scores persist settles nothing and wakes only the
player's failed live fleet rows from its host turn on (:func:`failed_fleet_rows`).

The carried submission choice on an unconsumed root still classifies stamp
versus bump (:func:`resolve_durable_scores_evidence`); it no longer chooses
what wakes.

The pre-N cascade is the other way scores evidence reaches fleet ledgers: in
an accelerated game a fleet ledger at a backfill turn closes from the stored
first reliable row N, so superseding row N makes it stale without moving the
mark. :func:`ledger_deletes_for` names those ledgers.

A player's fleet ledger at turn T refines from that player's own scores row at T
and, through its prior chain, builds on earlier ones, so removing a player's rows
from host turn H makes that player's stored ledgers at H and later stale
(:func:`ledger_deletes_from_earliest_row`).
:func:`ledger_deletes_for_cleared_rows` names both kinds for a process that
removes rows outside the services.

A re-run solves a stored scores row again at a higher search effort level. It
never bumps. When its answer changes, :func:`rerun_affected_turns` names the turns
whose fleet is stale, and :class:`RerunSettlePolicy` stops the player's work there.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Protocol, TypeAlias

from api.analytics.fleet.compute_scope import fleet_compute_scope
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.fleet.types import RerunAffectedTurns
from api.analytics.fleet_walk_analytics import FLEET_WALK_ANALYTIC_IDS
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.analytics.walk_row_reschedule import has_stopped_scope
from api.analytics.walk_shell_watch import LiveWalkShell, live_walk_shells
from api.compute.in_flight_settle import (
    InFlightCandidate,
    InFlightSettlePolicy,
    RunningDisposition,
    UnstartedDisposition,
)
from api.compute.orchestrator import OpenTurnRoot
from api.compute.scope import ComputeScope
from api.compute.scope_node_view import ScopeNodeViews
from api.concepts.accelerated_scoreboard import (
    accelerated_backfill_scoreboard_turns,
    first_reliable_accelerated_scoreboard_turn,
)
from api.models.game import GameSettings
from api.services.in_flight_orchestrator import InFlightOrchestrator
from api.services.player_scores_row_sweep import RowsSuperseded
from api.services.stored_turn_info_reader import TurnSettingsReader


def preferred_unconsumed_root_backfill(
    roots: tuple[OpenTurnRoot, ...],
    *,
    host_turn: int,
    preferred_analytic_id: str,
) -> bool | None:
    """Backfill choice of the unconsumed root at ``host_turn``.

    None when no such root exists. ``preferred_analytic_id`` wins when more
    than one analytic has an unconsumed root at that turn. When it does not,
    the last other root in scan order supplies the choice.
    """
    found: bool | None = None
    for root in roots:
        if root.consumed or root.open_turn != host_turn:
            continue
        if root.analytic_id == preferred_analytic_id:
            return root.backfill_earlier_turns
        found = root.backfill_earlier_turns
    return found


def claim_player_open_roots(
    orchestrator: InFlightOrchestrator,
    *,
    game_id: int,
    perspective: int,
    player_id: int,
    open_turn: int,
) -> tuple[OpenTurnRoot, ...]:
    """In-flight roots, consuming ``open_turn`` when an unconsumed root is there.

    The snapshot is the state from before that consume.
    """
    return orchestrator.claim_open_turn_roots(
        game_id=game_id,
        perspective=perspective,
        player_id=player_id,
        open_turn=open_turn,
        analytic_ids=FLEET_WALK_ANALYTIC_IDS,
    )


def player_game_live_walk_rows(game_id: int, player_id: int) -> tuple[LiveWalkShell, ...]:
    """The player's live fleet and scoreboard rows in one game, on every perspective.

    One registry scan of published snapshots; it takes no lock.
    """
    return tuple(
        row
        for row in live_walk_shells()
        if row.key.game_id == game_id and row.key.player_id == player_id
    )


def player_live_walk_rows(
    game_id: int,
    perspective: int,
    player_id: int,
) -> tuple[LiveWalkShell, ...]:
    """The player's live fleet and scoreboard rows in one game and perspective."""
    return tuple(
        row
        for row in player_game_live_walk_rows(game_id, player_id)
        if row.key.perspective == perspective
    )


def is_fleet_row(row: LiveWalkShell) -> bool:
    """Whether a live walk row is a fleet row, not a scoreboard row."""
    return row.stream.analytic_id == FLEET_ANALYTIC_ID


def bump_watched_turns(
    *,
    backfill_enabled: bool,
    live_rows: Iterable[LiveWalkShell],
) -> frozenset[int]:
    """The turns whose running off-walk work a durable bump keeps.

    With the setting off, the turns of the player's live rows: work there
    still serves an open row and the wake re-admits that row. With the
    setting on, none: every live row submits a new walk.
    """
    if backfill_enabled:
        return frozenset()
    return frozenset(row.key.turn for row in live_rows)


@dataclass(frozen=True)
class BumpSettlePolicy(InFlightSettlePolicy):
    """What a durable bump does to one node of the player's fleet and scoreboard work.

    A running node off the walk on a watched turn is kept. Every other node
    is aborted, so the player's walk always stops and nothing it ran can
    stamp the old mark.
    """

    watched_turns: frozenset[int]

    def unstarted(self, candidate: InFlightCandidate) -> UnstartedDisposition:
        return UnstartedDisposition.ABORT

    def running(self, candidate: InFlightCandidate) -> RunningDisposition:
        if not candidate.submission_open.on_walk and candidate.scope.turn in self.watched_turns:
            return RunningDisposition.KEEP
        return RunningDisposition.ABORT


def rerun_affected_turns(settings: GameSettings, turn: int) -> RerunAffectedTurns:
    """The turns a re-run of the scores row at ``turn`` affects when its answer changes.

    Fleet at ``turn`` refines from that row and later fleet builds on it, so every
    turn from there on is affected and the mark reopens there. An accelerated game
    with first reliable turn N differs in two ways:

    - Before N, the turns end at N-1 and the mark stays: no turn from N on reads
      an earlier one.
    - At N, the backfill turns are affected too, because their fleet can close from
      row N. The mark still reopens from N: a start turn left below N would put
      every later ledger off the mark at the next bump.
    """
    first_reliable_turn = first_reliable_accelerated_scoreboard_turn(settings)
    if first_reliable_turn is not None and turn < first_reliable_turn:
        return RerunAffectedTurns(first=turn, last=first_reliable_turn - 1, mark_reopens_from=None)
    first = turn
    if turn == first_reliable_turn:
        first = min(accelerated_backfill_scoreboard_turns(settings), default=turn)
    return RerunAffectedTurns(first=first, last=None, mark_reopens_from=turn)


@dataclass(frozen=True)
class RerunSettlePolicy(InFlightSettlePolicy):
    """What a re-run with a changed answer does to one node of the player's work.

    Every node at an affected turn was planned on the replaced answer and is
    aborted, except ``kept_scope``, the re-run's own node. Work at any other turn
    is kept.
    """

    kept_scope: ComputeScope
    affected: RerunAffectedTurns

    def unstarted(self, candidate: InFlightCandidate) -> UnstartedDisposition:
        if self._keeps(candidate.scope):
            return UnstartedDisposition.KEEP
        return UnstartedDisposition.ABORT

    def running(self, candidate: InFlightCandidate) -> RunningDisposition:
        if self._keeps(candidate.scope):
            return RunningDisposition.KEEP
        return RunningDisposition.ABORT

    def _keeps(self, scope: ComputeScope) -> bool:
        return scope == self.kept_scope or not self.affected.includes(scope.turn)


@dataclass(frozen=True)
class LiveRowWake:
    """Reschedule one live fleet or scoreboard row through its stream."""

    row: LiveWalkShell


@dataclass(frozen=True)
class FleetScopeWake:
    """Wake one fleet scope: its open stream's row, or a ``force_fresh`` submit."""

    scope: ComputeScope


WakeTarget: TypeAlias = LiveRowWake | FleetScopeWake


class BumpRecompute(Protocol):
    """What one bump settles and wakes."""

    def settle_policy(self, live_rows: tuple[LiveWalkShell, ...]) -> InFlightSettlePolicy | None:
        """The policy the bump settles the player's work with, or None to settle nothing."""
        ...

    def wake_targets(
        self,
        *,
        known_turns: frozenset[int],
        stopped: frozenset[ComputeScope],
        live_rows: tuple[LiveWalkShell, ...],
    ) -> tuple[WakeTarget, ...]:
        """What to wake once the bump has published.

        ``known_turns`` are the ledger bump's turns, ``stopped`` the scopes the
        settle stopped, and ``live_rows`` a scan taken after the publish.
        """
        ...


@dataclass(frozen=True)
class DurableRecompute(BumpRecompute):
    """A durable bump from evidence at ``host_turn``: the one live-row rule."""

    host_turn: int
    backfill_enabled: bool

    def settle_policy(self, live_rows: tuple[LiveWalkShell, ...]) -> BumpSettlePolicy:
        return BumpSettlePolicy(
            watched_turns=bump_watched_turns(
                backfill_enabled=self.backfill_enabled, live_rows=live_rows
            )
        )

    def wake_targets(
        self,
        *,
        known_turns: frozenset[int],
        stopped: frozenset[ComputeScope],
        live_rows: tuple[LiveWalkShell, ...],
    ) -> tuple[WakeTarget, ...]:
        """Live rows at ``host_turn`` and later, and live rows whose own root was stopped.

        A known turn with no live row is not woken: it keeps its old generation
        until something opens it.
        """
        return tuple(
            LiveRowWake(row=row)
            for row in live_rows
            if row.key.turn >= self.host_turn or has_stopped_scope(row, stopped)
        )


def failed_fleet_rows(
    rows: Iterable[LiveWalkShell],
    scope_views: ScopeNodeViews,
    *,
    host_turn: int,
) -> tuple[LiveWalkShell, ...]:
    """The live fleet rows at ``host_turn`` and later whose own node is ``failed`` now.

    A stamped scores persist leaves the mark in place, so it wakes only these:
    a failed fleet row may have failed on a scores row this persist supplies.
    A node aborted on purpose is ``failed`` too. Each view is read at the call,
    so a node that fails later waits for the next persist.
    """
    return tuple(
        row
        for row in rows
        if is_fleet_row(row)
        and row.key.turn >= host_turn
        and _is_failed(scope_views, row.own_scope)
    )


def _is_failed(scope_views: ScopeNodeViews, scope: ComputeScope) -> bool:
    view = scope_views.peek_scope_view(scope)
    return view is not None and view.state == "failed"


@dataclass(frozen=True)
class HeldRecompute(BumpRecompute):
    """Held admission: settle nothing and wake every known fleet turn of the player."""

    game_id: int
    perspective: int
    player_id: int

    def settle_policy(self, live_rows: tuple[LiveWalkShell, ...]) -> None:
        return None

    def wake_targets(
        self,
        *,
        known_turns: frozenset[int],
        stopped: frozenset[ComputeScope],
        live_rows: tuple[LiveWalkShell, ...],
    ) -> tuple[WakeTarget, ...]:
        return tuple(
            FleetScopeWake(
                scope=fleet_compute_scope(
                    game_id=self.game_id,
                    perspective=self.perspective,
                    turn=turn,
                    player_id=self.player_id,
                )
            )
            for turn in sorted(known_turns)
        )


@dataclass(frozen=True)
class DurableScoresEvidence:
    """One durable scores persist, split by which backfill each step uses.

    Stamp versus bump uses the carried submission choice: ``decision_backfill``
    and ``open_turn``. Both are None when this host turn has no unconsumed
    root, and that persist cannot stamp.

    ``wake_backfill`` is the current backfill record. It chooses what a bump
    watches. It does not classify the mark.
    """

    open_turn: int | None
    decision_backfill: bool | None
    wake_backfill: bool


def resolve_durable_scores_evidence(
    roots: tuple[OpenTurnRoot, ...],
    *,
    host_turn: int,
    wake_backfill: bool,
) -> DurableScoresEvidence:
    """Carried submission choice and the current backfill record.

    ``open_turn`` is set exactly when an unconsumed root at ``host_turn``
    carries a backfill choice. A scores root wins over a fleet root. That is
    also when that root is consumed.
    """
    carried = preferred_unconsumed_root_backfill(
        roots,
        host_turn=host_turn,
        preferred_analytic_id=SCORES_ANALYTIC_ID,
    )
    return DurableScoresEvidence(
        open_turn=None if carried is None else host_turn,
        decision_backfill=carried,
        wake_backfill=wake_backfill,
    )


@dataclass(frozen=True)
class StaleLedgers:
    """One player's fleet ledgers on one perspective to delete.

    A superseded row N makes the backfill turns' stale
    (:func:`ledger_deletes_for`); a recompute or a stored turn, every stored
    one from its turn on.
    """

    perspective: int
    player_id: int
    turns: frozenset[int]


def ledger_deletes_for(
    report: RowsSuperseded,
    settings_for: TurnSettingsReader,
) -> tuple[StaleLedgers, ...]:
    """The fleet ledgers ``report``'s superseded rows make stale, by perspective then player.

    A fleet ledger at a backfill turn (:func:`accelerated_backfill_scoreboard_turns`)
    can close from the stored first reliable row N, so for each player whose
    row N the report names, every backfill turn's ledger is stale, whether or
    not that turn has a row of its own. No other superseded row makes a ledger
    stale. Each perspective's settings are read at its latest reported host
    turn, which is stored because a row there was. Perspectives and players
    ascend; a game with no accelerated start names nothing.
    """
    stale: list[StaleLedgers] = []
    for perspective, by_player in sorted(report.rows.items()):
        latest_host_turn = max(max(host_turns) for host_turns in by_player.values())
        settings = settings_for(report.game_id, perspective, latest_host_turn)
        first_reliable_turn = first_reliable_accelerated_scoreboard_turn(settings)
        backfill_turns = frozenset(accelerated_backfill_scoreboard_turns(settings))
        if first_reliable_turn is None or not backfill_turns:
            continue
        stale.extend(
            StaleLedgers(perspective=perspective, player_id=player_id, turns=backfill_turns)
            for player_id, host_turns in sorted(by_player.items())
            if first_reliable_turn in host_turns
        )
    return tuple(stale)


StoredLedgerTurnsFrom: TypeAlias = Callable[[int, int, int], Mapping[int, frozenset[int]]]
"""Each player's stored fleet ledger turns at or after a turn: (game, perspective, turn)."""


def ledger_deletes_from_earliest_row(
    report: RowsSuperseded,
    stored_ledger_turns_from: StoredLedgerTurnsFrom,
) -> tuple[StaleLedgers, ...]:
    """Each reported player's stored fleet ledgers from its earliest reported host turn on.

    A player's ledger at turn T refines from that player's own scores row at T
    and, through its prior chain, builds on earlier ones, so it is taken as
    stale once any of them is gone. Other players' ledgers
    are untouched. Perspectives and players ascend; a player with no stored
    ledger there is absent.
    """
    stale: list[StaleLedgers] = []
    for perspective, by_player in sorted(report.rows.items()):
        for player_id, host_turns in sorted(by_player.items()):
            stored = stored_ledger_turns_from(report.game_id, perspective, min(host_turns))
            turns = stored.get(player_id, frozenset())
            if turns:
                stale.append(
                    StaleLedgers(perspective=perspective, player_id=player_id, turns=turns)
                )
    return tuple(stale)


def ledger_deletes_for_cleared_rows(
    report: RowsSuperseded,
    settings_for: TurnSettingsReader,
    stored_ledger_turns_from: StoredLedgerTurnsFrom,
) -> tuple[StaleLedgers, ...]:
    """Every fleet ledger that removing ``report``'s rows makes stale, one entry per player.

    The union of the pre-N cascade (:func:`ledger_deletes_for`) and the
    later-turn rule (:func:`ledger_deletes_from_earliest_row`), by perspective
    then player. The pre-N cascade can name a backfill turn with no stored
    ledger; the deleter skips those.
    """
    turns_by_player: dict[tuple[int, int], frozenset[int]] = {}
    for stale in (
        *ledger_deletes_for(report, settings_for),
        *ledger_deletes_from_earliest_row(report, stored_ledger_turns_from),
    ):
        key = (stale.perspective, stale.player_id)
        turns_by_player[key] = turns_by_player.get(key, frozenset()) | stale.turns
    return tuple(
        StaleLedgers(perspective=perspective, player_id=player_id, turns=turns)
        for (perspective, player_id), turns in sorted(turns_by_player.items())
    )
