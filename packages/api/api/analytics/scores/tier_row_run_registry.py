"""Scores instance of the generic table-stream row-run shell + admission pattern.

Owns scores ``RowRun`` shells and compact persist admission. Types
(``RowRunPhase``, ``PersistAdmission``) are generic stream-row vocabulary from
:mod:`api.streaming.table_stream.row_run_admission` -- not scores-private.

Retained shells use ``RowRunPhase`` (``REGISTERED`` / ``DETACHED`` only). Detach keeps
a shell, as ``DETACHED``, only while the scope's ladder stamp names it; any
other run is retired at detach.
Cancel drops the shell immediately, which releases a ladder stamp that names
it, and records compact cancelled admission keyed by scores scope. A later
``REGISTERED`` for the same scope supersedes that cancelled admission
(preempt / re-adopt). Memory is O(scopes with an outstanding cancel), not an
unbounded UUID FIFO.

Lifecycle matrix sides (detach / cancel / retire) are applied by
:func:`api.analytics.scores.row_lifecycle.apply_scores_row_lifecycle`.
Whether a tier step's row save may still write is one question,
:func:`is_current_ladder_claim`: the scope's ladder stamp must equal the one
the step's claim wrote. Neither admission nor shell phase decides it.

Tier ladder resume and hand-over. Each ``tier_solve`` wire build claims the
scope's ladder through :func:`claim_tier_ladder`, one atomic registry
operation that chooses the RowRun, hands the ladder over, retires the scope's
other runs and writes the scope's :class:`TierLadderStamp`: the RowRun whose
ladder serves the scores node, the node's execution generation and the scores
epoch. Detach removes the run from the scope's candidates but keeps the
stamp, so the next continuation of the same node resumes its own
``DETACHED`` RowRun instead of restarting the ladder. The stamp is guarded on
read: a node replacement or a scores epoch change retires the ``DETACHED``
shell and the caller takes the admit path.

Each ``REGISTERED`` run is a candidate for its scope, recorded with the
:class:`ClaimPrecedence` its registering caller gave it. Which run holds the
scope is decided on read by one ranking, :func:`_rank_scope_runs_locked`,
which the claim and :func:`get_row_run_for_scope` each apply with their own
stamp input. A run that loses the ranking stays registered, so it can still
win once the runs above it leave; the next claim that picks another winner
retires it.

When the claim's winner is not the run the serving stamp names (a reopened
stream's run, or a stream's run at a hop a walk's background run was
solving), the claim hands the unfinished ladder over: the stamped run's
:class:`TierLadder` moves to the new run while the stamp still serves this
node execution and scores epoch. A winner the serving stamp does not name,
and that receives no hand-over, gets a pending ladder rebuild instead
(:func:`take_pending_rebuild`). Every other ``REGISTERED`` or ``DETACHED``
run for the scope is retired, and their ids are returned so the scheduler
forgets them. A stamp is also released when its shell is dropped (cancel,
retire) and when the scores node completes or fails
(:func:`release_tier_ladder_for_scope`), which also retires a ``DETACHED``
shell.

A node execution that ends by abort instead cancels the run its stamp names:
``CANCEL`` on a :class:`StampedLadderRun` releases the stamp and drops and
records that shell in one hold (:func:`_mark_stamped_row_run_cancelled`),
only while the stamp still has that execution generation. A claim made for an
execution that has already ended changes nothing.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from api.analytics.fleet.counterparty_ledger import counterparty_fleet_loader
from api.analytics.military_score_inference.inference_row_runner import InferenceTierJobCallbacks
from api.analytics.military_score_inference.inference_stream_orchestration import (
    InferenceStreamOrchestration,
    new_ladder_state,
)
from api.analytics.military_score_inference.inference_stream_scope import InferenceRowScope
from api.analytics.military_score_inference.inference_stream_session import (
    InferenceRowStreamSession,
)
from api.analytics.military_score_inference.row_run import RowRun
from api.analytics.military_score_inference.tier_ladder import LadderRebuild, TierLadder
from api.analytics.scores.persist_decision import (
    PersistDecision,
    persist_decision_from_admission,
)
from api.compute.errors import ComputeExecutionEndedError
from api.compute.scope import ComputeScope, format_compute_scope_key
from api.streaming.table_stream.row_run_admission import PersistAdmission, RowRunPhase


@dataclass(frozen=True, slots=True)
class TierLadderStamp:
    """The RowRun whose ladder serves one scores node execution at one scores epoch."""

    run_id: str
    execution_generation: int
    scores_epoch: int

    def serves(self, *, execution_generation: int, scores_epoch: int) -> bool:
        return (self.execution_generation, self.scores_epoch) == (
            execution_generation,
            scores_epoch,
        )


@dataclass(frozen=True, slots=True)
class StampedLadderRun:
    """The RowRun a scope's ladder stamp names for one scores node execution.

    It names a run only while the stamp still has that execution generation:
    a stamp written for a later execution names nothing for this one.
    """

    scope: ComputeScope
    execution_generation: int


class ClaimPrecedence(Enum):
    """The role of the caller registering a RowRun for its scope.

    The registering caller decides; the registry ranks on it: the latest
    ``STREAM`` run, then the stamped run, then the earliest ``BACKGROUND``
    run (:func:`_rank_scope_runs_locked`).
    """

    # A run a table stream owns, or the probe's run (the scope's only run).
    STREAM = "stream"
    # A run no stream owns: an export admit, a walk hop, or a connect
    # admission that lost its scope.
    BACKGROUND = "background"


class LadderSource(Enum):
    """Where the ladder a claimed run solves next came from."""

    # The run's own ladder, which this node execution had claimed already.
    CONTINUED = "continued"
    # Another run's unfinished ladder. The claimed run's stream has not yet
    # seen its held solutions.
    HANDED_OVER = "handed_over"
    # A fresh ladder, which the run's next tier step builds from the claim's rebuild.
    REBUILT = "rebuilt"


@dataclass(frozen=True, slots=True)
class LadderClaim:
    """The RowRun stamped to serve a scope's ladder, and what the claim did to the others.

    ``stamp`` is the stamp the claim wrote, which a save made under this
    claim must still find (:func:`is_current_ladder_claim`).
    ``retired_run_ids`` names every other run for the scope, now retired; the
    scheduler forgets them. ``source`` says where the ladder ``run`` solves
    next came from.
    """

    run: RowRun
    stamp: TierLadderStamp
    retired_run_ids: tuple[str, ...]
    source: LadderSource


_lock = threading.Lock()
# REGISTERED and DETACHED shells only -- cancel never retains a shell.
_runs_by_id: dict[str, RowRun] = {}
# The scope's REGISTERED runs, run id -> precedence; insertion order is
# registration order, which the ranking relies on.
_registered_by_scope_key: dict[InferenceRowScope, dict[str, ClaimPrecedence]] = {}
_tier_callbacks_by_run_id: dict[str, InferenceTierJobCallbacks] = {}
# Compact cancelled admission: at most one run_id per scores scope.
_cancelled_admissions: dict[str, InferenceRowScope] = {}
_cancelled_run_by_scope: dict[InferenceRowScope, str] = {}
# One tier ladder per scores scope; its shell is always retained.
_ladder_stamp_by_scope_key: dict[InferenceRowScope, TierLadderStamp] = {}


def _remove_candidate_locked(run: RowRun) -> None:
    """Drop ``run`` from its scope's candidates. Caller holds ``_lock``."""
    scope_key = InferenceRowScope.from_session(run.session)
    candidates = _registered_by_scope_key.get(scope_key)
    if candidates is None:
        return
    candidates.pop(run.run_id, None)
    if not candidates:
        del _registered_by_scope_key[scope_key]


