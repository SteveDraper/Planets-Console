"""A submission plans outside the orchestrator lock, and plans again when its plan is out of date.

The registration hold reads nothing: no storage and no turn. It compares, from
memory, whether evidence the plan rests on was lost since before the walk. A
stale root registers nothing and is planned again. The cases that turn on the
evidence mark an on-walk root plan leaves are in ``test_on_walk_plan.py``.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from dataclasses import dataclass, field, replace

import pytest
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.homeworld_locator.assertions import upsert_location_assertion
from api.analytics.homeworld_locator.constants import ANALYTIC_ID as HOMEWORLD_ANALYTIC_ID
from api.analytics.homeworld_locator.persistence import HomeworldLocatorPersistenceService
from api.analytics.military_score_inference.host_turn_targets import HostTurnFunctionalTarget
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute import ComputeOrchestrator, ComputeRequest, build_compute_registry
from api.compute.errors import ComputeWaitTimeoutError
from api.compute.scope import WILDCARD, ComputeScope
from api.compute.submission_open import SubmissionOpen
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.storage.memory_asset import MemoryAssetBackend
from api_test_support.export_chain_test_fixtures import (
    enable_backfill_earlier_turns,
    export_chain_query_context,
)

from tests.compute_dag_test_helpers import no_change, run_after_plans
from tests.compute_orchestrator_fixtures import (
    ArmableRootPlanHook,
    LossWatchingPolicy,
    inline_compute_registration,
    make_compute_scope,
    make_export_scope,
)
from tests.fixtures.export_framework.diamond_exports import SHARED_ID
from tests.fixtures.export_framework.harness import (
    DIAMOND_FIXTURE_EXPORT_REGISTRY,
    make_fixture_query_context,
)
from tests.fleet_exports_helpers import host_turn_at
from tests.off_mode_catch_up_helpers import context_at_turn, write_evidence_mark
from tests.on_walk_helpers import (
    fleet_persistence,
    held_pool_orchestrator,
    shell_scope,
    store_final_ledger,
    store_scoreboard_row,
    submit_shell,
)
from tests.production_dag_harness import (
    STREAM_TURN,
    WAIT_SECONDS,
    ProductionDag,
    build_production_dag,
)
from tests.scores_exports_helpers import first_player_id, inference_target_player_id
from tests.turn_stored_harness_helpers import GAME_ID, PERSPECTIVE

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")


@pytest.fixture
def running_dag(sample_turn, monkeypatch) -> Iterator[ProductionDag]:
    """The production analytics over one storage."""
    yield from build_production_dag(sample_turn, monkeypatch)


def _hold_dispatch(dag: ProductionDag) -> None:
    dag.orchestrator.observers.register_dispatch_gate(lambda _node: False)


@pytest.fixture
def dag(running_dag) -> ProductionDag:
    """The production analytics over one storage, with every node held at dispatch."""
    _hold_dispatch(running_dag)
    return running_dag


def _root_scope(
    dag: ProductionDag,
    analytic_id: str,
    turn: int = STREAM_TURN,
    *,
    player_id: int | None = None,
) -> ComputeScope:
    row_player_id = dag.player_id if player_id is None else player_id
    return ComputeScope(
        analytic_id=analytic_id,
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        turn=turn,
        player_id=WILDCARD if analytic_id == HOMEWORLD_ANALYTIC_ID else row_player_id,
    )


def _root_request(
    dag: ProductionDag,
    analytic_id: str,
    turn: int = STREAM_TURN,
    *,
    player_id: int | None = None,
) -> ComputeRequest:
    return ComputeRequest(
        ctx=dag.game.query_context(turn),
        scope=_root_scope(dag, analytic_id, turn, player_id=player_id),
    )


def _submit(orchestrator: ComputeOrchestrator, request: ComputeRequest) -> None:
    orchestrator.submit(request)


def _ensure(orchestrator: ComputeOrchestrator, request: ComputeRequest) -> None:
    """Ensure a root whose nodes are held, so the wait that follows registration times out."""
    with pytest.raises(ComputeWaitTimeoutError):
        orchestrator.ensure_scopes((request,), timeout=0)


EnterCompute = Callable[[ComputeOrchestrator, ComputeRequest], None]


# --- nothing is read in the registration hold ---


@dataclass
class _RegistrationReads:
    """What each registration hold read, and how many roots it registered or joined."""

    registrations: int = 0
    reads: list[tuple[str, object]] = field(default_factory=list)


def _record_registration_reads(
    monkeypatch, dag: ProductionDag, request: ComputeRequest
) -> _RegistrationReads:
    recorded = _RegistrationReads()
    registering = threading.local()

    def recording(kind: str, read: Callable[[object], object]) -> Callable[[object], object]:
        def recorded_read(key: object) -> object:
            if getattr(registering, "is_active", False):
                recorded.reads.append((kind, key))
            return read(key)

        return recorded_read

    real_submit_locked = dag.orchestrator._submit_locked

    def submit_locked(*args):
        recorded.registrations += 1
        registering.is_active = True
        try:
            return real_submit_locked(*args)
        finally:
            registering.is_active = False

    monkeypatch.setattr(dag.orchestrator, "_submit_locked", submit_locked)
    storage = dag.game.storage
    monkeypatch.setattr(storage, "get", recording("get", storage.get))
    monkeypatch.setattr(storage, "list", recording("list", storage.list))
    ctx = request.ctx
    monkeypatch.setattr(ctx, "load_turn", recording("load_turn", ctx.load_turn))
    return recorded


@pytest.mark.parametrize("enter_compute", [_submit, _ensure], ids=["submit", "ensure"])
@pytest.mark.parametrize(
    ("analytic_id", "backfill_earlier_turns"),
    [
        pytest.param(FLEET_ANALYTIC_ID, True, id="fleet-on-walk"),
        pytest.param(FLEET_ANALYTIC_ID, False, id="fleet-off-walk"),
        pytest.param(SCORES_ANALYTIC_ID, True, id="scores-on-walk"),
        pytest.param(SCORES_ANALYTIC_ID, False, id="scores-off-walk"),
        pytest.param(HOMEWORLD_ANALYTIC_ID, False, id="homeworld"),
    ],
)
def test_the_registration_hold_reads_no_storage_and_no_turn(
    monkeypatch, dag, analytic_id, backfill_earlier_turns, enter_compute
):
    dag.set_backfill_earlier_turns(backfill_earlier_turns)
    request = _root_request(dag, analytic_id)
    recorded = _record_registration_reads(monkeypatch, dag, request)

    enter_compute(dag.orchestrator, request)

    assert dag.orchestrator.nodes[request.scope].submission_open.on_walk is backfill_earlier_turns
    assert recorded.registrations == 1
    assert recorded.reads == []


@pytest.mark.parametrize("is_on_walk", [False, True], ids=["off-walk", "on-walk-inside-the-mark"])
def test_a_registration_that_writes_no_mark_does_not_wait_for_the_fleet_generation_lock(
    monkeypatch, dag, is_on_walk
):
    """Another thread takes the fleet generation lock once the plan is made, and keeps it."""
    dag.set_backfill_earlier_turns(is_on_walk)
    if is_on_walk:
        write_evidence_mark(
            dag.fleet, GAME_ID, PERSPECTIVE, dag.player_id, generation=1, applies_from=1
        )
    request = _root_request(dag, FLEET_ANALYTIC_ID)
    is_lock_held = threading.Event()
    release_lock = threading.Event()

    def hold_generation_lock() -> None:
        with dag.fleet._generation_lock:
            is_lock_held.set()
            release_lock.wait()

    holder = threading.Thread(target=hold_generation_lock, daemon=True)

    def hold_it_from_now_on() -> None:
        holder.start()
        assert is_lock_held.wait(timeout=WAIT_SECONDS)

    run_after_plans(monkeypatch, hold_it_from_now_on)
    submitter = threading.Thread(target=dag.orchestrator.submit, args=(request,), daemon=True)
    try:
        submitter.start()
        submitter.join(timeout=WAIT_SECONDS / 4)
        assert is_lock_held.is_set()
        assert not submitter.is_alive(), "the registration waited for the generation lock"
    finally:
        release_lock.set()
        submitter.join(timeout=WAIT_SECONDS)
        holder.join(timeout=WAIT_SECONDS)
    assert dag.orchestrator.nodes[request.scope].submission_open.on_walk is is_on_walk


# --- a change between the plan and its registration ---


def test_a_durable_bump_after_the_plan_plans_again_with_an_edge_to_the_stale_turn(
    monkeypatch, sample_turn
):
    """The first plan has no edge to turn 9, whose ledger the bump then puts behind the mark."""
    host, ctx = context_at_turn(sample_turn, 10)
    enable_backfill_earlier_turns(ctx)
    player_id = first_player_id(host)
    persistence = fleet_persistence(ctx)
    write_evidence_mark(
        persistence, ctx.game_id, ctx.perspective, player_id, generation=1, applies_from=1
    )
    for turn in range(1, 10):
        store_final_ledger(persistence, ctx, turn, player_id, 1)

    def bump_from_turn_nine() -> None:
        persistence.invalidate_player_ledgers_from_turn(
            ctx.game_id, ctx.perspective, 9, player_id, durable=True
        )

    plans = run_after_plans(monkeypatch, bump_from_turn_nine)
    orchestrator = held_pool_orchestrator()
    submit_shell(ctx, FLEET_ANALYTIC_ID, 10, player_id, orchestrator=orchestrator)

    root = shell_scope(ctx, FLEET_ANALYTIC_ID, 10, player_id)
    stale_turn = shell_scope(ctx, FLEET_ANALYTIC_ID, 9, player_id)
    assert [node.dependency_scopes for node in plans[0]] == [()]
    assert orchestrator.nodes[root].dependency_scopes == (stale_turn,)
    assert orchestrator.metrics.stale_plans == 1
    assert len(plans) == 2
    # Every node ever registered is still there: none came from the first plan.
    generations = sorted(node.execution_generation for node in orchestrator.nodes.values())
    assert generations == list(range(generations[0], generations[0] + len(plans[1])))


def _delete_the_prior_ledger(persistence, ctx, rows, player_id: int) -> None:
    persistence.delete_player_ledgers(ctx.game_id, ctx.perspective, player_id, (9,))


def _delete_the_roots_own_row(persistence, ctx, rows, player_id: int) -> None:
    rows.delete_row(ctx.game_id, ctx.perspective, 10, player_id)


@pytest.mark.parametrize(
    ("backfill_earlier_turns", "stored_ledger_turns", "lose_evidence"),
    [
        pytest.param(True, (9,), _delete_the_prior_ledger, id="fleet-ledger"),
        # Turn 9 has no ledger, but a satisfied root off the walk never looks at it.
        pytest.param(False, (), _delete_the_roots_own_row, id="own-row-off-walk"),
    ],
)
def test_evidence_of_a_satisfied_scores_root_lost_after_the_plan_plans_its_prior_fleet(
    monkeypatch, sample_turn, backfill_earlier_turns, stored_ledger_turns, lose_evidence
):
    rows = InferenceRowPersistenceService(MemoryAssetBackend(initial={}))
    host, ctx = context_at_turn(sample_turn, 10, persistence=rows)
    player_id = first_player_id(host)
    persistence = fleet_persistence(ctx)
    if backfill_earlier_turns:
        enable_backfill_earlier_turns(ctx)
    write_evidence_mark(
        persistence, ctx.game_id, ctx.perspective, player_id, generation=1, applies_from=3
    )
    for turn in stored_ledger_turns:
        store_final_ledger(persistence, ctx, turn, player_id, 1)
    store_scoreboard_row(ctx, host, player_id, 10)
    plans = run_after_plans(monkeypatch, lambda: lose_evidence(persistence, ctx, rows, player_id))

    orchestrator = submit_shell(ctx, SCORES_ANALYTIC_ID, 10, player_id)

    root = shell_scope(ctx, SCORES_ANALYTIC_ID, 10, player_id)
    assert plans[0] == ()
    assert orchestrator.nodes[root].dependency_scopes == (
        shell_scope(ctx, FLEET_ANALYTIC_ID, 9, player_id),
    )
    assert orchestrator.metrics.stale_plans == 1


def test_a_root_filled_from_the_first_reliable_row_plans_again_when_that_row_is_deleted(
    monkeypatch, sample_turn
):
    """In an accelerated game the first reliable turn's row answers for turn 2."""
    first_reliable_turn = sample_turn.settings.acceleratedturns
    assert first_reliable_turn == 3
    rows = InferenceRowPersistenceService(MemoryAssetBackend(initial={}))
    host, stored_turns = host_turn_at(sample_turn, 2)
    reliable_host, _ = host_turn_at(sample_turn, first_reliable_turn)
    ctx = export_chain_query_context(
        host,
        persistence=rows,
        stored_turns=stored_turns | {first_reliable_turn: reliable_host},
    )
    player_id = inference_target_player_id(host)
    write_evidence_mark(
        fleet_persistence(ctx),
        ctx.game_id,
        ctx.perspective,
        player_id,
        generation=1,
        applies_from=1,
    )
    host_turn_of_turn_2 = HostTurnFunctionalTarget(
        host_turn=1,
        status="exact",
        solution_count=0,
        military_delta_2x=0,
        warship_delta=0,
        freighter_delta=0,
        solutions=[],
    )
    store_scoreboard_row(
        ctx, host, player_id, first_reliable_turn, host_turn_targets=[host_turn_of_turn_2]
    )
    plans = run_after_plans(
        monkeypatch,
        lambda: rows.delete_row(ctx.game_id, ctx.perspective, first_reliable_turn, player_id),
    )

    orchestrator = submit_shell(ctx, SCORES_ANALYTIC_ID, 2, player_id)

    root = shell_scope(ctx, SCORES_ANALYTIC_ID, 2, player_id)
    assert plans[0] == ()
    assert orchestrator.nodes[root].dependency_scopes == (
        shell_scope(ctx, FLEET_ANALYTIC_ID, 1, player_id),
    )
    assert orchestrator.metrics.stale_plans == 1


