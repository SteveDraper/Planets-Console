"""Shared pytest fixtures for API package tests."""

import pytest

from tests.contained_callback_guard import failing_on_contained_callback_errors
from tests.fixtures.hand_seeded_prior_weights import (  # noqa: F401
    HAND_SEEDED_PRIOR_WEIGHTS_DIR,
    HAND_SEEDED_STANDARD_PRIOR_PATH,
)
from tests.fixtures.military_score_inference import (  # noqa: F401
    first_turn,
    sample_turn,
    synthetic_catalog_build_context,
    synthetic_catalog_context,
)
from tests.fixtures.military_score_inference_prior_weights import (  # noqa: F401
    minimal_prior_catalog,
)

# A plugin is listed before any plugin that imports it, so pytest rewrites its asserts.
pytest_plugins = [
    "tests.compute_orchestrator_fixtures",
    "tests.table_stream_test_helpers",
    "tests.scores_exports_helpers",
    "tests.scores_ladder_helpers",
    "tests.scores_outlier_repro_harness",
    "tests.walk_band_helpers",
]


@pytest.fixture(autouse=True)
def _fail_on_contained_callback_errors(request: pytest.FixtureRequest):
    """Fail a test whose contained callbacks raised, unless it raises them on purpose.

    Every autouse fixture that resets or drains compute state requests this one,
    so the guard is active across their setup and teardown as well as the test.
    """
    if request.node.get_closest_marker("allows_contained_callback_errors"):
        yield
        return
    with failing_on_contained_callback_errors():
        yield


@pytest.fixture(autouse=True)
def _isolate_compute_orchestrator_singleton(_fail_on_contained_callback_errors):
    """Drop process-wide orchestrator DAG state between tests (#204 ensure uses singleton).

    If a prior test left the worker pool at ``worker_count=0`` (the default for
    ``reset_compute_worker_pool_for_tests``), restore configured workers so
    ensure_scope can dequeue interpreter/thread work.
    """
    from api.compute.pools import (
        configured_worker_count,
        get_compute_worker_pool,
        reset_compute_worker_pool_for_tests,
    )
    from api.compute.runtime import reset_orchestrators_for_tests

    reset_orchestrators_for_tests()
    if get_compute_worker_pool().worker_count == 0:
        reset_compute_worker_pool_for_tests(worker_count=configured_worker_count())
    yield
    reset_orchestrators_for_tests()


@pytest.fixture(autouse=True)
def _isolate_global_compute_worker_pool(
    request: pytest.FixtureRequest,
    _fail_on_contained_callback_errors,
):
    yield
    if request.path.name != "test_compute_pools.py":
        return
    from api.compute.pools import shutdown_compute_worker_pool_for_tests

    shutdown_compute_worker_pool_for_tests()


@pytest.fixture(autouse=True)
def _isolate_compute_diagnostics_state(
    request: pytest.FixtureRequest,
    _fail_on_contained_callback_errors,
):
    """Drop diagnostics observer state so later tests do not inherit freeze or pool gates."""
    if request.path.name == "test_compute_diagnostics.py":
        yield
        return
    from dataclasses import replace

    from api.compute.diagnostics import reset_compute_diagnostics_for_tests
    from api.config import get_config, set_config

    reset_compute_diagnostics_for_tests()
    # Force the flag off at setup too -- a prior diagnostics process/crash can leave
    # compute_diagnostics=True, which wires freeze gates into unrelated stream tests.
    cfg = get_config()
    if (
        cfg.compute_diagnostics
        or cfg.compute_diagnostics_start_frozen
        or cfg.remap_interpreter_backend_to_thread
    ):
        set_config(
            replace(
                cfg,
                compute_diagnostics=False,
                compute_diagnostics_start_frozen=False,
                remap_interpreter_backend_to_thread=False,
            )
        )
    yield
    reset_compute_diagnostics_for_tests()
    cfg = get_config()
    if (
        cfg.compute_diagnostics
        or cfg.compute_diagnostics_start_frozen
        or cfg.remap_interpreter_backend_to_thread
    ):
        set_config(
            replace(
                cfg,
                compute_diagnostics=False,
                compute_diagnostics_start_frozen=False,
                remap_interpreter_backend_to_thread=False,
            )
        )


