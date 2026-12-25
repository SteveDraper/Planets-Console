"""Opt-in harness for local scores outlier reproductions.

Fingerprint from the 2026-10-15 game 686674 / perspective 21 / shell turn 16
compute snapshot: ``scores@g686674@p21@t10@pl46`` ``tier_solve`` step 4
``admit_ship_torpedoes`` took 95.96 s on the thread pool while 8 workers were
busy. An idle run of that same step is shorter. Partial slot fills admit an
empty or full launcher bank, and beam counts of empty, one, one short of full,
and full. That catalog is about 38k combos, and the tier fills its solution
cap before the 1.0 deterministic-time budget. Catalog score indexes are built
once per catalog.

Opt-in. Each case reads the local file store and runs several CP-SAT tiers.
Default ``make test`` skips them. Select one with ``-k``.

    SCORES_OUTLIER_REPRO=1 uv run pytest \\
        tests/test_scores_admit_ship_torpedo_outliers.py \\
        tests/test_scores_planet_defense_outlier.py \\
        tests/test_scores_late_window_solve_outlier.py \\
        tests/test_scores_incoming_warship_floor_outlier.py \\
        tests/test_scores_recorded_arrival_outlier.py \\
        -s

``SCORES_OUTLIER_STORAGE`` overrides the file-store root. The default is
``.data`` at the repo root. Each case runs over a temporary copy of the game,
where it computes the prior-turn fleet from the stored turns and scores rows, so
the store itself is never written.
"""

from __future__ import annotations

import os
import shutil
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from api.analytics.export_context import make_analytic_query_context
from api.analytics.export_types import ExportScope
from api.analytics.fleet.chain import get_or_materialize_fleet_snapshot
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.fleet.held_solutions import (
    FleetInferenceMaterialization,
    FleetInferenceSupport,
)
from api.analytics.fleet.injected_services import FleetComputeServices
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.military_score_inference.inference_admission import (
    resolve_inference_admission_skip,
)
from api.analytics.military_score_inference.inference_stream_session import (
    InferenceRowStreamSession,
)
from api.analytics.military_score_inference.prior_turn_fleet_resolution import (
    PriorTurnFleetTorpResolution,
    resolution_from_fleet_records,
)
from api.analytics.military_score_inference.prior_turn_fleet_torp_overlay import (
    records_for_scope,
)
from api.analytics.options import TurnAnalyticsOptions
from api.analytics.scores.compute_orchestration import (
    run_scores_tier_solve,
)
from api.analytics.scores.tier_row_run_registry import (
    ClaimPrecedence,
    new_tier_row_run,
    register_row_run,
    reset_tier_row_run_registry_for_tests,
)
from api.compute.turn_cache import TurnInfoCache
from api.config import get_config, set_config
from api.errors import NotFoundError
from api.models.game import TurnInfo
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.services.stored_turn_info_reader import StoredTurnInfoReader
from api.storage.base import StorageBackend
from api.storage_factory import clear_backend_cache
from api_test_support.export_chain_test_fixtures import (
    PROCESS_SCOPE_NODE_VIEWS,
    scores_export_context,
)
from api_test_support.fleet_compute_services_helpers import fleet_compute_services_over_turns

from tests.inference_corpus.storage_loader import configure_file_storage
from tests.inference_observation_helpers import reported_row_observation
from tests.scores_outlier_repro_probe import OutlierReproduction, PhaseProbe, TierSample

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_STORAGE_ROOT = REPO_ROOT / ".data"

# The many-player game that most reproductions replay a row of.
LARGE_GAME_ID = 686674
LARGE_GAME_PERSPECTIVE = 21
OUTLIER_TIER_INDEX = 4
OUTLIER_TIER_ID = "admit_ship_torpedoes"
# Orchestrator wall while 8 workers were busy.
DIAGNOSTIC_LOADED_WALL_SECONDS = 95.96

# Early-sweep outlier from local/diagnostics_early.json. Loaded wall is the
# completed step while 8 workers were busy.
TURN3_PLAYER10_LOADED_WALL_SECONDS = 31.59

# Late-window outlier from local/diagnostics_late2.json. The row stopped on
# full_components. Loaded walls are the completed steps while 8 workers were busy.
TURN10_PLAYER51_ADMIT_LOADED_WALL_SECONDS = 30.81
TURN10_PLAYER51_THROUGH_TIER_INDEX = 6

# Largest modest_planet_defense step in local/diagnostics_late3.json.
TURN15_PLAYER38_MODEST_LOADED_WALL_SECONDS = 20.81
TURN15_PLAYER38_MODEST_TIER_INDEX = 5