def _clear_homeworld_state(homeworld: HomeworldLocatorPersistenceService) -> None:
    assert homeworld.invalidate_inferred_game_state(GAME_ID) is None


def _reset_asserted_homeworld_state(homeworld: HomeworldLocatorPersistenceService) -> None:
    assert homeworld.invalidate_inferred_game_state(GAME_ID) is not None


def _replace_homeworld_baseline_from_another_perspective(
    homeworld: HomeworldLocatorPersistenceService,
) -> None:
    state = homeworld.get_game_state(GAME_ID)
    floor = homeworld.get_evidence_aggregate(GAME_ID, PERSPECTIVE, state.baseline_turn)
    later_turn = state.baseline_turn + 2
    homeworld.put_baseline(
        GAME_ID,
        PERSPECTIVE + 1,
        replace(state, baseline_turn=later_turn),
        replace(floor, turn=later_turn, baseline_turn=later_turn),
    )


def _delete_the_prior_homeworld_aggregate(homeworld: HomeworldLocatorPersistenceService) -> None:
    prior_turn = STREAM_TURN - 1
    assert homeworld.invalidate_evidence_from_turn(GAME_ID, PERSPECTIVE, prior_turn) == [prior_turn]


@pytest.mark.parametrize(
    ("has_assertion", "lose_evidence"),
    [
        pytest.param(False, _clear_homeworld_state, id="state-cleared"),
        pytest.param(True, _reset_asserted_homeworld_state, id="asserted-state-reset"),
        pytest.param(
            False, _replace_homeworld_baseline_from_another_perspective, id="baseline-replaced"
        ),
        pytest.param(False, _delete_the_prior_homeworld_aggregate, id="aggregate-deleted"),
    ],
)
def test_homeworld_evidence_lost_after_the_plan_plans_the_prior_turn(
    monkeypatch, running_dag, has_assertion, lose_evidence
):
    dag = running_dag
    prior = _root_request(dag, HOMEWORLD_ANALYTIC_ID, STREAM_TURN - 1)
    assert dag.orchestrator.submit(prior).state == "complete"
    homeworld = prior.ctx.export_services[HOMEWORLD_ANALYTIC_ID].persistence
    if has_assertion:
        planet = dag.game.turns.turn_at(STREAM_TURN).planets[0]
        homeworld.put_game_state(
            GAME_ID,
            upsert_location_assertion(
                homeworld.get_game_state(GAME_ID), planet_id=planet.id, turn=1
            ),
        )
    _hold_dispatch(dag)
    plans = run_after_plans(monkeypatch, lambda: lose_evidence(homeworld))
    request = _root_request(dag, HOMEWORLD_ANALYTIC_ID)

    dag.orchestrator.submit(request)

    assert [node.dependency_scopes for node in plans[0]] == [()]
    assert dag.orchestrator.nodes[request.scope].dependency_scopes == (prior.scope,)
    assert dag.orchestrator.metrics.stale_plans == 1