@pytest.fixture(autouse=True)
def _catalog_table_stream_registries():
    """Catalog the table-stream registries as a stream connect does.

    Tests that attach a controller straight to a registry skip connect, so the
    catalog scans would not see it otherwise.
    """
    from api.streaming.table_stream.registry_bootstrap import (
        ensure_table_stream_registries_registered,
    )

    ensure_table_stream_registries_registered()


@pytest.fixture(autouse=True)
def _isolate_fleet_table_stream_compute_state(
    request: pytest.FixtureRequest,
    _fail_on_contained_callback_errors,
):
    """Reset orchestrator and worker pool between fleet stream tests."""
    if "test_fleet_table_stream" not in request.path.name:
        yield
        return
    from api.analytics.fleet.fleet_table_stream_registry import (
        reset_fleet_table_stream_registry_for_tests,
    )
    from api.analytics.fleet.fleet_table_stream_scheduler import (
        reset_fleet_table_stream_scheduler_for_tests,
    )
    from api.compute.pools import reset_compute_worker_pool_for_tests
    from api.compute.runtime import reset_orchestrators_for_tests

    reset_fleet_table_stream_registry_for_tests()
    reset_orchestrators_for_tests()
    reset_compute_worker_pool_for_tests(worker_count=1)
    reset_fleet_table_stream_scheduler_for_tests()
    yield
    reset_fleet_table_stream_registry_for_tests()
    reset_orchestrators_for_tests()
    reset_compute_worker_pool_for_tests(worker_count=1)


@pytest.fixture(autouse=True)
def _fail_on_leaked_scores_row_runs(_fail_on_contained_callback_errors):
    """Fail a test that leaves a scores RowRun in the process-wide registry.

    The process scheduler reset (torn down just before this check) clears the
    runs it owns. A test that registers a RowRun any other way, for example
    through a local ``InferenceRowScheduler`` or ``register_row_run``, owns its
    cleanup through the ``no_scores_row_runs`` fixture.
    """
    yield
    from api.analytics.scores.tier_row_run_registry import (
        reset_tier_row_run_registry_for_tests,
        retained_row_run_ids_for_tests,
    )

    leaked = retained_row_run_ids_for_tests()
    if leaked:
        reset_tier_row_run_registry_for_tests()
        pytest.fail(
            f"scores RowRuns leaked past the test: {sorted(leaked)}; "
            "request the no_scores_row_runs fixture",
            pytrace=False,
        )


@pytest.fixture(autouse=True)
def _reset_table_stream_scheduler_singletons(
    _isolate_compute_orchestrator_singleton,
    _isolate_fleet_table_stream_compute_state,
    _fail_on_leaked_scores_row_runs,
):
    """Reset each process table-stream scheduler the test instantiated.

    A reset's scheduler shutdown first shuts the scheduler's off-lock runner
    down once its queued stream ends have run, then drains the bound
    orchestrator's background lane, so no runner thread, posted end or lane
    work it handed off outlives the test. Every other fixture that may still
    post tears down first: test-module and
    requested fixtures are set up after this one, and the orchestrator and
    fleet isolation fixtures are requested here so they tear down after it.
    The scores row-run leak check is requested here too, so it runs after
    this reset has cleared the row runs a process scheduler owned.
    The fleet scheduler goes first since its stream ends may reach scores.
    """
    yield
    from api.analytics.fleet.fleet_table_stream_scheduler import (
        fleet_table_stream_scheduler_if_initialized,
        reset_fleet_table_stream_scheduler_for_tests,
    )
    from api.analytics.military_score_inference.inference_scheduler import (
        inference_row_scheduler_if_initialized,
        reset_inference_row_scheduler_for_tests,
    )

    if fleet_table_stream_scheduler_if_initialized() is not None:
        reset_fleet_table_stream_scheduler_for_tests()
    if inference_row_scheduler_if_initialized() is not None:
        reset_inference_row_scheduler_for_tests()


