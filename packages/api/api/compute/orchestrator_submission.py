"""Submission, singleflight attachment, and DAG planning for ComputeOrchestrator."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass, fields, replace
from enum import Enum
from typing import TYPE_CHECKING

from api.analytics.export_context import AnalyticQueryContext
from api.analytics.export_dependency_walk import export_catalog_closure
from api.analytics.export_turn_fill import (
    fetch_opening_turn_if_required,
    prepare_dependency_chain_turns,
)
from api.compute.dag import PlannedComputeNode, plan_compute_dag
from api.compute.errors import (
    ComputeRequesterEndedError,
    ComputeScopeAbortedError,
    UnresolvedSubmissionOpenError,
)
from api.compute.orchestration_bundle import OrchestrationBundle
from api.compute.orchestrator_background_lane import log_deferred_submit_failure
from api.compute.orchestrator_state import (
    ComputeHandle,
    ComputeNodeRun,
    ComputeRequest,
    PersistDeferral,
    ResolvedComputeRequest,
)
from api.compute.registry import AnalyticComputeRegistration
from api.compute.root_plan import IgnoredRootPlan, PlanAcceptance, RootPlan
from api.compute.running_step import RunningStepDisposition
from api.compute.scope import (
    ComputeScope,
    compute_scope_to_export_scope,
    format_compute_scope_key,
)
from api.compute.submission_open import SubmissionOpen
from api.evidence_losses import EvidenceWatch

if TYPE_CHECKING:
    from api.compute.orchestrator import ComputeOrchestrator


def _concrete_scope_turn(turn: object) -> int | None:
    if isinstance(turn, bool) or not isinstance(turn, int):
        return None
    return turn


def submission_open_turn(request: ComputeRequest) -> int | None:
    """Root turn carried onto every node this submission plans.

    An explicit ``request.submission_open.open_turn`` wins so a resubmitted hop
    keeps the root it was planned under. Otherwise the request scope's turn is
    the root.
    """
    carried = request.submission_open
    if carried is not None and carried.open_turn is not None:
        return carried.open_turn
    return _concrete_scope_turn(request.scope.turn)


def _with_resolved_open(
    request: ComputeRequest,
    submission_open: SubmissionOpen,
) -> ResolvedComputeRequest:
    """Return ``request`` carrying ``submission_open``.

    A request already resolved to that open is returned unchanged.
    """
    if isinstance(request, ResolvedComputeRequest):
        if request.submission_open == submission_open:
            return request
        return replace(request, submission_open=submission_open)
    values = {item.name: getattr(request, item.name) for item in fields(ComputeRequest)}
    values["submission_open"] = submission_open
    return ResolvedComputeRequest(**values)


def resolve_submission_open(request: ComputeRequest) -> ResolvedComputeRequest:
    """Return the request carrying its submission open.

    A request that already carries an open keeps its backfill choice and
    on-walk membership. Otherwise the query context's reader is called once.
    A request with no bundle cannot
    supply that reader and raises ``UnresolvedSubmissionOpenError``. The open
    turn is the explicit root when present, otherwise the scope turn. When
    the request is already resolved to that open, the same object is returned.
    """
    open_turn = submission_open_turn(request)
    carried = request.submission_open
    if carried is not None:
        resolved_open = replace(carried, open_turn=open_turn)
    else:
        bundle = request.resolved_bundle()
        if bundle is None:
            raise UnresolvedSubmissionOpenError(
                "ComputeRequest has no submission open and no orchestration bundle "
                "to read the backfill choice"
            )
        enabled = bundle.query_context.backfill_earlier_turns_enabled()
        resolved_open = SubmissionOpen(open_turn=open_turn, backfill_earlier_turns=enabled)
    return _with_resolved_open(request, resolved_open)


class TerminalRootReuse(Enum):
    """What a fresh submission does with a terminal node already at its root scope.

    ``CACHE_HIT``: a terminal root is reused unless the request is
    ``force_fresh`` (``submit``). ``REPLACE_TERMINAL``: a terminal root is
    replaced, because the caller already found the scope unsatisfied outside
    the lock (``ensure_scopes``).
    """

    CACHE_HIT = "cache_hit"
    REPLACE_TERMINAL = "replace_terminal"


@dataclass(frozen=True)
class RootSubmission:
    """One root to register, and the choices its caller made for it.

    ``reuse`` is what registering does with a terminal node already at the root
    scope. ``is_forced`` says the scope is already known to need work, so its walk
    is forced without reading the root's policy: its caller found it unsatisfied,
    or an earlier attempt's opening-turn fetch deleted its saved result.
    ``permits_fetch`` is set by a caller that waits on the root, so its thread
    may fetch the Planets.nu turns the root's chain fill is missing.
    """

    request: ResolvedComputeRequest
    reuse: TerminalRootReuse
    is_forced: bool
    permits_fetch: bool


@dataclass(frozen=True)
class PlannedRoot:
    """One attempt at a root, planned outside the lock and not yet registered.

    ``planned`` comes from the walk the root's chain fill returned. ``watches``
    started before that walk, so they cover every loss of evidence it read.
    ``must_stay_forced`` says that the next attempt, if this one is out of date,
    walks forced without reading the root's policy.
    """

    request: ResolvedComputeRequest
    planned: tuple[PlannedComputeNode, ...]
    watches: tuple[EvidenceWatch, ...]
    must_stay_forced: bool

    @property
    def has_lost_evidence(self) -> bool:
        """Whether evidence this plan rests on was lost since before its walk."""
        return any(watch.has_losses for watch in self.watches)


@dataclass(frozen=True)
class StaleRoot:
    """The answer for a root whose plan is out of date: nothing changed, so plan it again."""


@dataclass(frozen=True)
class NewNode:
    """A planned node a fresh root registers, with its resolved profile step index."""

    planned: PlannedComputeNode
    profile_step_index: int


@dataclass(frozen=True)
class RootRegistration:
    """Everything a fresh root will change, decided before its root plan accepts the plan.

    Deciding changes no orchestrator state, so a root plan that refuses the
    plan leaves the orchestrator as it was. Applying it cannot fail on the
    plan's contents: entry step indexes are resolved here.
    """

    # The ``force_fresh`` root being replaced; its replace is a lifecycle event.
    superseded_root: ComputeNodeRun | None
    # Every terminal node to replace: the existing root (superseded or an
    # ensure's hollow root), and every terminal node at a planned dependency scope.
    replaced_terminals: tuple[ComputeNodeRun, ...]
    # Nodes to register; includes the root, with no edges, when the plan leaves it out.
    new_nodes: tuple[NewNode, ...]


def _joins_existing(
    existing: ComputeNodeRun,
    request: ResolvedComputeRequest,
    reuse: TerminalRootReuse,
) -> bool:
    """Whether a submission joins the node already at its root scope.

    A live node is always joined. A terminal node is joined only as a cache
    hit: ``reuse`` keeps it and the request is not ``force_fresh``.
    """
    if not existing.is_terminal:
        return True
    return reuse is TerminalRootReuse.CACHE_HIT and not request.force_fresh


def _reuses_completed_result(existing: ComputeNodeRun, request: ResolvedComputeRequest) -> bool:
    """Whether a submission keeps a completed node at its root scope that it would replace.

    ``request.reuses_completed_result`` decides from the node's result wire.
    """
    accepts = request.reuses_completed_result
    return existing.state == "complete" and accepts is not None and accepts(existing.result_wire)


def _is_parked_node(node: ComputeNodeRun | None) -> bool:
    """Whether ``wake_if_parked`` may wake this node."""
    return node is not None and node.state == "parked"


class OrchestratorSubmissionMixin:
    """Plan compute work outside the orchestrator lock, and register, wake and attach under it."""

    def submit(self: ComputeOrchestrator, request: ComputeRequest) -> ComputeHandle:
        """Submit or attach to in-flight work for one compute scope.

        Raises :class:`ComputeRequesterEndedError`, planning nothing, when
        ``request.requester`` is set and that execution is no longer live.

        Submission registers work and schedules a dispatch pass; the
        post-lock queue is drained in a ``finally``, so that pass runs before
        this returns or raises, unless another thread's drain ran it first.
        A raise inside the pass is logged by the drain and does not reach the
        caller. A root plan that raises as it closes still leaves its
        registered work dispatched.

        The root's walk is forced unless its policy is satisfied
        (:meth:`_prepare_root`). A plan that is out of date when it reaches the
        lock registers nothing and is made again (:meth:`_register_roots`).

        Each root plan, from its open through the chain fill and
        ``accept_plan`` to its close, runs inside one root-plan block
        (``OrchestratorObservers.root_plan_block``), so work handed to
        ``run_after_root_plans`` meanwhile runs after the last one closes.

        Raises :class:`NestedRootPlanSubmitError`, planning nothing, when this
        thread already has a root-plan block of this orchestrator open.

        Raises :class:`ChainFillDeferredError`, registering nothing, when the
        chain fill must fetch Planets.nu turns on a thread that may not
        (``run_in_background_lane`` states where one may). A non-waiting
        caller submits through ``run_deferring_turn_fetch``.
        """
        self._observers.reject_submit_in_root_plan("submit")
        (handle,) = self._register_roots(
            (
                RootSubmission(
                    resolve_submission_open(request),
                    reuse=TerminalRootReuse.CACHE_HIT,
                    is_forced=False,
                    permits_fetch=False,
                ),
            )
        )
        return handle

    def _register_roots(
        self: ComputeOrchestrator,
        submissions: Sequence[RootSubmission],
    ) -> tuple[ComputeHandle, ...]:
        """Plan and register every root of ``submissions``; return their handles in order.

        The caller has already rejected a submission inside an open root plan.
        A root whose plan was out of date stays pending, and the whole attempt
        (:meth:`_attempt_roots`) is repeated for it: a mark that covers earlier
        turns can need turns the first fill never looked for. There is no attempt
        limit, because a root stays pending only when evidence it uses was lost
        or its mark moved.

        One root-plan block covers every attempt. Each accepted root schedules
        its own dispatch pass, drained once after that block, even when a root
        plan raises or a later attempt does.
        """
        handles: dict[int, ComputeHandle] = {}
        pending = dict(enumerate(submissions))
        try:
            with self._observers.root_plan_block():
                while pending:
                    attempt_handles, pending = self._attempt_roots(pending)
                    handles.update(attempt_handles)
        finally:
            self._observers.drain_post_lock_callbacks()
        return tuple(handles[index] for index in range(len(submissions)))

    def _attempt_roots(
        self: ComputeOrchestrator,
        pending: Mapping[int, RootSubmission],
    ) -> tuple[dict[int, ComputeHandle], dict[int, RootSubmission]]:
        """Plan every pending root once, then register or join each whose plan is current.

        Plans the roots in turn, outside the lock (:meth:`_plan_root`), then
        registers or joins them in one lock hold (:meth:`_submit_locked`), and
        then closes their root plans. Returns, under the keys of ``pending``, the
        handles, and the submissions to repeat because their plan was out of date.
        """
        handles: dict[int, ComputeHandle] = {}
        to_repeat: dict[int, RootSubmission] = {}
        with ExitStack() as root_plans:
            attempts = [
                (index, submission, *self._plan_root(submission, root_plans))
                for index, submission in pending.items()
            ]
            with self._condition:
                for index, submission, planned_root, root_plan in attempts:
                    match self._submit_locked(planned_root, root_plan, submission.reuse):
                        case ComputeHandle() as handle:
                            handles[index] = handle
                        case StaleRoot():
                            self._metrics.stale_plans += 1
                            to_repeat[index] = replace(
                                submission, is_forced=planned_root.must_stay_forced
                            )
        return handles, to_repeat

    def wake_if_parked(
        self: ComputeOrchestrator,
        request: ComputeRequest,
    ) -> ComputeHandle | None:
        """Atomically wake a soft-parked scope, or no-op for every other state.

        A scope that is not parked returns before the backfill record is read.
        The wake re-checks that state under the same lock hold as the mutation.
        A wake attaches to the parked node, so it never registers a root plan.
        The attach schedules a dispatch pass, drained before this returns.

        Raises :class:`NestedRootPlanSubmitError` when this thread has a
        root-plan block of this orchestrator open.
        """
        if not request.force_fresh:
            raise ValueError("wake_if_parked requires force_fresh=True")
        self._observers.reject_submit_in_root_plan("wake_if_parked")
        with self._condition:
            if not _is_parked_node(self._nodes.get(request.scope)):
                return None
        resolved = resolve_submission_open(request)
        try:
            with self._condition:
                parked = self._nodes.get(resolved.scope)
                if parked is None or not _is_parked_node(parked):
                    return None
                return self._attach_locked(parked, resolved)
        finally:
            self._observers.drain_post_lock_callbacks()

    def _plan_root(
        self: ComputeOrchestrator,
        submission: RootSubmission,
        root_plans: ExitStack,
    ) -> tuple[PlannedRoot, RootPlan]:
        """Plan one root outside the lock, leaving its root plan open in ``root_plans``.

        The root's evidence watches start first, so a loss that lands while the
        root plan opens or the walk reads counts. A request with no bundle has
        nothing to plan with: it can only join a node, which
        :meth:`_submit_locked` decides.
        """
        request = submission.request
        bundle = request.resolved_bundle()
        if bundle is None:
            unplanned = PlannedRoot(
                request, planned=(), watches=(), must_stay_forced=submission.is_forced
            )
            return unplanned, IgnoredRootPlan(request.submission_open)
        ctx = bundle.query_context
        watches = self._watch_evidence(ctx, request.scope)
        registration = self._compute_registry[request.scope.analytic_id]
        root_plan = root_plans.enter_context(
            registration.open_root_plan(request.scope, request.submission_open, ctx)
        )
        return self._prepare_root(submission, root_plan, ctx, watches), root_plan

    def _watch_evidence(
        self: ComputeOrchestrator,
        ctx: AnalyticQueryContext,
        root_scope: ComputeScope,
    ) -> tuple[EvidenceWatch, ...]:
        """Watch the saved evidence each analytic the root can reach supplies to its plan."""
        return tuple(
            registration.persistence_policy.watch_evidence(ctx, root_scope)
            for analytic_id in export_catalog_closure(ctx.export_registry, root_scope.analytic_id)
            if (registration := self._compute_registry.get(analytic_id)) is not None
        )

    def _prepare_root(
        self: ComputeOrchestrator,
        submission: RootSubmission,
        root_plan: RootPlan,
        ctx: AnalyticQueryContext,
        watches: tuple[EvidenceWatch, ...],
    ) -> PlannedRoot:
        """Choose whether the root's walk is forced, fill its chain turns, and plan from its walk.

        Runs while ``root_plan`` is open and outside the orchestrator lock, and
        returns the request with the plan's submission open. The walk is forced
        when ``submission.is_forced``, when the opening-turn fetch stored turn 1,
        when the request names an entry step (none of these reads satisfaction),
        or when the root's ``PersistencePolicy``, read here inside the open root
        plan, is not satisfied.

        The best-effort opening-turn fetch runs first, whatever the walk would
        return (``fetch_opening_turn_if_required``); when it stores turn 1 the
        turn write has deleted the root's ledgers, so the walk is forced, now and
        in any later attempt. A chain fill that must fetch on a
        thread that may not raises ``ChainFillDeferredError``
        (``require_turn_fetch_permit``). ``submission.permits_fetch`` permits this
        thread for the prepare only, so work the root-plan block holds until it
        exits still defers its fetches to the lane.
        """
        request = replace(submission.request, submission_open=root_plan.submission_open)
        analytic_id = request.scope.analytic_id
        export_scope = compute_scope_to_export_scope(request.scope)
        policy = self._compute_registry[analytic_id].persistence_policy
        fetch_permit = (
            self._observers.permit_turn_fetch() if submission.permits_fetch else nullcontext()
        )
        with fetch_permit:
            must_stay_forced = (
                fetch_opening_turn_if_required(ctx, analytic_id, export_scope, self)
                or submission.is_forced
            )
            force_root = (
                must_stay_forced
                or request.step_kind is not None
                or not policy.is_satisfied(ctx, request.scope)
            )
            walk = prepare_dependency_chain_turns(
                ctx,
                analytic_id,
                export_scope,
                force_root=force_root,
                backfill_earlier_turns=request.submission_open.backfill_earlier_turns,
                before_fetch=self._observers.require_turn_fetch_permit,
            )
        return PlannedRoot(
            request,
            planned=plan_compute_dag(walk, compute_registry=self._compute_registry),
            watches=watches,
            must_stay_forced=must_stay_forced,
        )

    def _submit_locked(
        self: ComputeOrchestrator,
        planned_root: PlannedRoot,
        root_plan: RootPlan,
        reuse: TerminalRootReuse,
    ) -> ComputeHandle | StaleRoot:
        """Register or join one planned root under the orchestrator lock.

        Everything here is answered from memory: the request carries its
        submission open, and the plan was made outside the lock. A live node at
        the scope is joined, and so is a terminal one that ``reuse`` keeps
        (:meth:`_attach_locked`). A completed node whose result the request's
        ``reuses_completed_result`` accepts is joined as a cache hit, without the
        request's ``force_fresh``. A join rests on no plan, so it is decided
        before the plan is checked.

        Otherwise a plan that rests on evidence lost since before its walk gives
        ``StaleRoot``. A current one is decided
        (:meth:`_decide_root_registration`), offered to ``root_plan.accept_plan``,
        and only then applied. A root plan that answers ``STALE`` gives
        ``StaleRoot``, and one that raises refuses the submission; nothing changes
        in either case. Submission marks nothing ``running``: it schedules a
        dispatch pass on the post-lock queue, which the caller drains after
        releasing the lock.

        A request whose ``requester`` execution is no longer live raises
        :class:`ComputeRequesterEndedError` before anything changes. The check
        runs in this hold, so an abort that lands while the submit planned
        outside the lock still refuses it.
        """
        request = planned_root.request
        existing = self._nodes.get(request.scope)
        if existing is not None and _joins_existing(existing, request, reuse):
            return self._attach_locked(existing, request)
        if existing is not None and _reuses_completed_result(existing, request):
            return self._attach_locked(existing, replace(request, force_fresh=False))
        self._refuse_ended_requester(request)
        bundle = self._require_bundle(request)
        if planned_root.has_lost_evidence:
            return StaleRoot()
        registration = self._decide_root_registration(planned_root, existing)
        match root_plan.accept_plan(planned_root.planned):
            case PlanAcceptance.ACCEPTED:
                return self._apply_root_registration(request, bundle, registration)
            case PlanAcceptance.STALE:
                return StaleRoot()
            case answer:
                raise TypeError(f"accept_plan must return a PlanAcceptance, got {answer!r}")

    def _decide_root_registration(
        self: ComputeOrchestrator,
        planned_root: PlannedRoot,
        existing_root: ComputeNodeRun | None,
    ) -> RootRegistration:
        """Decide what a fresh root's plan replaces and registers.

        Changes no orchestrator state. Caller holds the orchestrator lock.
        ``existing_root`` is the terminal node at the root scope, if any; the
        caller has decided to replace it. A planned dependency scope with a
        terminal node (``complete`` or ``failed``) gets a fresh node; one with a
        non-terminal node is joined. Satisfaction is not read here: the walk
        plans a dependency only when its durable result needs work or, on a
        Backfill re-walk, when its own dependencies do. Either way the terminal
        node there holds a stale result or none, or the fresh node completes
        from durable storage without running: its dispatch decides
        satisfaction (``_maybe_short_circuit_satisfied``) after its
        dependencies finish.

        A root the plan leaves out is registered with no dependency edges at
        the request's step, but is not offered to the root plan; its dispatch
        decides it like any node's, short-circuiting it when satisfied unless
        it is ``runs_when_satisfied``.
        """
        request = planned_root.request
        root_scope = request.scope
        replaced_terminals: list[ComputeNodeRun] = []
        new_nodes: list[NewNode] = []
        registered = planned_root.planned
        if all(planned.scope != root_scope for planned in registered):
            registered += (
                PlannedComputeNode(
                    root_scope, compute_scope_to_export_scope(root_scope), dependency_scopes=()
                ),
            )
        for planned in registered:
            registration = self._compute_registry[planned.scope.analytic_id]
            is_root = planned.scope == root_scope
            existing = None if is_root else self._nodes.get(planned.scope)
            if existing is not None:
                if not existing.is_terminal:
                    continue
                replaced_terminals.append(existing)
            entry_step_kind = request.step_kind if is_root else None
            new_nodes.append(
                NewNode(planned, self._resolve_profile_step_index(registration, entry_step_kind))
            )
        if existing_root is not None:
            replaced_terminals.append(existing_root)
        return RootRegistration(
            superseded_root=existing_root if request.force_fresh else None,
            replaced_terminals=tuple(replaced_terminals),
            new_nodes=tuple(new_nodes),
        )

    def _apply_root_registration(
        self: ComputeOrchestrator,
        request: ResolvedComputeRequest,
        bundle: OrchestrationBundle,
        registration: RootRegistration,
    ) -> ComputeHandle:
        """Apply a decided fresh root, after its root plan accepted it. Caller holds the lock.

        Emits ``force_fresh_replace`` for a superseded root, then schedules the
        dispatch pass, so the replace precedes the replacing execution's events.
        Then replaces terminals, registers the new nodes, the root among them,
        refreshes readiness across the DAG and raises the root's standing band
        and ``runs_when_satisfied``.
        """
        if registration.superseded_root is not None:
            self._emit_force_fresh_lifecycle(
                kind="force_fresh_replace",
                node=registration.superseded_root,
                request=request,
            )
        self._observers.schedule_post_lock(self.dispatch_ready_work)
        submission_open = request.submission_open
        for terminal in registration.replaced_terminals:
            self._replace_terminal_node(terminal)
        for new_node in registration.new_nodes:
            self._nodes[new_node.planned.scope] = ComputeNodeRun(
                scope=new_node.planned.scope,
                dependency_scopes=new_node.planned.dependency_scopes,
                profile_step_index=new_node.profile_step_index,
                execution_generation=self._allocate_execution_generation(),
                bundle=bundle,
                submission_open=submission_open,
            )
        for node in self._nodes.values():
            self._refresh_node_readiness(node)
        root = self._nodes[request.scope]
        # The request raises only its own scope's standing band and
        # ``runs_when_satisfied``. Its dependencies take their band from it
        # through the pass derivation, and do not inherit the flag.
        root.raise_standing_band(request.priority_band)
        root.raise_runs_when_satisfied(request.runs_when_satisfied)
        return ComputeHandle(scope=request.scope, _node=root, _observers=self._observers)

    def _attach_locked(
        self: ComputeOrchestrator,
        existing: ComputeNodeRun,
        request: ResolvedComputeRequest,
    ) -> ComputeHandle:
        """Join ``existing`` for ``request``, and schedule a dispatch pass.

        Caller holds the orchestrator lock. Refuses an ended requester first.
        A ``force_fresh`` join emits ``force_fresh_attach`` before the pass is
        scheduled, so the event precedes the joined execution's step events.
        A ``force_fresh`` join then resolves readiness once: a parked node
        wakes; a waiting or ready node is refreshed, since its dependencies may
        have settled without reaching it (e.g. evidence-close ``force_fresh``
        after scores completed); a running node is left alone. The request
        raises only the joined scope's standing band and ``runs_when_satisfied``.
        """
        self._refuse_ended_requester(request)
        if request.force_fresh:
            self._emit_force_fresh_lifecycle(
                kind="force_fresh_attach",
                node=existing,
                request=request,
            )
        self._observers.schedule_post_lock(self.dispatch_ready_work)
        if request.force_fresh:
            if existing.state == "parked":
                self._wake_parked_node(existing)
            else:
                self._refresh_node_readiness(existing)
            if existing.state == "waiting_deps":
                self._schedule_recreate_aborted_dependencies(existing)
        handle = self._attach_to_existing(existing, request)
        existing.raise_standing_band(request.priority_band)
        existing.raise_runs_when_satisfied(request.runs_when_satisfied)
        return handle

    def _refuse_ended_requester(
        self: ComputeOrchestrator,
        request: ComputeRequest,
    ) -> None:
        """Raise when ``request`` belongs to a node execution that is no longer live.

        Caller holds the orchestrator lock. A request with no requester passes.
        A refusal records a ``dependency_submit_refused`` lifecycle event on the
        requester's execution, naming the refused dependency scope.
        """
        requester = request.requester
        if requester is None:
            return
        generation = requester.execution_generation
        node = self._nodes.get(requester.scope)
        if node is not None and node.is_live_execution(generation):
            return
        self._observers.notify_lifecycle(
            "dependency_submit_refused",
            requester.scope,
            execution_generation=generation,
            node=node if node is not None and node.execution_generation == generation else None,
            detail={
                "reason": "requester_ended",
                "relatedScopeKey": format_compute_scope_key(request.scope),
                "dependencyStepKind": request.step_kind,
                "forceFresh": request.force_fresh,
            },
        )
        raise ComputeRequesterEndedError(requester)

    def _submit_dependencies(
        self: ComputeOrchestrator,
        requests: Sequence[ComputeRequest],
        *,
        on_deferred_failure: Callable[[ComputeRequest, Exception], None],
    ) -> None:
        """Submit, in order, the dependency submits one node execution queued post-lock.

        Every request names that execution as its ``requester``. Once one is
        refused because the execution ended, the rest would be refused too, so
        they are not submitted. A refusal is the requester's end, not a failure,
        and is the one ``ComputeRequesterEndedError`` handling for every
        dependency submit.

        The submits run from a cursor through ``run_deferring_turn_fetch``.
        When one's chain fill may not fetch here, the lane resumes at that
        request, so none before it is submitted twice; a refusal there stops
        the rest as it does here. A failure on the lane goes to
        ``on_deferred_failure`` with the request whose submit raised. Any
        other error here propagates to the caller.
        """
        cursor = 0

        def submit_from_cursor() -> None:
            nonlocal cursor
            try:
                while cursor < len(requests):
                    self.submit(requests[cursor])
                    cursor += 1
            except ComputeRequesterEndedError:
                return

        def report_failed_request(error: Exception) -> None:
            on_deferred_failure(requests[cursor], error)

        self.run_deferring_turn_fetch(submit_from_cursor, on_deferred_failure=report_failed_request)

    def _submit_recovery_dependency(
        self: ComputeOrchestrator,
        node: ComputeNodeRun,
        generation: int,
        deferral: PersistDeferral,
        request: ComputeRequest,
    ) -> None:
        """Submit ``node``'s persist-deferred recovery ``request``, queued post-lock.

        ``generation`` is the execution that demoted ``node`` and ``deferral``
        the ``last_persist_deferral`` it recorded. A submit that registers needs
        nothing more: the replacement makes the marker inert. A refusal is
        handled as for every dependency submit (:meth:`_submit_dependencies`).
        Any other error settles ``node`` by
        :meth:`_settle_failed_recovery_submit` and is re-raised, so the
        post-lock drain logs it and then runs the cascade the settle queued. A
        submit deferred to the lane settles the same way there, then logs and
        drains, since a top-level lane item runs inside no drain.
        """

        def settle_log_and_drain(failed_request: ComputeRequest, error: Exception) -> None:
            self._settle_failed_recovery_submit(node, generation, deferral, error)
            log_deferred_submit_failure(failed_request, error)
            self._observers.drain_post_lock_callbacks()

        try:
            self._submit_dependencies((request,), on_deferred_failure=settle_log_and_drain)
        except Exception as error:
            self._settle_failed_recovery_submit(node, generation, deferral, error)
            raise

    def _settle_failed_recovery_submit(
        self: ComputeOrchestrator,
        node: ComputeNodeRun,
        generation: int,
        deferral: PersistDeferral,
        error: BaseException,
    ) -> None:
        """Fail ``node`` with ``error`` when its raised recovery submit registered no replacement.

        Takes the orchestrator lock. The DAG decides, not where ``error`` came
        from, since a submit can raise after it registered. ``node`` fails only
        while it is still the scope's node, live as ``generation``, in
        ``waiting_deps`` with ``deferral`` still its last deferral, and the
        deferral's dependency scope holds no node its readiness counts
        (:meth:`_readiness_dependency`): none at all, or still the superseded
        execution. Otherwise ``node`` is left alone: it settles
        on the replacement or on the live dependency it waits on, or it has
        moved on. A failed node's marker is never read again, so it needs no
        clear. ``_fail_node`` releases the node's waiters with ``error``,
        and queues, for the caller's drain, its outcome and the cascade of
        ``error`` to waiting dependents.
        """
        with self._condition:
            if (
                self._nodes.get(node.scope) is node
                and node.is_live_execution(generation)
                and node.state == "waiting_deps"
                and node.last_persist_deferral is deferral
                and self._readiness_dependency(node, deferral.dependency_scope) is None
            ):
                self._fail_node(node, error)

    def _require_bundle(
        self: ComputeOrchestrator,
        request: ComputeRequest,
    ) -> OrchestrationBundle:
        bundle = request.resolved_bundle()
        if bundle is None:
            raise ValueError("ComputeRequest requires bundle= or ctx= for new work")
        return bundle

    def _schedule_recreate_aborted_dependencies(
        self: ComputeOrchestrator,
        node: ComputeNodeRun,
    ) -> None:
        """Replace abort-failed deps reachable through ``waiting_deps`` waiters.

        Abort does not cascade-fail dependents (fleet waiting on cancelled scores).
        A ``force_fresh`` attach of a ``waiting_deps`` waiter walks the
        ``waiting_deps`` chain and recreates abort-failed dependencies so a
        later-turn fleet attach can restart aborted prior-turn scores.
        Do not recreate on abort itself -- that would fight an in-flight cancel.
        A recreated dependency takes its band from the waiting dependents.
        Dependencies are read through :meth:`_readiness_dependency`, so one a
        waiter superseded is left to that waiter's own recovery submit.
        Caller holds the orchestrator lock; submits run after release, with
        ``node``'s execution as their requester, so none is planned once that
        execution has ended.
        """
        to_recreate: dict[ComputeScope, tuple[OrchestrationBundle, SubmissionOpen]] = {}
        seen: set[ComputeScope] = set()
        stack = [node]
        while stack:
            current = stack.pop()
            if current.scope in seen:
                continue
            seen.add(current.scope)
            for dependency_scope in current.dependency_scopes:
                dependency = self._readiness_dependency(current, dependency_scope)
                if dependency is None:
                    continue
                if dependency.state == "failed" and isinstance(
                    dependency.error, ComputeScopeAbortedError
                ):
                    if dependency_scope in to_recreate:
                        continue
                    bundle = dependency.bundle if dependency.bundle is not None else node.bundle
                    if bundle is None:
                        continue
                    to_recreate[dependency_scope] = (bundle, dependency.submission_open)
                elif dependency.state == "waiting_deps":
                    stack.append(dependency)
        if not to_recreate:
            return

        requester = node.execution_ref
        recreate_requests = tuple(
            ComputeRequest(
                scope=scope,
                force_fresh=True,
                bundle=bundle,
                submission_open=submission_open,
                requester=requester,
            )
            for scope, (bundle, submission_open) in to_recreate.items()
        )
        self._observers.schedule_post_lock(
            lambda: self._submit_dependencies(
                recreate_requests, on_deferred_failure=log_deferred_submit_failure
            )
        )

    def _attach_to_existing(
        self: ComputeOrchestrator,
        node: ComputeNodeRun,
        request: ResolvedComputeRequest,
    ) -> ComputeHandle:
        if node.is_terminal:
            return ComputeHandle(
                scope=node.scope,
                _node=node,
                _observers=self._observers,
            )
        self._adopt_rooted_open_turn(node, request)
        # A root attach needs the node again; a planned join instead adds the
        # dependent edge the start-or-requeue gate derives "needed" from.
        node.running_step = RunningStepDisposition.CONTINUE
        handle = ComputeHandle(
            scope=node.scope,
            _node=node,
            is_waiter=True,
            _observers=self._observers,
        )
        node.waiters.append(handle)
        return handle

    def _adopt_rooted_open_turn(
        self: ComputeOrchestrator,
        node: ComputeNodeRun,
        request: ResolvedComputeRequest,
    ) -> None:
        """A submission that roots at this scope owns the node's open turn.

        Joining any other in-flight node leaves the open it was planned with.
        The backfill choice the node started with stays with it. The open turn
        is the one already resolved onto this submission.
        """
        open_turn = request.submission_open.open_turn
        if open_turn is None or node.scope.turn != open_turn:
            return
        if node.submission_open.open_turn == open_turn:
            return
        node.submission_open = replace(node.submission_open, open_turn=open_turn)

    def _replace_terminal_node(self: ComputeOrchestrator, node: ComputeNodeRun) -> None:
        if not node.is_terminal:
            raise RuntimeError(f"cannot replace non-terminal node in state {node.state!r}")
        self._dequeue_ready(node.scope)
        node.waiters.clear()
        self._nodes.pop(node.scope, None)

    def _allocate_execution_generation(self: ComputeOrchestrator) -> int:
        generation = self._next_execution_generation
        self._next_execution_generation += 1
        return generation

    def _resolve_profile_step_index(
        self: ComputeOrchestrator,
        registration: AnalyticComputeRegistration,
        entry_step_kind: str | None,
    ) -> int:
        if entry_step_kind is None:
            return 0
        profile = registration.compute_profile
        if not profile.has_step_kind(entry_step_kind):
            raise ValueError(
                f"unknown entry step_kind {entry_step_kind!r} "
                f"for analytic {registration.analytic_id!r}"
            )
        return profile.step_kinds.index(entry_step_kind)
