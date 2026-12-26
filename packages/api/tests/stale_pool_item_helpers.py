"""A worker-less pool, and an orchestrator whose one step names its dispatching execution.

The step calls a test action while it runs, so a test can end or replace the
execution between the step's start and its finish.
"""

from __future__ import annotations

from collections.abc import Callable

from api.analytics.registration import TurnAnalyticRegistration
from api.compute import (
    AnalyticComputeProfile,
    ComputeOrchestrator,
    ComputeRequest,
    ComputeScope,
    ComputeStepSpec,
    ComputeWorkerPool,
    PoolWorkItem,
    build_compute_registry,
)
from api.compute.errors import ComputeScopeAbortedError
from api.compute.orchestrator_observers import STEP_ITEM_IGNORED_KINDS

from tests.compute_lifecycle_records import record_lifecycle
from tests.compute_orchestrator_fixtures import (
    StubPersistencePolicy,
)
from tests.fixtures.export_framework.fixture_catalog import make_fixture_catalog
from tests.fixtures.export_framework.harness import make_fixture_query_context
from tests.test_compute_pools import (
    _ANALYTIC_ID,
    _POOL_EXPORT_REGISTRY,
    _ROW_SCOPE_KEY,
    _catalog_entry,
    _scope_for_player,
)

# What a test does while a step runs; its return value is ignored.
DuringRun = Callable[[], object]


def do_nothing() -> None:
    """The ``DuringRun`` action of a step no test interferes with."""


def generation_echo_registration(
    thread_runs: list[int],
    *,
    during_run: DuringRun = do_nothing,
) -> TurnAnalyticRegistration:
    """One-step registration whose wire and result name the dispatching execution.

    Each run records its execution in ``thread_runs``, then calls ``during_run``
    before it returns. An error ``during_run`` raises is the step's error.
    """

    def run_materialize(job: dict[str, int]) -> dict[str, int]:
        thread_runs.append(job["generation"])
        during_run()
        return job

    return TurnAnalyticRegistration(
        catalog_entry=_catalog_entry(),
        compute=lambda _ctx: {"analyticId": _ANALYTIC_ID},
        export_catalog=make_fixture_catalog(_ANALYTIC_ID),
        scope_key_spec=_ROW_SCOPE_KEY,
        compute_profile=AnalyticComputeProfile(
            steps=(ComputeStepSpec(step_kind="materialize", backend="thread"),),
        ),
        persistence_policy=StubPersistencePolicy(),
        build_step_job_wires=(
            (
                "materialize",
                lambda _scope, *, execution_generation, **_kwargs: {
                    "generation": execution_generation
                },
            ),
        ),
        run_steps=(("materialize", run_materialize),),
    )


class StaleItemHarness:
    """A worker-less pool, one orchestrator on it, and the pool's finish and ignore records."""

    def __init__(self, sample_turn) -> None:
        self.thread_runs: list[int] = []
        self._during_run: DuringRun = do_nothing
        self.pool = ComputeWorkerPool(worker_count=0)
        self.orchestrator = ComputeOrchestrator(
            compute_registry=build_compute_registry(
                (
                    generation_echo_registration(
                        self.thread_runs, during_run=lambda: self._during_run()
                    ),
                )
            ),
            worker_pool=self.pool,
        )
        self.ctx = make_fixture_query_context(sample_turn, registry=_POOL_EXPORT_REGISTRY)
        self.scope: ComputeScope = _scope_for_player(
            sample_turn, next(row.ownerid for row in sample_turn.scores)
        )
        self.finished_items: list[PoolWorkItem] = []
        self.pool.set_on_item_finished(self.finished_items.append)
        self.ignored = record_lifecycle(self.orchestrator, STEP_ITEM_IGNORED_KINDS)

    def submit(self, *, force_fresh: bool = False) -> int:
        """Submit the scope and return the generation of the execution now running."""
        self.orchestrator.submit(
            ComputeRequest(ctx=self.ctx, scope=self.scope, force_fresh=force_fresh)
        )
        node = self.orchestrator.nodes[self.scope]
        assert node.state == "running"
        return node.execution_generation

    def abort_and_replace(self) -> int:
        """Abort the running execution and return its ``force_fresh`` replacement's generation."""
        assert self.orchestrator.abort_scope(self.scope, ComputeScopeAbortedError("cancelled"))
        return self.submit(force_fresh=True)

    def run_next_item(self, *, during_run: DuringRun = do_nothing) -> None:
        """Pick the next queued item and run it as a pool worker would.

        ``during_run`` is called from inside the step, if the step runs.
        """
        picked = self.pool.take_next_item_for_tests()
        assert picked is not None
        self._during_run = during_run
        self.pool._execute_item(picked)

    def node_outcome(self) -> tuple[str, object]:
        node = self.orchestrator.nodes[self.scope]
        return node.state, node.result_wire