def _rank_scope_runs_locked(scope_key: InferenceRowScope, stamped: RowRun | None) -> RowRun | None:
    """The run that holds ``scope_key``: the single statement of the scope's ranking.

    In order: the latest-registered ``STREAM`` candidate, then ``stamped``,
    then the earliest-registered ``BACKGROUND`` candidate. So a stream's
    run always takes the scope, and a background run never displaces a
    stream's run or a stamped run. Candidates are the scope's ``REGISTERED``
    runs; a ``DETACHED`` run competes only as ``stamped``. Caller holds
    ``_lock``.
    """
    candidates = _registered_by_scope_key.get(scope_key, {})
    stream_run_ids = [
        run_id for run_id, precedence in candidates.items() if precedence is ClaimPrecedence.STREAM
    ]
    if stream_run_ids:
        return _runs_by_id[stream_run_ids[-1]]
    if stamped is not None:
        return stamped
    # With no STREAM candidate, every candidate is BACKGROUND.
    background_run_id = next(iter(candidates), None)
    return None if background_run_id is None else _runs_by_id[background_run_id]


def _stamped_run_locked(stamp: TierLadderStamp | None) -> RowRun | None:
    """The shell ``stamp`` names (dropping a shell releases its stamp). Caller holds ``_lock``."""
    return None if stamp is None else _runs_by_id[stamp.run_id]