def _store_final_ledgers_through_the_prior_turn(dag: ProductionDag) -> None:
    write_evidence_mark(
        dag.fleet, GAME_ID, PERSPECTIVE, dag.player_id, generation=1, applies_from=1
    )
    ctx = dag.game.query_context(STREAM_TURN)
    for turn in range(1, STREAM_TURN):
        store_final_ledger(dag.fleet, ctx, turn, dag.player_id, 1)


def test_a_batch_plans_a_root_again_when_a_later_roots_fill_deletes_its_ledger(monkeypatch, dag):
    """The second player's walk must fetch turn 3, whose write deletes every ledger from there."""
    _store_final_ledgers_through_the_prior_turn(dag)
    dag.game.forget_turns([3])
    other_player_id = next(
        score.ownerid
        for score in dag.game.turns.turn_at(STREAM_TURN).scores
        if score.ownerid != dag.player_id
    )
    requests = (
        _root_request(dag, FLEET_ANALYTIC_ID),
        _root_request(dag, FLEET_ANALYTIC_ID, player_id=other_player_id),
    )
    plans = run_after_plans(monkeypatch)

    with pytest.raises(ComputeWaitTimeoutError):
        dag.orchestrator.ensure_scopes(requests, timeout=0)

    assert dag.game.planets.fetched_turns() == [3]
    assert [node.dependency_scopes for node in plans[0]] == [()]
    assert dag.orchestrator.nodes[requests[0].scope].dependency_scopes == (
        _root_scope(dag, FLEET_ANALYTIC_ID, STREAM_TURN - 1),
    )
    assert dag.orchestrator.metrics.stale_plans == 1


