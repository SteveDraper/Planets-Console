"""Orchestration-plane ensure: satisfied short-circuit or submit+wait."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import ExitStack
from typing import TYPE_CHECKING

from api.compute.constants import ENSURE_WAIT_TIMEOUT_SEC
from api.compute.orchestrator_state import ComputeHandle, ComputeRequest, ResolvedComputeRequest
from api.compute.orchestrator_submission import TerminalRootReuse, resolve_submission_open

if TYPE_CHECKING:
    from api.compute.orchestrator import ComputeOrchestrator


def _wait_ensure_handle(
    handle: ComputeHandle,
    *,
    timeout: float | None,
) -> ComputeHandle:
    if handle._node.is_terminal:
        error = handle.error
        if error is not None:
            raise error
        return handle
    return handle.wait(timeout=timeout)


class OrchestratorEnsureMixin:
    """Public ensure entry for designated in-process callers (#204, #202)."""

    def ensure_scope(
        self: ComputeOrchestrator,
        request: ComputeRequest,
        *,
        timeout: float | None = ENSURE_WAIT_TIMEOUT_SEC,
    ) -> ComputeHandle:
        """Bring ``request.scope`` to terminal quality on the orchestration plane.

        If durable satisfaction already holds, returns a terminal handle without
        blocking on pool work (a fresh root, planned or not, completes through
        dispatch's satisfaction short-circuit).
        Otherwise submits with the caller's ``force_fresh`` (default ``False`` per
        F1) and waits until the scope is terminal or ``timeout``.

        When durable satisfaction fails but a terminal node remains (hollow after
        wipe / invalidate), ensure submits with ``TerminalRootReuse.REPLACE_TERMINAL``,
        so ``force_fresh=False`` plans fresh work that replaces it instead of
        attaching to a stale ``complete`` or re-raising a stale failure. That
        root's walk is forced without reading satisfaction again, so it is
        planned with its dependency edges. A satisfied scope goes through the
        same prepare as ``submit``, whose own policy read chooses whether
        its walk is forced. ``_decide_root_registration`` also replaces
        every terminal node on a planned dependency scope; its fresh node's
        dispatch decides satisfaction. Explicit ``force_fresh=True`` remains
        the wipe / reschedule wake path; ensure does not silently set it.

        Defaults match grill locks: cold ensure → ``interactive_ensure`` priority.
        Pool workers and leaf ``run_step`` must never call this.
        """
        handles = self.ensure_scopes((request,), timeout=timeout)
        return handles[0]

    def ensure_scopes(
        self: ComputeOrchestrator,
        requests: Sequence[ComputeRequest],
        *,
        timeout: float | None = ENSURE_WAIT_TIMEOUT_SEC,
    ) -> tuple[ComputeHandle, ...]:
        """Bring many scopes to terminal quality, submitting all before waiting.

        Same per-request semantics as :meth:`ensure_scope` (satisfaction
        short-circuit, terminal replacement). The satisfaction read here only
        chooses between reusing a terminal root (``CACHE_HIT``) and
        replacing it (``REPLACE_TERMINAL``); an unsatisfied root is then
        forced with no second read. The returned tuple is aligned to
        ``requests``: ``handles[i]`` is the terminal handle for ``requests[i]``.
        Batch table/map callers fan out to N player scopes and must not wait on
        the first before submitting the rest -- that would serialize cross-player
        DAG work.

        The unsatisfied roots' plans open, fill and register inside one
        root-plan block (``OrchestratorObservers.root_plan_block``), so work
        handed to ``run_after_root_plans`` meanwhile runs after every plan
        closes. The satisfied scopes' submits run before it, outside it.

        Every prepare, satisfied or not, runs under a turn-fetch permit
        (``_prepare_permitting_fetch`` for a satisfied scope, the forced
        ``_fill_root_chain`` for an unsatisfied one), so this thread fetches the chain
        turns it waits on; a satisfied scope's chain can still need a fill
        when Backfill re-walks it. Work held until a block exits runs outside
        the permit, so its fetches defer to the lane.

        Raises :class:`NestedBlockingWaitError` before planning when called
        inside a drain or a step of this orchestrator, and
        :class:`NestedRootPlanSubmitError` when this thread has a root-plan
        block of this orchestrator open.
        """
        self._observers.reject_blocking_wait("ensure_scopes")
        self._observers.reject_submit_in_root_plan("ensure_scopes")
        if not requests:
            return ()

        handles_by_index: dict[int, ComputeHandle] = {}
        unsatisfied: list[tuple[int, ComputeRequest]] = []
        for index, request in enumerate(requests):
            bundle = self._require_bundle(request)
            registration = self._compute_registry[request.scope.analytic_id]
            already_satisfied = registration.persistence_policy.is_satisfied(
                bundle.query_context,
                request.scope,
            )
            if already_satisfied:
                handles_by_index[index] = self._submit_resolved(
                    resolve_submission_open(request), prepare=self._prepare_permitting_fetch
                )
            else:
                unsatisfied.append((index, request))

        if unsatisfied:
            resolved_unsatisfied = [
                (index, resolve_submission_open(request)) for index, request in unsatisfied
            ]
            try:
                with self._observers.root_plan_block():
                    handles_by_index |= self._submit_unsatisfied_roots(resolved_unsatisfied)
            finally:
                self._observers.drain_post_lock_callbacks()

        return tuple(
            _wait_ensure_handle(handles_by_index[index], timeout=timeout)
            for index in range(len(requests))
        )

    def _submit_unsatisfied_roots(
        self: ComputeOrchestrator,
        resolved_unsatisfied: Sequence[tuple[int, ResolvedComputeRequest]],
    ) -> dict[int, ComputeHandle]:
        """Open every root plan, then register every root in one lock hold.

        Each root was found unsatisfied before the split, so its walk is
        forced with no second satisfaction read, and its chain is filled under
        a turn-fetch permit. Returns each root's handle by its request index.
        Each registered root schedules its own dispatch pass; the caller
        drains them after the root plans close, even when one raises.
        """
        with ExitStack() as root_plans:
            opened_unsatisfied = [
                (index, resolved, root_plans.enter_context(self._open_root_plan(resolved)))
                for index, resolved in resolved_unsatisfied
            ]
            with self._observers.permit_turn_fetch():
                prepared_unsatisfied = [
                    (index, self._fill_root_chain(resolved, root_plan, force_root=True), root_plan)
                    for index, resolved, root_plan in opened_unsatisfied
                ]
            with self._condition:
                return {
                    index: self._submit_locked(
                        prepared, root_plan, TerminalRootReuse.REPLACE_TERMINAL
                    )
                    for index, prepared, root_plan in prepared_unsatisfied
                }