def _drop_shell_locked(run_id: str) -> RowRun | None:
    """Drop ``run_id``'s shell and everything keyed by it, returning the shell.

    Removes the shell, its place among its scope's candidates and its tier
    callbacks, and releases the scope's ladder stamp when the stamp names it.
    Returns None when no shell is retained. Caller holds ``_lock``.
    """
    run = _runs_by_id.pop(run_id, None)
    if run is None:
        return None
    _remove_candidate_locked(run)
    _tier_callbacks_by_run_id.pop(run_id, None)
    scope_key = InferenceRowScope.from_session(run.session)
    stamp = _ladder_stamp_by_scope_key.get(scope_key)
    if stamp is not None and stamp.run_id == run_id:
        _ladder_stamp_by_scope_key.pop(scope_key, None)
    return run


def _retire_row_run_locked(run_id: str) -> None:
    """RETIRE side: drop the shell and clear admission. Caller holds ``_lock``."""
    _forget_cancelled_locked(run_id)
    _drop_shell_locked(run_id)


def _release_ladder_stamp_locked(scope_key: InferenceRowScope) -> None:
    """Drop the scope's ladder stamp and retire its shell when no stream owns it.

    A ``REGISTERED`` shell stays: its stream retires it at finalize. Caller
    holds ``_lock``.
    """
    stamp = _ladder_stamp_by_scope_key.pop(scope_key, None)
    if stamp is None:
        return
    run = _runs_by_id.get(stamp.run_id)
    if run is not None and run.phase is RowRunPhase.DETACHED:
        _retire_row_run_locked(stamp.run_id)


def _stamp_for_execution_locked(stamped: StampedLadderRun) -> TierLadderStamp | None:
    """The scope's ladder stamp while it has ``stamped``'s generation. Caller holds ``_lock``."""
    stamp = _ladder_stamp_by_scope_key.get(InferenceRowScope.from_root(stamped.scope))
    if stamp is None or stamp.execution_generation != stamped.execution_generation:
        return None
    return stamp


def _forget_cancelled_locked(run_id: str) -> None:
    """Drop compact cancelled admission for ``run_id``. Caller holds ``_lock``."""
    scope_key = _cancelled_admissions.pop(run_id, None)
    if scope_key is not None and _cancelled_run_by_scope.get(scope_key) == run_id:
        _cancelled_run_by_scope.pop(scope_key, None)


def _supersede_cancelled_for_scope_locked(scope_key: InferenceRowScope) -> None:
    """Clear any cancelled admission for ``scope_key``. Caller holds ``_lock``."""
    prior = _cancelled_run_by_scope.pop(scope_key, None)
    if prior is not None:
        _cancelled_admissions.pop(prior, None)


def _record_cancelled_locked(run_id: str, scope_key: InferenceRowScope) -> None:
    """Remember cancelled admission for ``run_id`` under ``scope_key``. Caller holds ``_lock``."""
    _forget_cancelled_locked(run_id)
    _supersede_cancelled_for_scope_locked(scope_key)
    _cancelled_admissions[run_id] = scope_key
    _cancelled_run_by_scope[scope_key] = run_id