def test_a_second_plan_fetches_an_earlier_turn_the_first_never_looked_for(monkeypatch, dag):
    _store_final_ledgers_through_the_prior_turn(dag)
    dag.game.forget_turns([3])
    request = _root_request(dag, FLEET_ANALYTIC_ID)
    fetched_after_first_plan: list[list[int]] = []

    def delete_every_ledger() -> None:
        fetched_after_first_plan.append(dag.game.planets.fetched_turns())
        dag.fleet.delete_player_ledgers(GAME_ID, PERSPECTIVE, dag.player_id, range(1, STREAM_TURN))

    run_after_plans(monkeypatch, delete_every_ledger)

    _ensure(dag.orchestrator, request)

    assert fetched_after_first_plan == [[]]
    assert dag.game.planets.fetched_turns() == [3]
    assert _root_scope(dag, FLEET_ANALYTIC_ID, 3) in dag.orchestrator.nodes
    assert dag.orchestrator.metrics.stale_plans == 1


# --- plans that stay good ---


@pytest.mark.parametrize("analytic_id", [FLEET_ANALYTIC_ID, SCORES_ANALYTIC_ID])
@pytest.mark.parametrize("backfill_earlier_turns", [True, False], ids=["on-walk", "off-walk"])
@pytest.mark.parametrize("is_mark_stored", [True, False], ids=["mark-stored", "mark-absent"])
def test_a_plan_nothing_changed_under_registers_at_once(
    sample_turn, analytic_id, backfill_earlier_turns, is_mark_stored
):
    host, ctx = context_at_turn(sample_turn, 10)
    player_id = first_player_id(host)
    if backfill_earlier_turns:
        enable_backfill_earlier_turns(ctx)
    if is_mark_stored:
        write_evidence_mark(
            fleet_persistence(ctx),
            ctx.game_id,
            ctx.perspective,
            player_id,
            generation=1,
            applies_from=5,
        )

    orchestrator = submit_shell(ctx, analytic_id, 10, player_id)

    assert shell_scope(ctx, analytic_id, 10, player_id) in orchestrator.nodes
    assert orchestrator.metrics.stale_plans == 0


