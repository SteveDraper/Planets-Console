"""Orchestration-plane ensure: satisfied short-circuit or submit+wait."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from api.compute.constants import ENSURE_WAIT_TIMEOUT_SEC
from api.compute.orchestrator_state import ComputeHandle, ComputeRequest
from api.compute.orchestrator_submission import (
    RootSubmission,
    TerminalRootReuse,
    resolve_submission_open,
)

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
        dispatch's satisfaction short-circuit). The one exception is a scope
        whose node is ``runs_when_satisfied``: its handle is returned at once,
        live or failed, because the saved result already holds and the caller
        reads that.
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
        ``requests``: ``handles[i]`` is the handle for ``requests[i]``. It is
        terminal, except that a satisfied scope whose node is
        ``runs_when_satisfied`` gives that node's handle without waiting for it
        or raising its failure.
        Batch table/map callers fan out to N player scopes and must not wait on
        the first before submitting the rest -- that would serialize cross-player
        DAG work.

        Every root registers through ``_register_roots``, as ``submit`` does.
        Each satisfied scope registers on its own first; the unsatisfied roots
        then register as one batch, each planned in turn and all their root plans
        open together until one lock hold registers them. A root whose plan was
        out of date there is planned again, alone. The whole batch runs inside one
        root-plan block (``OrchestratorObservers.root_plan_block``), so work
        handed to ``run_after_root_plans`` meanwhile runs after every plan
        closes.

        Every root, satisfied or not, is prepared under a turn-fetch permit
        (``RootSubmission.permits_fetch``), so this thread fetches the chain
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
        satisfied_indexes: set[int] = set()
        unsatisfied: list[tuple[int, ComputeRequest]] = []
        for index, request in enumerate(requests):
            bundle = self._require_bundle(request)
            registration = self._compute_registry[request.scope.analytic_id]
            already_satisfied = registration.persistence_policy.is_satisfied(
                bundle.query_context,
                request.scope,
            )
            if already_satisfied:
                satisfied_indexes.add(index)
                (handles_by_index[index],) = self._register_roots(
                    (
                        RootSubmission(
                            resolve_submission_open(request),
                            reuse=TerminalRootReuse.CACHE_HIT,
                            is_forced=False,
                            permits_fetch=True,
                        ),
                    )
                )
            else:
                unsatisfied.append((index, request))

        if unsatisfied:
            handles = self._register_roots(
                [
                    RootSubmission(
                        resolve_submission_open(request),
                        reuse=TerminalRootReuse.REPLACE_TERMINAL,
                        is_forced=True,
                        permits_fetch=True,
                    )
                    for _, request in unsatisfied
                ]
            )
            for (index, _), handle in zip(unsatisfied, handles, strict=True):
                handles_by_index[index] = handle

        for index, handle in sorted(handles_by_index.items()):
            if index in satisfied_indexes and self._runs_past_saved_result(handle):
                continue
            _wait_ensure_handle(handle, timeout=timeout)
        return tuple(handles_by_index[index] for index in range(len(requests)))

    def _runs_past_saved_result(self: ComputeOrchestrator, handle: ComputeHandle) -> bool:
        """Whether ``handle``'s node runs although its scope has a saved result."""
        with self._condition:
            return handle._node.runs_when_satisfied