def new_tier_row_run(
    session: InferenceRowStreamSession,
    *,
    orchestration: InferenceStreamOrchestration | None = None,
) -> RowRun:
    """Build one scores tier row run with a fresh ladder seeded from ``session``.

    The ladder's counterparty loader reads donor fleet ledgers through the
    session's query context when it has one. A row with an ``orchestration``
    gets no loader: its segments solve other turns than the one those ledgers precede.
    """
    load_counterparty_fleet = None
    if orchestration is None:
        load_counterparty_fleet = counterparty_fleet_loader(
            session.query_context,
            game_id=session.game_id,
            perspective=session.perspective,
            settings=session.turn.settings,
            turn_number=session.turn_number,
        )
    ladder_state = new_ladder_state(session, load_counterparty_fleet=load_counterparty_fleet)
    return RowRun(session, ladder=TierLadder(ladder_state, orchestration, scores_epoch=None))


def register_row_run(run: RowRun, *, precedence: ClaimPrecedence) -> None:
    """Register one RowRun for orchestrator tier_solve wire build and execution.

    The run becomes a candidate for its scope with ``precedence``, which
    :func:`_rank_scope_runs_locked` ranks it by; the phase and the
    candidate change in one lock hold. A ``DETACHED`` run may register
    again. Raises ``ValueError`` when the run is already ``REGISTERED``.
    """
    scope_key = InferenceRowScope.from_session(run.session)
    with _lock:
        candidates = _registered_by_scope_key.setdefault(scope_key, {})
        if run.run_id in candidates:
            raise ValueError(f"RowRun {run.run_id} is already registered")
        # Same-scope re-register supersedes prior cancelled admission (preempt path).
        _supersede_cancelled_for_scope_locked(scope_key)
        _forget_cancelled_locked(run.run_id)
        run.phase = RowRunPhase.REGISTERED
        _runs_by_id[run.run_id] = run
        candidates[run.run_id] = precedence


def get_row_run(run_id: str) -> RowRun | None:
    """Return a retained REGISTERED or DETACHED shell, if any."""
    with _lock:
        return _runs_by_id.get(run_id)


def get_row_run_for_scope(scope: ComputeScope) -> RowRun | None:
    """Return the ``REGISTERED`` RowRun that holds ``scope`` now, if any.

    It ranks the scope's runs (:func:`_rank_scope_runs_locked`) with the run
    the scope's current ladder stamp names, serving or not, and returns the
    winner only when it is ``REGISTERED``. So while a ``DETACHED`` stamped
    shell holds the scope, no background run is returned.
    """
    scope_key = InferenceRowScope.from_root(scope)
    with _lock:
        holder = _rank_scope_runs_locked(
            scope_key, _stamped_run_locked(_ladder_stamp_by_scope_key.get(scope_key))
        )
        if holder is None or holder.phase is not RowRunPhase.REGISTERED:
            return None
        return holder