# Empty-catalog acquired-warship admit from local/diagnostics_late5.json.
# Loaded wall is the persisted tier emission while 8 workers were busy.
TURN8_PLAYER9_ADMIT_LOADED_WALL_SECONDS = 125.88

# Longest admit_ship_torpedoes complete in local/diagnostics_late6.json.
# Worker execution time while 8 workers were busy, not queue wait.
TURN15_PLAYER28_ADMIT_LOADED_WALL_SECONDS = 13.38

# Median admit_ship_torpedoes emission in the late-8 persisted run.
# 530 steps, median 1.684s. This row is one of the two central observations:
# time-limited, ship-first prefix, 13,365 combos, one newly admitted solution.
TURN10_PLAYER4_ADMIT_LOADED_WALL_SECONDS = 1.684
TURN10_PLAYER4_ADMIT_COMBO_COUNT = 13_365


@pytest.fixture
def outlier_repro_storage() -> Path:
    """File-store root for an opt-in scores outlier reproduction.

    Skips unless ``SCORES_OUTLIER_REPRO`` is ``1``. The root is
    ``SCORES_OUTLIER_STORAGE`` when set, otherwise ``DEFAULT_STORAGE_ROOT``.
    """
    if os.environ.get("SCORES_OUTLIER_REPRO") != "1":
        pytest.skip("set SCORES_OUTLIER_REPRO=1 to reproduce local scores outlier tiers")
    storage_root = Path(os.environ.get("SCORES_OUTLIER_STORAGE", DEFAULT_STORAGE_ROOT))
    if not storage_root.is_dir():
        pytest.skip(f"storage root not found: {storage_root}")
    return storage_root


@contextmanager
def open_outlier_repro_storage(storage_root: Path, *, game_id: int) -> Iterator[StorageBackend]:
    """Point process storage at a temporary copy of one game for one reproduction.

    ``storage_root`` itself is only ever copied from: opening a store can migrate
    it, and a reproduction writes fleet ledgers. The copy leaves out stored fleet
    ledgers, so every reproduction computes them at the current materialization
    version. Restores config, the tier row-run registry, and the storage backend
    cache, and removes the copy, when the reproduction finishes.
    """
    previous_config = get_config()
    reset_tier_row_run_registry_for_tests()
    with TemporaryDirectory(prefix="scores-outlier-repro-") as copy_dir:
        copy_root = Path(copy_dir)
        for stored_subtree in ("meta", f"games/{game_id}"):
            shutil.copytree(
                storage_root / stored_subtree,
                copy_root / stored_subtree,
                ignore=shutil.ignore_patterns(FLEET_ANALYTIC_ID),
            )
        try:
            yield configure_file_storage(storage_root=copy_root)
        finally:
            reset_tier_row_run_registry_for_tests()
            set_config(previous_config)
            clear_backend_cache()


def _fleet_services_over_stored_rows(
    storage: StorageBackend,
    stored_turns: StoredTurnInfoReader,
    *,
    game_id: int,
    perspective: int,
    load_turn: Callable[[int], TurnInfo | None],
) -> FleetComputeServices:
    """Fleet services that refine from the stored scores rows and solve none.

    The fleet persistence has no invalidation listeners, so writing a ledger
    leaves the stored rows that the next turn's ledger reads.
    """
    fleet_persistence = FleetSnapshotPersistenceService(storage)
    scores_services = scores_export_context(
        fleet_persistence=fleet_persistence,
        turn_settings=stored_turns.settings,
        storage=storage,
        persistence=InferenceRowPersistenceService(storage),
    )
    return fleet_compute_services_over_turns(
        persistence=fleet_persistence,
        game_id=game_id,
        perspective=perspective,
        load_turn=load_turn,
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
        inference_materialization=FleetInferenceMaterialization(
            inference=FleetInferenceSupport(scores_services=scores_services),
            load_turn=load_turn,
        ),
    )


def _prior_fleet_resolution(
    fleet_services: FleetComputeServices,
    *,
    player_id: int,
    prior_turn: TurnInfo,
) -> PriorTurnFleetTorpResolution:
    """Compute the roster's prior-turn fleet and resolve one player's ships.

    Donor lookups read the other players' ledgers from the same persistence, and
    accept only the final ones.
    """
    persistence = fleet_services.persistence
    game_id = fleet_services.game_id
    perspective = fleet_services.perspective
    prior_turn_number = prior_turn.settings.turn
    snapshot = get_or_materialize_fleet_snapshot(
        persistence,
        game_id,
        perspective,
        prior_turn,
        turns=fleet_services,
        scope_views=fleet_services.scope_views,
        inference_materialization=fleet_services.inference_materialization,
    )
    if not persistence.has_final_ledger(game_id, perspective, prior_turn_number, player_id):
        raise RuntimeError(
            f"no final fleet for game {game_id} perspective {perspective} player {player_id} "
            f"turn {prior_turn_number}: the stored turns or scores rows through that turn "
            "are incomplete"
        )
    records = records_for_scope(
        snapshot,
        ExportScope(
            game_id=game_id,
            perspective=perspective,
            turn=prior_turn_number,
            player_id=player_id,
        ),
    )
    return resolution_from_fleet_records(records, catalog_turn=prior_turn)