# OR-Tools / inference-corpus integration tests excluded from `make ci` (see Makefile `test_api`).
_SLOW_TEST_NAMES = frozenset(
    {
        "test_628580_accel_window_ranks_ten_planet_defense_first",
        "test_accelerated_first_reliable_refines_segment_option_sets_for_root",
        "test_accelerated_first_reliable_refines_without_scores_diagnostics",
        "test_accelerated_window_refine_when_intermediate_scoreboard_turn_missing",
        "test_corpus_case_still_infers_exact_with_accelerated_adjustment",
        "test_fixed_corpus_coverage_case_has_ground_truth_available",
        "test_fixed_corpus_host2_hard_ranking_lock_passes",
        "test_fixed_inference_corpus_tier1_passes",
        "test_functional_backfill_resolves_host_turn_targets_without_diagnostics",
        "test_functional_target_for_host_turn_uses_typed_fields",
        "test_functional_target_residual_maps_to_complete_with_leftover",
        "test_functional_target_time_limited_maps_to_stopped_search_status",
        "test_get_row_upgrades_legacy_v1_split_row_on_each_read_without_write_back",
        "test_get_scores_row_inference_emits_applied_fleet_torp_input_status",
        "test_host2_manifest_runs_tier1_without_coverage_gate",
        "test_host51_manifest_case_coverage_passes_tier1",
        "test_host_turn_functional_target_persistence_round_trip",
        "test_host_turn_functional_target_wire_round_trip",
        "test_inference_diagnostics_include_policy_ladder_fields",
        "test_inference_overlay_changes_diagnostics_vs_empty_overlay",
        "test_legacy_camel_case_persistence_dict_still_loads",
        "test_legacy_v1_upgrade_enables_functional_backfill_without_diagnostics",
        "test_listing_for_case_uses_player_perspective_for_ground_truth",
        "test_manifest_host1_passes_ranking_with_require_top_k",
        "test_mask_change_integration_via_table_stream_generator_case_3",
        "test_missouri_host_turn_2_regression_becomes_feasible",
        "test_missouri_host_turn_2_regression_reports_policy_ladder_diagnostics",
        "test_p2_unreliable_turn2_backfills_host_turn1_freighter_only",
        "test_p5_host5_discovered_case_passes_coverage_gate",
        "test_p8_host1_discovered_case_passes_coverage_gate",
        "test_p9_host1_discovered_case_passes_coverage_gate",
        "test_persisted_inference_row_host_turn_targets_round_trip",
        "test_put_row_promotes_accelerated_segments_before_dropping_diagnostics",
        "test_row_inference_includes_structured_solver_diagnostics",
        "test_run_discovered_case_resolves_ground_truth_from_player_perspective",
        "test_run_local_corpus_discovers_and_passes_seed_case",
        "test_scores_row_inference_returns_solver_payload",
        "test_solve_with_policy_ladder_continues_when_aggregate_actions_are_added",
        "test_solve_with_policy_ladder_fleet_torp_overlay_belief_set",
        "test_stream_recompute_reschedules_after_fleet_overlay_lands",
        "test_unreliable_turn2_backfills_host_turn1_when_turn3_stored",
        "test_upgrade_persisted_inference_row_copies_accelerated_segments",
    }
)


@pytest.fixture
def make_inference_scheduler():
    """Build ``InferenceRowScheduler``s that are shut down when the test ends.

    A test builds its scheduler here when it connects a table stream on it,
    ends a stream on it (``end_table_stream``, directly or through a helper),
    uses its off-lock runner, or shuts it down. A connect starts the off-lock
    runner thread, and stream ends posted to it run until it is shut down, so
    no runner or late stream end outlives the test. A scheduler the test only
    passes as an argument or claims a scope on starts no thread and ends no
    stream, so the test may build it directly.
    """
    from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler

    built: list[InferenceRowScheduler] = []

    def make(**kwargs) -> InferenceRowScheduler:
        scheduler = InferenceRowScheduler(**kwargs)
        built.append(scheduler)
        return scheduler

    yield make
    for scheduler in built:
        scheduler.shutdown()


@pytest.fixture
def make_fleet_table_stream_scheduler():
    """Build ``FleetTableStreamScheduler``s that are shut down when the test ends.

    The fleet counterpart of ``make_inference_scheduler``, under the same rule.
    """
    from api.analytics.fleet.fleet_table_stream_scheduler import FleetTableStreamScheduler

    built: list[FleetTableStreamScheduler] = []

    def make() -> FleetTableStreamScheduler:
        scheduler = FleetTableStreamScheduler()
        built.append(scheduler)
        return scheduler

    yield make
    for scheduler in built:
        scheduler.shutdown()


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if item.name in _SLOW_TEST_NAMES:
            item.add_marker(pytest.mark.slow)