def claim_tier_ladder(
    scope: ComputeScope,
    *,
    execution_generation: int,
    rebuild: LadderRebuild,
    is_execution_live: Callable[[], bool],
) -> LadderClaim | None:
    """Choose the RowRun whose ladder serves this scores node execution, and stamp it.

    One hold of the registry lock chooses the winner, decides which ladder it
    runs, retires every other run for the scope and stamps the winner, so a
    run registered concurrently is either seen here or survives to be ranked
    at the next claim.

    An execution that has ended claims nothing: when ``is_execution_live``
    is false inside the hold, the claim raises
    :class:`~api.compute.errors.ComputeExecutionEndedError` before it stamps,
    releases or retires anything. The node's abort lands before its
    scope-outcome listener runs, and that listener takes this lock to cancel
    the stamped run, so a claim either sees the execution ended or writes a
    stamp the listener then cancels.

    The winner is the top of the scope's ranking
    (:func:`_rank_scope_runs_locked`), given the run the stamp names while
    the stamp serves this execution and scores epoch (normally ``DETACHED``
    after its stream closed).

    The winner runs its own ladder only when the serving stamp names it: that
    ladder was claimed for this execution at this epoch. When the serving
    stamp names another run whose ladder is unfinished, that ladder moves to
    the winner as one :class:`TierLadder`, with the holder's pending rebuild.
    Otherwise the winner gets ``rebuild`` as its pending rebuild, which the
    next tier step applies before it solves: a fresh run, a run whose ladder a
    stale stamp names (a new execution, or a moved epoch such as a hull mask
    change), and a finished held ladder all restart from ``rebuild``'s mask.
    The claim's scores epoch is ``rebuild.scores_epoch``: the stamp, the
    serving check and a rebuilt ladder all carry it.

    Every other ``REGISTERED`` or ``DETACHED`` run for the scope (its other
    candidates and the stamped shell) is retired (the RETIRE side) and named
    in the claim. With no winner, a stale stamp is released (retiring its
    ``DETACHED`` shell) and None is returned: the caller admits, which does
    I/O outside this lock, and claims again.

    The claim holds only the registry lock and never takes a ``tier_lock``. A
    hand-over relies on this invariant: a stamp that serves the current
    execution names a run with no tier step in flight. Within one execution
    the node runs one step at a time and the wire is built between steps. An
    aborted execution's step may still be running, but that execution never
    serves again: its listener cancels the run its stamp names, and a newer
    execution's claim never treats its stamp as serving. A newer execution may
    still claim the same ``REGISTERED`` run (the scope's top-ranked run) while
    the aborted step runs. It then gets a pending rebuild, and its step,
    serialised behind the aborted one on the run's ``tier_lock``, replaces
    whatever the aborted step wrote back. A late listener for the
    aborted execution leaves that newer stamp alone.
    """
    scope_key = InferenceRowScope.from_root(scope)
    scores_epoch = rebuild.scores_epoch
    with _lock:
        if not is_execution_live():
            raise ComputeExecutionEndedError(
                f"scores ladder claim refused: {format_compute_scope_key(scope)} "
                f"execution {execution_generation} has ended"
            )
        stamp = _ladder_stamp_by_scope_key.get(scope_key)
        serving_stamp = (
            stamp
            if stamp is not None
            and stamp.serves(execution_generation=execution_generation, scores_epoch=scores_epoch)
            else None
        )
        serving_run = _stamped_run_locked(serving_stamp)
        winner = _rank_scope_runs_locked(scope_key, serving_run)
        if winner is None:
            if stamp is not None:
                _release_ladder_stamp_locked(scope_key)
            return None
        if winner is serving_run:
            source = LadderSource.CONTINUED
        elif serving_run is not None and _hand_over_unfinished_ladder_locked(serving_run, winner):
            source = LadderSource.HANDED_OVER
        else:
            source = LadderSource.REBUILT
            winner.pending_rebuild = rebuild
        # The stamped shell is the scope's only run outside its candidates.
        scope_run_ids = dict.fromkeys(_registered_by_scope_key.get(scope_key, {}))
        if stamp is not None:
            scope_run_ids[stamp.run_id] = None
        retired_run_ids = tuple(run_id for run_id in scope_run_ids if run_id != winner.run_id)
        claimed_stamp = TierLadderStamp(winner.run_id, execution_generation, scores_epoch)
        _ladder_stamp_by_scope_key[scope_key] = claimed_stamp
        for run_id in retired_run_ids:
            _retire_row_run_locked(run_id)
        return LadderClaim(
            run=winner,
            stamp=claimed_stamp,
            retired_run_ids=retired_run_ids,
            source=source,
        )


def is_current_ladder_claim(scope: ComputeScope, stamp: TierLadderStamp) -> bool:
    """Whether ``stamp``'s ladder claim is still ``scope``'s current one.

    This decides whether a row save made under that claim may write. The whole
    stamp is compared, so a newer execution's claim ends an older one's also
    when both name the same run. False once the stamp is released: by a cancel
    or a retire of its run, or by the end of its node.
    """
    with _lock:
        return _ladder_stamp_by_scope_key.get(InferenceRowScope.from_root(scope)) == stamp