def _bump_for_a_held_solution(persistence, ctx, rows, player_id: int) -> None:
    persistence.invalidate_player_ledgers_from_turn(ctx.game_id, ctx.perspective, 9, player_id)


def _delete_a_row_of_another_turn(persistence, ctx, rows, player_id: int) -> None:
    assert rows.delete_row(ctx.game_id, ctx.perspective, 7, player_id).locations


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(_bump_for_a_held_solution, id="held-bump"),
        pytest.param(_delete_a_row_of_another_turn, id="unrelated-row"),
    ],
)
def test_a_change_the_plan_does_not_rest_on_leaves_it_good(monkeypatch, sample_turn, change):
    rows = InferenceRowPersistenceService(MemoryAssetBackend(initial={}))
    host, ctx = context_at_turn(sample_turn, 10, persistence=rows)
    player_id = first_player_id(host)
    store_scoreboard_row(ctx, host, player_id, 7)
    plans = run_after_plans(
        monkeypatch, lambda: change(fleet_persistence(ctx), ctx, rows, player_id)
    )

    orchestrator = submit_shell(ctx, SCORES_ANALYTIC_ID, 10, player_id)

    assert len(plans) == 1
    assert orchestrator.metrics.stale_plans == 0


# --- what a stale root does to its attempt and its batch ---