def reproduce_admit_ship_outlier(
    storage: StorageBackend,
    *,
    game_id: int,
    perspective: int,
    turn_number: int,
    player_id: int,
    through_tier_index: int = OUTLIER_TIER_INDEX,
    load_counterparty_fleets: bool = False,
) -> OutlierReproduction:
    """Run scores tiers 0..``through_tier_index`` for one stored row.

    Uses ``run_scores_tier_solve`` on a ``RowRun`` built the same way as the
    occupancy probe, plus the prior-turn fleet overlay the live wire applies.
    Stops when that tier finishes or the ladder reaches a terminal outcome.
    Writes prior-turn fleet ledgers to ``storage``, and no scores rows.
    """
    stored_turns = StoredTurnInfoReader(storage, TurnInfoCache())
    turn = stored_turns.get_turn_info(game_id, perspective, turn_number)
    score = next(row for row in turn.scores if row.ownerid == player_id)
    skip = resolve_inference_admission_skip(turn, player_id, perspective=perspective)
    if skip is not None:
        raise RuntimeError(f"player {player_id} is not admitted: {skip}")

    def load_scoreboard_turn(host_turn: int) -> TurnInfo | None:
        try:
            return stored_turns.get_turn_info(game_id, perspective, host_turn)
        except NotFoundError:
            return None

    fleet_services = _fleet_services_over_stored_rows(
        storage,
        stored_turns,
        game_id=game_id,
        perspective=perspective,
        load_turn=load_scoreboard_turn,
    )
    resolution = _prior_fleet_resolution(
        fleet_services,
        player_id=player_id,
        prior_turn=stored_turns.get_turn_info(game_id, perspective, turn_number - 1),
    )
    session = InferenceRowStreamSession(
        player_id=player_id,
        observation=reported_row_observation(score, turn),
        turn=turn,
        game_id=game_id,
        perspective=perspective,
        turn_number=turn.settings.turn,
        load_scoreboard_turn=load_scoreboard_turn,
        prior_fleet=resolution,
    )
    if load_counterparty_fleets:
        session.query_context = make_analytic_query_context(
            turn,
            TurnAnalyticsOptions(),
            game_id=game_id,
            perspective=perspective,
            load_turn=load_scoreboard_turn,
            export_services={FLEET_ANALYTIC_ID: fleet_services},
        )
    observation = session.observation
    report = OutlierReproduction(
        fleet_input_status=resolution.input_status,
        record_count=len(resolution.known_records),
        military_delta_2x=observation.military_delta_2x,
        warship_delta=observation.warship_delta,
        freighter_delta=observation.freighter_delta,
        starbases_owned=observation.starbases_owned,
    )
    run = new_tier_row_run(session)
    register_row_run(run, precedence=ClaimPrecedence.STREAM)
    probe = PhaseProbe(report)
    probe.install()
    try:
        while True:
            state = run.ladder.ladder_state
            if state is None or state.ladder_complete:
                break
            if state.next_step_index > through_tier_index:
                break
            tier_index = state.next_step_index
            tier_id = state.policy_steps[tier_index].id
            with probe.measure_tier(tier_index, tier_id):
                started = time.perf_counter()
                result = run_scores_tier_solve({"runId": run.run_id})
            wall_seconds = time.perf_counter() - started
            diagnostics = state.step_diagnostics[-1] if state.step_diagnostics else {}
            last = state.last_diagnostics
            report.tiers.append(
                TierSample(
                    index=tier_index,
                    tier_id=tier_id,
                    wall_seconds=wall_seconds,
                    outcome=result.outcome,
                    combo_count=_as_int(diagnostics.get("comboCount")),
                    stopped_reason=str(last.get("stopped_reason", "")),
                    solve_wall_seconds=_as_float(last.get("solveWallSeconds")),
                    deterministic_time=_as_float(last.get("deterministicTime")),
                    structural_hits=_as_int(last.get("structural_hit_count")),
                    time_limited=diagnostics.get("timeLimited") is True,
                )
            )
            if result.outcome != "continue" or tier_index >= through_tier_index:
                break
    finally:
        probe.restore()
    finished = run.ladder.ladder_state
    if finished is not None:
        report.solution_action_ids = [
            tuple(action.action_id for action in solution.actions)
            for solution in finished.merged_solutions
        ]
        report.solution_families = [
            solution.ship_first_family for solution in finished.merged_solutions
        ]
        report.solution_arrivals = [
            tuple(action.arrival for action in solution.actions if action.arrival is not None)
            for solution in finished.merged_solutions
        ]
    return report