def _hand_over_unfinished_ladder_locked(holder: RowRun, winner: RowRun) -> bool:
    """Move ``holder``'s unfinished ladder and its pending rebuild to ``winner``.

    Returns False, moving nothing, when the ladder is finished. Caller holds ``_lock``.
    """
    if holder.ladder.ladder_state.ladder_complete:
        return False
    winner.ladder = holder.ladder
    winner.pending_rebuild = holder.pending_rebuild
    return True


def take_pending_rebuild(run: RowRun) -> LadderRebuild | None:
    """Take and clear ``run``'s pending ladder rebuild, in one hold of the registry lock.

    The scores tier step calls this under the run's ``tier_lock``; a claim
    writes the field under the registry lock only, so the lock order is
    ``tier_lock`` then the registry lock, never the reverse.
    """
    with _lock:
        rebuild = run.pending_rebuild
        run.pending_rebuild = None
        return rebuild


def release_tier_ladder_for_scope(stamped: StampedLadderRun) -> None:
    """Release the scope's ladder stamp when its scores node execution completes or fails.

    A stamp written for a later node execution is left alone. An execution
    that ends by abort cancels its stamped run instead (``CANCEL`` on a
    :class:`StampedLadderRun` through ``apply_scores_row_lifecycle``).
    """
    with _lock:
        if _stamp_for_execution_locked(stamped) is not None:
            _release_ladder_stamp_locked(InferenceRowScope.from_root(stamped.scope))


def get_row_run_phase(run_id: str) -> RowRunPhase | None:
    """Retained shell phase only (``REGISTERED`` / ``DETACHED``); never admission."""
    with _lock:
        run = _runs_by_id.get(run_id)
        return None if run is None else run.phase


def get_persist_admission(run_id: str) -> PersistAdmission:
    """Registry-internal admission lookup (shell vs compact cancel vs absent).

    Not a persist gate: :func:`is_current_ladder_claim` decides whether a save
    may write. This probe exists for admission-memory unit tests only.
    """
    with _lock:
        return _persist_admission_locked(run_id)


def decide_scores_row_persist(run_id: str) -> PersistDecision:
    """Atomic admission + phase → ``PersistDecision``. No production caller.

    Not a persist gate: :func:`is_current_ladder_claim` decides whether a save
    may write. Holds ``_lock`` for the whole map so callers never compose
    :func:`get_persist_admission` and :func:`get_row_run_phase` across two
    lock acquisitions.

    Mapping (via :func:`persist_decision_from_admission`):

    - ``ALLOW`` + ``REGISTERED`` → ``allow(retire_after_write=False)``
    - ``ALLOW`` + ``DETACHED`` → ``allow(retire_after_write=True)``
    - ``CANCEL_DENY`` → ``refuse(should_retire=True)``
    - ``ABSENT`` → ``refuse(should_retire=False)``

    A cancelled run whose scope a later ``REGISTERED`` run has superseded is
    ``ABSENT``, not ``CANCEL_DENY``: the scope's compact cancel memory went
    with the supersede, so the refuse has nothing to retire.

    Cancel intent must go through
    :func:`api.analytics.scores.row_lifecycle.apply_scores_row_lifecycle`
    (``RowLifecycleOp.CANCEL``); the live cancel token is not a persist gate.
    """
    with _lock:
        admission = _persist_admission_locked(run_id)
        phase = None
        if admission is PersistAdmission.ALLOW:
            run = _runs_by_id.get(run_id)
            phase = None if run is None else run.phase
        return persist_decision_from_admission(admission, phase=phase)


def _persist_admission_locked(run_id: str) -> PersistAdmission:
    """Admission probe. Caller holds ``_lock``."""
    if run_id in _runs_by_id:
        return PersistAdmission.ALLOW
    if run_id in _cancelled_admissions:
        return PersistAdmission.CANCEL_DENY
    return PersistAdmission.ABSENT


