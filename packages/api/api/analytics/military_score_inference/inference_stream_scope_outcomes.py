"""Map orchestrator scope outcomes onto scores inference row-run / stream terminals.

Owns the scores ``register_scope_outcome_listener`` decision tree: the
cancel-abort stamped cancel (and no stream terminal), peer-binding races,
durable complete/fail with a ladder stamp release, orphan fallback, and
row-run finalize. Stream terminal *delivery* stays in
``inference_stream_resolution``.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from api.analytics.military_score_inference.inference_stream_resolution import (
    row_failed_for_outcome,
)
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.military_score_inference.inference_stream_session import (
    InferenceRowStreamSession,
)
from api.analytics.military_score_inference.stream_terminal_policy import TerminalSource
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute.orchestrator_observers import ScopeLifecycleSnapshot
from api.compute.scope import ComputeScope, format_compute_scope_key
from api.exceptions import log_withheld_error
from api.streaming.table_stream.row_run_admission import RowLifecycleOp

if TYPE_CHECKING:
    from api.analytics.military_score_inference.inference_scheduler import (
        InferenceRowScheduler,
    )
    from api.analytics.scores.tier_row_run_registry import StampedLadderRun

logger = logging.getLogger(__name__)


class InferenceStreamScopeOutcomesMixin:
    """Scores DAG scope-outcome listener: decide complete / fail / orphan."""

    def _on_orchestrator_scope_outcome(
        self: InferenceRowScheduler,
        snapshot: ScopeLifecycleSnapshot,
    ) -> None:
        scope = snapshot.scope
        if not _is_scores_player_turn_scope(scope):
            return
        # Imported here because the registry imports this scheduler package at
        # module load.
        from api.analytics.scores.tier_row_run_registry import (
            StampedLadderRun,
            release_tier_ladder_for_scope,
        )

        # The node's tier ladder ends here, so the run its stamp names must not
        # outlive this execution.
        stamped = StampedLadderRun(scope=scope, execution_generation=snapshot.execution_generation)
        # An intentional abort (an explicit cancel, or a game change) stops the
        # stamped run's solve and refuses its persist. Do not fail (or
        # orphan-complete) the open multiplex -- a reopen or reschedule admits
        # a replacement.
        if snapshot.is_intentional_abort:
            self._cancel_stamped_ladder_run(stamped)
            return
        if snapshot.state in {"complete", "failed"}:
            release_tier_ladder_for_scope(stamped)

        self._log_withheld_failure(snapshot)
        self._apply_scope_outcome_to_matching_runs(snapshot)
        self._deliver_orphan_terminal_if_needed(snapshot)

    def _log_withheld_failure(
        self: InferenceRowScheduler, snapshot: ScopeLifecycleSnapshot
    ) -> None:
        """Log a failed node once when an open stream row is shown other text than its error.

        A re-run's failure is always logged, since its row normally shows the
        stored row in the error's place.
        """
        if snapshot.state != "failed" or snapshot.error is None:
            return
        session = self._open_stream_session_for_scope(snapshot.scope)
        if session is None:
            return
        log_withheld_error(
            logger,
            snapshot.error,
            None if session.improves_stored_row else row_failed_for_outcome(snapshot).detail,
            context=f"Scores compute {format_compute_scope_key(snapshot.scope)} failed",
        )

    def _cancel_stamped_ladder_run(
        self: InferenceRowScheduler,
        stamped: StampedLadderRun,
    ) -> None:
        """Apply ``CANCEL`` to the run ``stamped`` names, then forget that run.

        A stamp written for a newer execution is left alone. The scheduler
        lock is held across both, scheduler then registry, as ``cancel_run``
        holds it.
        """
        from api.analytics.scores.row_lifecycle import apply_scores_row_lifecycle

        with self._lock:
            cancelled_run_id = apply_scores_row_lifecycle(RowLifecycleOp.CANCEL, stamped)
            if cancelled_run_id is not None:
                self._forget_runs_locked((cancelled_run_id,))

    def _apply_scope_outcome_to_matching_runs(
        self: InferenceRowScheduler,
        snapshot: ScopeLifecycleSnapshot,
    ) -> None:
        """Apply a non-abort outcome to the runs mapped to its scope.

        An outcome of an older execution can arrive after a reschedule has
        re-admitted the scope, routinely when an evidence bump inside a scores
        persist callback re-admits rows before the active drain delivers
        outcomes already queued. The re-admitted node is registered in its own
        lock hold and its pass runs after those outcomes, so it is still live:
        a stale failure, or a complete with no run id, is ignored as a sibling's
        (``sibling_still_active``), and a stale complete names its old run id,
        which no longer maps to the scope.
        """
        scope = snapshot.scope
        wire_run_id = self._run_id_from_result_wire(snapshot.result_wire)
        sibling_still_active = self._scope_has_live_nonterminal_work(scope)

        with self._lock:
            matching_run_ids = self._run_ids_at_root_scope_locked(scope)
            if wire_run_id is not None:
                matching_run_ids = [run_id for run_id in matching_run_ids if run_id == wire_run_id]

        for run_id in matching_run_ids:
            self._apply_scope_outcome_to_run(
                snapshot,
                run_id=run_id,
                sibling_still_active=sibling_still_active,
            )

    def _apply_scope_outcome_to_run(
        self: InferenceRowScheduler,
        snapshot: ScopeLifecycleSnapshot,
        *,
        run_id: str,
        sibling_still_active: bool,
    ) -> None:
        scope = snapshot.scope
        row_run = self._adapter_row_run(run_id)
        if row_run is None:
            # Stale scheduler entry (registry already dropped). Remove it so the
            # ensure-terminal fallback below can finish an open multiplex row.
            with self._lock:
                self._remove_run_locked(run_id)
            return

        session = row_run.session
        deliver_session = self._open_stream_session_for_scope(scope) or session

        if snapshot.state == "failed":
            if sibling_still_active:
                # A peer binding (e.g. a table stream's) still owns the shared RowRun.
                # Do not fail the stream or unregister -- the peer may still succeed.
                return
            self._deliver_row_terminal(
                source=TerminalSource.SCOPE_OUTCOME,
                scope=scope,
                session=deliver_session,
                event=row_failed_for_outcome(snapshot),
            )
            self._finalize_row_run(session)
            return

        if snapshot.state != "complete":
            return

        row_complete = self._row_complete_from_result_wire(snapshot.result_wire)
        if row_complete is None:
            if sibling_still_active:
                return
            # Parity with orphan empty-complete: admission before RowFailed.
            self._deliver_row_terminal(
                source=TerminalSource.SCOPE_OUTCOME,
                scope=scope,
                session=deliver_session,
            )
            self._finalize_row_run(session)
            return

        # Always attempt delivery: RowComplete may upgrade a prior empty/admission
        # terminal for the same stream session after force_fresh re-solve.
        self._deliver_row_terminal(
            source=TerminalSource.SCOPE_OUTCOME,
            scope=scope,
            session=deliver_session,
            event=row_complete,
        )
        if sibling_still_active:
            # Keep the process-wide RowRun registered until the last binding
            # for this scope reaches a terminal state (background + stream share it).
            return
        self._finalize_row_run(session)

    def _deliver_orphan_terminal_if_needed(
        self: InferenceRowScheduler,
        snapshot: ScopeLifecycleSnapshot,
    ) -> None:
        # Always re-check after matching-run handling. Empty / idempotent tier_solve can
        # leave the DAG terminal while multiplex still waits (stale ``_runs``, cancelled
        # session skip, or peer unregister). Do not rely on matching_run_ids alone.
        scope = snapshot.scope
        if snapshot.state in {"complete", "failed"} and not (
            self._scope_has_live_nonterminal_work(scope)
        ):
            self._deliver_row_terminal(
                source=TerminalSource.ORPHAN,
                scope=scope,
                snapshot=snapshot,
            )

    def _finalize_row_run(self: InferenceRowScheduler, session: InferenceRowStreamSession) -> None:
        with self._lock:
            self._remove_run_locked(session.run_id)

    @staticmethod
    def _run_id_from_result_wire(result_wire: object | None) -> str | None:
        if not isinstance(result_wire, dict):
            return None
        run_id = result_wire.get("runId")
        return run_id if isinstance(run_id, str) else None

    @staticmethod
    def _scope_has_live_nonterminal_work(scope: ComputeScope) -> bool:
        """True when the singleton orchestrator still has non-terminal work for scope.

        Background warm and table-stream bindings share the singleton orchestrator's
        one DAG per scope; a still-running node means a sibling submission is in flight.
        """
        from api.compute.runtime import get_compute_orchestrator

        return get_compute_orchestrator().has_nonterminal_scope_work(scope)


def _is_scores_player_turn_scope(scope: ComputeScope) -> bool:
    return (
        scope.analytic_id == SCORES_ANALYTIC_ID
        and InferenceStreamScope.try_from_root(scope) is not None
    )