class _RetryError(RuntimeError):
    pass


def _raise_retry_error() -> None:
    raise _RetryError("the second root plan failed to open")


@dataclass(frozen=True)
class _WatchedRoots:
    """Three roots, each resting on its own evidence, and the scopes whose step ran."""

    orchestrator: ComputeOrchestrator
    policy: LossWatchingPolicy
    root_plans: ArmableRootPlanHook
    scopes: tuple[ComputeScope, ...]
    requests: tuple[ComputeRequest, ...]
    ran_scopes: list[ComputeScope]


@pytest.fixture
def watched_roots(sample_turn) -> _WatchedRoots:
    policy = LossWatchingPolicy()
    root_plans = ArmableRootPlanHook()
    ran_scopes: list[ComputeScope] = []

    def run_step(job) -> dict[str, object]:
        ran_scopes.append(job["scope"])
        return {"result": job["scope"].perspective}

    registration = replace(
        inline_compute_registration(SHARED_ID),
        persistence_policy=policy,
        open_root_plan=root_plans,
        build_step_job_wires=(("materialize", lambda scope, **_kwargs: {"scope": scope}),),
        run_steps=(("materialize", run_step),),
    )
    export_scope = make_export_scope(sample_turn)
    scopes = tuple(
        make_compute_scope(SHARED_ID, replace(export_scope, perspective=perspective))
        for perspective in (1, 2, 3)
    )
    ctx = make_fixture_query_context(sample_turn, registry=DIAMOND_FIXTURE_EXPORT_REGISTRY)
    return _WatchedRoots(
        orchestrator=ComputeOrchestrator(compute_registry=build_compute_registry((registration,))),
        policy=policy,
        root_plans=root_plans,
        scopes=scopes,
        requests=tuple(ComputeRequest(ctx=ctx, scope=scope) for scope in scopes),
        ran_scopes=ran_scopes,
    )


def test_a_batch_plans_only_its_stale_root_again_and_keeps_handles_aligned(
    monkeypatch, watched_roots
):
    roots = watched_roots
    first, second, third = roots.scopes
    plans = run_after_plans(
        monkeypatch, no_change, no_change, lambda: roots.policy.lose_evidence_of(second)
    )

    handles = roots.orchestrator.ensure_scopes(roots.requests)

    assert [node.scope for planned in plans for node in planned] == [first, second, third, second]
    assert [handle.scope for handle in handles] == [first, second, third]
    assert [handle.result_wire for handle in handles] == [
        {"result": 1},
        {"result": 2},
        {"result": 3},
    ]
    assert sorted(roots.ran_scopes, key=str) == sorted(roots.scopes, key=str)
    assert roots.orchestrator.metrics.stale_plans == 1


def test_a_batch_whose_second_attempt_raises_still_runs_the_roots_it_registered(
    monkeypatch, watched_roots
):
    roots = watched_roots
    first, second, third = roots.scopes

    def lose_second_and_fail_its_next_open() -> None:
        roots.policy.lose_evidence_of(second)
        roots.root_plans.arm(for_scope=second, on_enter=_raise_retry_error)

    run_after_plans(monkeypatch, no_change, no_change, lose_second_and_fail_its_next_open)

    with pytest.raises(_RetryError):
        roots.orchestrator.ensure_scopes(roots.requests)

    assert roots.ran_scopes == [first, third]
    assert second not in roots.orchestrator.nodes