def _detach_row_run(run_id: str) -> None:
    """Registry-private DETACH side. Public API: ``apply_scores_row_lifecycle``.

    A run the scope's ladder stamp names goes ``REGISTERED`` → ``DETACHED``: it
    stops being one of the scope's candidates and the shell is kept by id, so
    the scope's next ``tier_solve`` continuation can resume or hand over its
    ladder. Its stamp stays too, so its step in flight may still save. The
    stamp keeps the shell whether or not the stamp still serves: a stale stamp
    is released, retiring the shell, at the scope's next claim.

    Any other run is retired (the RETIRE side). Only a stamped run can have a
    step in flight or a persist to come: the claim stamps a run before its
    step runs, and the stamp is released only when the node completes or
    fails, after any persist.

    No-op when missing or already cancelled (compact). ``DETACHED`` stays
    ``DETACHED``.
    """
    with _lock:
        if run_id in _cancelled_admissions:
            return
        run = _runs_by_id.get(run_id)
        if run is None:
            return
        stamp = _ladder_stamp_by_scope_key.get(InferenceRowScope.from_session(run.session))
        if stamp is None or stamp.run_id != run_id:
            _retire_row_run_locked(run_id)
            return
        run.phase = RowRunPhase.DETACHED
        _remove_candidate_locked(run)
        _tier_callbacks_by_run_id.pop(run_id, None)


def _mark_row_run_cancelled(run_id: str) -> RowRun | None:
    """Registry-private CANCEL admission side. Public API: ``apply_scores_row_lifecycle``.

    Record cancelled admission; drop any shell; return the dropped shell if any.
    Compact cancelled memory is scope-keyed (one outstanding cancel per scores
    scope). The dropped shell is not painted with a cancel phase -- cancel is
    admission memory only. Lifecycle also seals stream cancel and cancels the
    session token.
    """
    with _lock:
        return _mark_cancelled_locked(run_id)


def _mark_stamped_row_run_cancelled(stamped: StampedLadderRun) -> RowRun | None:
    """Registry-private CANCEL side for a stamp target. Public API: ``apply_scores_row_lifecycle``.

    In one hold, and only while the scope's ladder stamp has ``stamped``'s
    execution generation, release the stamp and cancel the shell it names
    (the :func:`_mark_row_run_cancelled` side). Returns the dropped shell, or
    None when the stamp names a later execution, or when there is no stamp.
    """
    with _lock:
        stamp = _stamp_for_execution_locked(stamped)
        if stamp is None:
            return None
        _ladder_stamp_by_scope_key.pop(InferenceRowScope.from_root(stamped.scope))
        return _mark_cancelled_locked(stamp.run_id)


def _mark_cancelled_locked(run_id: str) -> RowRun | None:
    """Drop ``run_id``'s shell and record its cancelled admission. Caller holds ``_lock``."""
    dropped = _drop_shell_locked(run_id)
    if dropped is not None:
        _record_cancelled_locked(run_id, InferenceRowScope.from_session(dropped.session))
    # With no shell (already compact-cancelled, or never registered) admission stays as-is.
    return dropped


def _retire_row_run(run_id: str) -> None:
    """Registry-private RETIRE side. Public API: ``apply_scores_row_lifecycle``."""
    with _lock:
        _retire_row_run_locked(run_id)


def clear_row_runs() -> None:
    """Drop every retained RowRun and cancelled admission (full invalidate / shutdown)."""
    with _lock:
        _runs_by_id.clear()
        _registered_by_scope_key.clear()
        _tier_callbacks_by_run_id.clear()
        _cancelled_admissions.clear()
        _cancelled_run_by_scope.clear()
        _ladder_stamp_by_scope_key.clear()


def register_tier_callbacks(run_id: str, callbacks: InferenceTierJobCallbacks) -> None:
    with _lock:
        _tier_callbacks_by_run_id[run_id] = callbacks


def get_tier_callbacks(run_id: str) -> InferenceTierJobCallbacks | None:
    with _lock:
        return _tier_callbacks_by_run_id.get(run_id)


def reset_tier_row_run_registry_for_tests() -> None:
    clear_row_runs()


def retained_row_run_ids_for_tests() -> frozenset[str]:
    """Ids of every RowRun, cancelled admission or tier callback still retained."""
    with _lock:
        return (
            frozenset(_runs_by_id)
            | frozenset(_cancelled_admissions)
            | frozenset(_tier_callbacks_by_run_id)
        )