def _as_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(value)


def _as_float(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)


def format_outlier_report(
    report: OutlierReproduction,
    *,
    diagnostic_loaded_wall_seconds: float | None = None,
) -> str:
    lines: list[str] = []
    if diagnostic_loaded_wall_seconds is not None:
        lines.append(
            f"diagnostic_loaded_wall={diagnostic_loaded_wall_seconds:.2f}s (8 busy workers)"
        )
    lines += [
        (
            f"fleet_input_status={report.fleet_input_status} records={report.record_count} "
            f"military_2x={report.military_delta_2x} warships={report.warship_delta} "
            f"freighters={report.freighter_delta} starbases={report.starbases_owned}"
        ),
        "tiers:",
    ]
    for tier in report.tiers:
        lines.append(
            "  "
            f"{tier.index} {tier.tier_id:28} "
            f"wall={tier.wall_seconds:8.2f}s "
            f"solve={tier.solve_wall_seconds:8.2f}s "
            f"det={tier.deterministic_time:7.3f} "
            f"combos={tier.combo_count:6d} "
            f"hits={tier.structural_hits:2d} "
            f"stop={tier.stopped_reason} "
            f"time_limited={tier.time_limited} "
            f"outcome={tier.outcome}"
        )
    if report.solution_action_ids:
        lines.append("solutions:")
        for action_ids, family in zip(
            report.solution_action_ids,
            report.solution_families,
            strict=True,
        ):
            lines.append(f"  {family} {', '.join(action_ids)}")
    lines.append("builds:")
    for build in report.builds:
        lines.append(
            "  "
            f"{build.tier:32} {build.phase:12} "
            f"wall={build.wall_seconds:8.3f}s "
            f"vars={build.variables:7d} "
            f"constraints={build.constraints:7d} "
            f"combos={build.combos:6d}"
        )
    solves = sorted(report.solves, key=lambda sample: sample.wall_seconds, reverse=True)
    structural = [sample for sample in report.solves if sample.phase == "structural"]
    degrade = [sample for sample in report.solves if sample.phase == "degrade"]
    lines.append(
        "solves: "
        f"n={len(report.solves)} "
        f"structural_wall={sum(sample.wall_seconds for sample in structural):.2f}s "
        f"degrade_wall={sum(sample.wall_seconds for sample in degrade):.2f}s "
        f"build_wall={sum(sample.wall_seconds for sample in report.builds):.2f}s"
    )
    if report.notes:
        lines.append("catalogs:")
        lines.extend(f"  {note}" for note in report.notes)
    lines.append(
        f"band callbacks: n={report.band_callbacks} wall={report.band_callback_seconds:.3f}s"
    )
    lines.append("spans:")
    span_totals: dict[tuple[str, str], float] = {}
    span_counts: dict[tuple[str, str], int] = {}
    for span in report.spans:
        key = (span.tier, span.name)
        span_totals[key] = span_totals.get(key, 0.0) + span.wall_seconds
        span_counts[key] = span_counts.get(key, 0) + 1
    for (tier, name), wall in sorted(span_totals.items(), key=lambda item: item[1], reverse=True):
        lines.append(f"  {tier:32} {name:10} n={span_counts[(tier, name)]:3d} wall={wall:8.2f}s")
    for tier_index in (4, 5, 6):
        tier_solves = report.tier_solves(tier_index)
        if not tier_solves:
            continue
        tier_wall = sum(sample.wall_seconds for sample in tier_solves)
        statuses = Counter(sample.status for sample in tier_solves)
        status_text = " ".join(f"{status}={count}" for status, count in statuses.most_common())
        lines.append(
            f"tier {tier_index} solves: n={len(tier_solves)} wall={tier_wall:.2f}s "
            f"mean={tier_wall / len(tier_solves):.2f}s "
            f"det_sum={report.tier_effort(tier_index):.3f} {status_text}"
        )
    lines.append("slowest solves:")
    for sample in solves[:12]:
        lines.append(
            "  "
            f"{sample.wall_seconds:8.2f}s "
            f"det={sample.deterministic_time:7.3f} "
            f"{sample.phase:12} {sample.tier:32} "
            f"{sample.status:10} "
            f"bools={sample.booleans:7d} "
            f"conflicts={sample.conflicts:8d} "
            f"branches={sample.branches:8d}"
        )
    return "\n".join(lines)