@pytest.mark.parametrize(
    ("enter_compute", "reads_before_each_plan"),
    [
        # Each attempt reads the policy to choose whether its walk is forced.
        pytest.param(ComputeOrchestrator.submit, [1, 2], id="submit"),
        # The one read is the choice ``ensure_scopes`` makes before it plans.
        pytest.param(ComputeOrchestrator.ensure_scope, [1, 1], id="ensure"),
    ],
)
def test_a_second_plan_reads_the_policy_again_unless_ensure_forced_the_root(
    monkeypatch, watched_roots, enter_compute, reads_before_each_plan
):
    roots = watched_roots
    first, _second, _third = roots.scopes
    read_satisfaction = roots.policy.is_satisfied
    satisfaction_reads: list[ComputeScope] = []
    reads_at_plan: list[int] = []

    def recording_read(ctx, scope) -> bool:
        satisfaction_reads.append(scope)
        return read_satisfaction(ctx, scope)

    def record_reads() -> None:
        reads_at_plan.append(len(satisfaction_reads))

    def record_reads_then_lose_evidence() -> None:
        record_reads()
        roots.policy.lose_evidence_of(first)

    monkeypatch.setattr(roots.policy, "is_satisfied", recording_read)
    run_after_plans(monkeypatch, record_reads_then_lose_evidence, record_reads)

    enter_compute(roots.orchestrator, roots.requests[0])

    assert reads_at_plan == reads_before_each_plan
    assert roots.orchestrator.metrics.stale_plans == 1


def test_a_batch_drains_once_after_its_last_attempt(monkeypatch, watched_roots):
    """The roots accepted at the first attempt wait for the stale one's second plan."""
    roots = watched_roots
    _first, second, _third = roots.scopes
    observers = roots.orchestrator.observers
    drain = observers.drain_post_lock_callbacks
    is_draining = False
    plan_counts_at_drain: list[int] = []

    def recording_drain() -> None:
        nonlocal is_draining
        if is_draining:
            # A dispatch pass drains as it ends; inside a drain that call does nothing.
            return
        is_draining = True
        plan_counts_at_drain.append(len(plans))
        drain()
        is_draining = False

    monkeypatch.setattr(observers, "drain_post_lock_callbacks", recording_drain)
    plans = run_after_plans(
        monkeypatch, no_change, no_change, lambda: roots.policy.lose_evidence_of(second)
    )

    roots.orchestrator.ensure_scopes(roots.requests)

    assert plan_counts_at_drain == [4]
    assert set(roots.ran_scopes) == set(roots.scopes)


def test_evidence_lost_while_the_root_plan_opens_makes_the_plan_stale(watched_roots):
    """The watch starts before the root plan opens, so no loss falls between the two."""
    roots = watched_roots
    first, _second, _third = roots.scopes
    roots.root_plans.arm(on_enter=lambda: roots.policy.lose_evidence_of(first))

    roots.orchestrator.submit(roots.requests[0])

    assert roots.orchestrator.metrics.stale_plans == 1
    assert roots.ran_scopes == [first]


def test_a_join_does_not_plan_again_when_its_evidence_is_lost(monkeypatch, watched_roots):
    roots = watched_roots
    first, _second, _third = roots.scopes
    roots.orchestrator.observers.register_dispatch_gate(lambda _node: False)
    roots.orchestrator.submit(roots.requests[0])
    node = roots.orchestrator.nodes[first]
    plans = run_after_plans(monkeypatch, lambda: roots.policy.lose_evidence_of(first))

    roots.orchestrator.submit(roots.requests[0])

    assert roots.orchestrator.nodes[first] is node
    assert len(plans) == 1
    assert roots.orchestrator.metrics.stale_plans == 0


def test_a_root_plan_that_answers_nothing_fails_the_submission(sample_turn):
    @dataclass(frozen=True)
    class SilentRootPlan:
        submission_open: SubmissionOpen

        def accept_plan(self, _planned) -> None:
            return None

    registration = replace(
        inline_compute_registration(SHARED_ID),
        open_root_plan=lambda _scope, submission_open, _ctx: nullcontext(
            SilentRootPlan(submission_open)
        ),
    )
    orchestrator = ComputeOrchestrator(compute_registry=build_compute_registry((registration,)))
    ctx = make_fixture_query_context(sample_turn, registry=DIAMOND_FIXTURE_EXPORT_REGISTRY)
    scope = make_compute_scope(SHARED_ID, make_export_scope(sample_turn))

    with pytest.raises(TypeError, match="PlanAcceptance"):
        orchestrator.submit(ComputeRequest(ctx=ctx, scope=scope))

    assert dict(orchestrator.nodes) == {}
