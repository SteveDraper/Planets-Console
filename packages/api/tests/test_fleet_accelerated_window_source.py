"""Fleet at the first reliable accelerated turn N takes the window's builds from row N.

Row N solves the accelerated window itself and stores the result in its
``hostTurnTargets``. The backfill row N-1 solves the same segment on its own
schedule, so a ledger that read it would depend on how far that row had got.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Literal

import pytest
from api.analytics.export_context import AnalyticQueryContext, make_analytic_query_context
from api.analytics.fleet.compute_orchestration import FleetPersistencePolicy
from api.analytics.fleet.constants import ANALYTIC_ID as FLEET_ANALYTIC_ID
from api.analytics.fleet.held_solutions import FleetInferenceSupport
from api.analytics.fleet.inferred_acquisition_ingest import placeholder_rows_for_segment
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.fleet.serialization import persisted_fleet_ledger_to_json
from api.analytics.fleet.types import FleetShipClass
from api.analytics.military_score_inference.host_turn_targets import HostTurnFunctionalTarget
from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
from api.analytics.military_score_inference.inference_stream_rows import build_inference_row_plan
from api.analytics.military_score_inference.prior_turn_fleet_resolution import (
    PriorTurnFleetTorpResolution,
)
from api.analytics.military_score_inference.search_effort import DEFAULT_SEARCH_EFFORT_LEVEL
from api.analytics.military_score_inference.solver import (
    STATUS_EXACT,
    STATUS_STOPPED,
    STATUS_TIME_LIMITED,
)
from api.analytics.options import TurnAnalyticsOptions
from api.analytics.scores.compute_orchestration import run_scores_tier_solve
from api.analytics.scores.tier_row_run_registry import (
    ClaimPrecedence,
    new_tier_row_run,
    register_row_run,
)
from api.analytics.scores_assets import ANALYTIC_ID as SCORES_ANALYTIC_ID
from api.compute.orchestrator import ComputeNodeRun, ComputeOrchestrator
from api.compute.scope import ComputeScope
from api.compute.submission_open import SubmissionOpen
from api.models.game import TurnInfo
from api.serialization.inference_row_persistence import (
    PersistedInferenceRow,
    persisted_inference_row_from_wire_complete,
)
from api.services.inference_invalidation_service import InferenceInvalidationService
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.services.player_scores_row_sweep import RowsSuperseded
from api.storage.memory_asset import MemoryAssetBackend
from api.transport.inference_stream_wire import row_complete_to_complete_wire_event
from api_test_support.export_chain_test_fixtures import (
    PROCESS_SCOPE_NODE_VIEWS,
    SettingsOnlyTurnFacts,
    enable_backfill_earlier_turns,
    fixed_turn_settings,
    memory_fleet_persistence,
    scores_export_context,
)
from api_test_support.fleet_compute_services_helpers import build_ephemeral_fleet_compute_services

from tests.fixtures.military_score_inference import turn_with_scoreboard
from tests.fleet_fixtures import final_fleet_ledger
from tests.inference_corpus.fixtures import load_turn_fixture
from tests.scores_exports_helpers import (
    inference_solution,
    schedule_row_with_ladder,
    ship_build_domain,
    ship_build_wire,
)

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")

GAME_ID = 628580
PERSPECTIVE = 1
BACKFILL_TURN = 2
FIRST_RELIABLE_TURN = 3
WINDOW_HOST_TURN = 1
REPORTED_HOST_TURN = 2
# One warship in the window and one on the reported host turn.
WARSHIP_PLAYER_ID = 11
# One freighter in the window and one on the reported host turn.
FREIGHTER_PLAYER_ID = 2

BackfillRowState = Literal["absent", "live", "complete"]


def _solution_wire(combo_id: str) -> dict[str, object]:
    return {
        "objectiveValue": 50,
        "actions": [],
        "shipBuilds": [ship_build_wire(combo_id=combo_id, label=combo_id, hull_id=13)],
    }


def _combo_ids(solutions: Iterable[Mapping[str, Any]]) -> list[str]:
    return [build["comboId"] for solution in solutions for build in solution["shipBuilds"]]


def _target(
    host_turn: int, combo_id: str, *, status: str = STATUS_EXACT
) -> HostTurnFunctionalTarget:
    return HostTurnFunctionalTarget(
        host_turn=host_turn,
        status=status,
        solution_count=1,
        warship_delta=1,
        freighter_delta=0,
        military_delta_2x=0,
        solutions=[_solution_wire(combo_id)],
    )


def _row(
    combo_id: str,
    *targets: HostTurnFunctionalTarget,
    status: str = STATUS_EXACT,
) -> PersistedInferenceRow:
    return PersistedInferenceRow(
        status=status,
        summary=combo_id,
        solution_count=1,
        is_complete=True,
        solutions=[_solution_wire(combo_id)],
        host_turn_targets=list(targets),
    )


ROW_N = _row(
    "row_n_reported",
    _target(WINDOW_HOST_TURN, "row_n_window"),
    _target(REPORTED_HOST_TURN, "row_n_reported"),
)
BACKFILL_ROW = _row("backfill_complete")


@dataclass(frozen=True)
class _Game:
    """Game 628580 through its first reliable turn, over in-memory stores."""

    player_id: int
    turns: dict[int, TurnInfo]
    ctx: AnalyticQueryContext
    rows: InferenceRowPersistenceService
    fleet: FleetSnapshotPersistenceService
    scheduler: InferenceRowScheduler
    orchestrator: ComputeOrchestrator
    invalidation: InferenceInvalidationService

    def complete_row(self, turn: int, row: PersistedInferenceRow, *, on_walk: bool = False) -> None:
        """Store a finished row and report it, as a scores persist does."""
        self.rows.put_row_without_notify(GAME_ID, PERSPECTIVE, turn, self.player_id, row)
        self.invalidation.on_scores_row_persisted(
            GAME_ID,
            PERSPECTIVE,
            turn,
            self.player_id,
            on_walk=on_walk,
            superseded=RowsSuperseded.empty(GAME_ID),
            rerun=None,
        )

    def hold_backfill_row_mid_solve(self) -> None:
        schedule_row_with_ladder(
            self.scheduler,
            self.turns[BACKFILL_TURN],
            self.player_id,
            merged_solutions=[
                inference_solution(
                    objective_value=10,
                    ship_builds=(
                        ship_build_domain(combo_id="partial", label="partial", hull_id=13),
                    ),
                )
            ],
            stored_turns=self.turns,
        )

    def open_backfill_turn(self) -> None:
        """The user has the backfill turn open, with its scoreboard in flight."""
        scope = self._scope(SCORES_ANALYTIC_ID, BACKFILL_TURN)
        self.orchestrator.nodes[scope] = ComputeNodeRun(
            scope=scope,
            dependency_scopes=(),
            state="running",
            submission_open=SubmissionOpen(open_turn=BACKFILL_TURN, backfill_earlier_turns=False),
        )

    def materialize_fleet(self) -> None:
        """Finalize fleet at N over an empty prior, as the fleet persist step does."""
        FleetPersistencePolicy().persist(
            self.ctx,
            self._scope(FLEET_ANALYTIC_ID, FIRST_RELIABLE_TURN),
            {
                "persistedLedgerWire": persisted_fleet_ledger_to_json(
                    final_fleet_ledger(self.player_id)
                ),
                "materializeTurn": FIRST_RELIABLE_TURN,
                "playerInvalidationGeneration": self.fleet.player_invalidation_generation(
                    GAME_ID, PERSPECTIVE, self.player_id
                ),
            },
        )

    def fleet_is_final(self) -> bool:
        return self.fleet.has_final_ledger(
            GAME_ID, PERSPECTIVE, FIRST_RELIABLE_TURN, self.player_id
        )

    def builds(
        self, segment_scoreboard_turn: int, ship_class: FleetShipClass = "warship"
    ) -> list[list[str | None]]:
        """The combos each stored placeholder of one segment holds, in rank order."""
        stored = self.fleet.get_ledger(GAME_ID, PERSPECTIVE, FIRST_RELIABLE_TURN, self.player_id)
        assert stored is not None
        return [
            [option.combo_id for option in record.build_option_sets]
            for record in placeholder_rows_for_segment(
                stored.ledger,
                FIRST_RELIABLE_TURN,
                segment_scoreboard_turn=segment_scoreboard_turn,
                ship_class=ship_class,
            )
        ]

    def _scope(self, analytic_id: str, turn: int) -> ComputeScope:
        return ComputeScope(
            analytic_id=analytic_id,
            game_id=GAME_ID,
            perspective=PERSPECTIVE,
            turn=turn,
            player_id=self.player_id,
        )


def _game(player_id: int = WARSHIP_PLAYER_ID) -> _Game:
    turns = {
        number: load_turn_fixture(f"628580/1/turns/{number}.json")
        for number in (1, BACKFILL_TURN, FIRST_RELIABLE_TURN)
    }
    shell_turn = turns[FIRST_RELIABLE_TURN]
    turn_settings = fixed_turn_settings(shell_turn.settings)
    fleet = memory_fleet_persistence()
    rows = InferenceRowPersistenceService(MemoryAssetBackend(initial={}))
    scheduler = InferenceRowScheduler(worker_count=0)
    scores = scores_export_context(
        fleet_persistence=fleet,
        persistence=rows,
        scheduler=scheduler,
        turn_settings=turn_settings,
    )
    services = build_ephemeral_fleet_compute_services(
        shell_turn,
        persistence=fleet,
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        stored_turns=turns,
        inference=FleetInferenceSupport(scores_services=scores),
        scope_views=PROCESS_SCOPE_NODE_VIEWS,
    )
    ctx = make_analytic_query_context(
        shell_turn,
        TurnAnalyticsOptions(),
        load_turn=services.load_turn,
        export_services={FLEET_ANALYTIC_ID: services, SCORES_ANALYTIC_ID: scores},
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
    )
    orchestrator = ComputeOrchestrator(compute_registry={})
    return _Game(
        player_id=player_id,
        turns=turns,
        ctx=ctx,
        rows=rows,
        fleet=fleet,
        scheduler=scheduler,
        orchestrator=orchestrator,
        invalidation=InferenceInvalidationService(
            rows,
            scheduler,
            stored_turn_facts=SettingsOnlyTurnFacts(turn_settings),
            fleet_persistence=fleet,
            orchestrator=lambda: orchestrator,
        ),
    )


@pytest.mark.parametrize("backfill_row", ["absent", "live", "complete"])
@pytest.mark.parametrize(
    ("backfill_enabled", "on_walk", "stays_final"),
    [
        pytest.param(False, False, True, id="setting off, turn open"),
        pytest.param(True, True, True, id="setting on, on the walk"),
        pytest.param(True, False, False, id="setting on, off the walk"),
    ],
)
def test_the_window_does_not_depend_on_the_backfill_row(
    backfill_row: BackfillRowState, backfill_enabled: bool, on_walk: bool, stays_final: bool
):
    game = _game()
    if backfill_enabled:
        enable_backfill_earlier_turns(game.ctx)
    if backfill_row == "live":
        game.hold_backfill_row_mid_solve()
    elif backfill_row == "complete":
        game.rows.put_row_without_notify(
            GAME_ID, PERSPECTIVE, BACKFILL_TURN, game.player_id, BACKFILL_ROW
        )
    game.complete_row(FIRST_RELIABLE_TURN, ROW_N)
    game.materialize_fleet()

    assert game.fleet_is_final()
    assert game.builds(BACKFILL_TURN) == [["row_n_window"]]
    assert game.builds(FIRST_RELIABLE_TURN) == [["row_n_reported"]]

    if not backfill_enabled:
        game.open_backfill_turn()
    game.complete_row(BACKFILL_TURN, BACKFILL_ROW, on_walk=on_walk)

    assert game.fleet_is_final() is stays_final
    if not stays_final:
        game.materialize_fleet()
        assert game.fleet_is_final()
    assert game.builds(BACKFILL_TURN) == [["row_n_window"]]
    assert game.builds(FIRST_RELIABLE_TURN) == [["row_n_reported"]]


@pytest.mark.parametrize(
    "row_n",
    [
        pytest.param(
            _row("row_n_reported", _target(REPORTED_HOST_TURN, "row_n_reported")),
            id="targets without the window",
        ),
        pytest.param(_row("row_n_reported"), id="no targets"),
    ],
)
def test_the_window_stays_unrefined_when_row_n_holds_no_result_for_it(
    row_n: PersistedInferenceRow,
):
    game = _game()
    game.complete_row(BACKFILL_TURN, BACKFILL_ROW)
    game.complete_row(FIRST_RELIABLE_TURN, row_n)
    game.materialize_fleet()

    assert game.fleet_is_final()
    assert game.builds(BACKFILL_TURN) == [[]]
    assert game.builds(FIRST_RELIABLE_TURN) == [["row_n_reported"]]


def test_a_time_limited_window_shows_what_row_n_held():
    game = _game()
    game.complete_row(BACKFILL_TURN, BACKFILL_ROW)
    game.complete_row(
        FIRST_RELIABLE_TURN,
        _row(
            "row_n_reported",
            _target(WINDOW_HOST_TURN, "row_n_window", status=STATUS_TIME_LIMITED),
            _target(REPORTED_HOST_TURN, "row_n_reported"),
        ),
    )
    game.materialize_fleet()

    assert game.fleet_is_final()
    assert game.builds(BACKFILL_TURN) == [["row_n_window"]]


def test_a_five_turn_start_reads_the_window_from_the_host_turn_before_the_reported_one(
    sample_turn: TurnInfo,
):
    score = replace(sample_turn.scores[0], turn=5)
    turn = turn_with_scoreboard(sample_turn, turn_number=5, acceleratedturns=5, scores=[score])
    rows = InferenceRowPersistenceService(MemoryAssetBackend(initial={}))
    rows.put_row_without_notify(
        GAME_ID,
        PERSPECTIVE,
        5,
        score.ownerid,
        _row("host_turn_4", _target(3, "host_turn_3"), _target(4, "host_turn_4")),
    )
    support = FleetInferenceSupport(
        scores_services=scores_export_context(
            fleet_persistence=None,
            persistence=rows,
            turn_settings=fixed_turn_settings(turn.settings),
        )
    )

    held = support.held_inference_for_turn(
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        player_id=score.ownerid,
        turn=turn,
        load_turn={5: turn}.get,
    )

    assert held.window is not None
    assert _combo_ids(held.window.solutions) == ["host_turn_3"]
    assert _combo_ids(held.row.solutions) == ["host_turn_4"]


def _halted_row_n(game: _Game, *, segments_finished: int) -> PersistedInferenceRow:
    """Solve row N, halt it once that many segments are finished, and store-encode the result.

    At least one tier step runs, so a halt during the window follows its admission.
    """
    turn = game.turns[FIRST_RELIABLE_TURN]
    plan = build_inference_row_plan(
        score=next(score for score in turn.scores if score.ownerid == game.player_id),
        turn=turn,
        player_id=game.player_id,
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        prior_fleet=PriorTurnFleetTorpResolution(overlay=None, input_status="not_applicable"),
        search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
    )
    run = new_tier_row_run(plan.session, orchestration=plan.orchestration)
    register_row_run(run, precedence=ClaimPrecedence.BACKGROUND)
    while True:
        step = run_scores_tier_solve({"runId": run.run_id})
        if step.outcome != "continue":
            row_complete = step.payload["rowComplete"]
            return persisted_inference_row_from_wire_complete(
                row_complete_to_complete_wire_event(row_complete)
            )
        assert run.ladder.orchestration is not None
        if run.ladder.orchestration.current_segment_index >= segments_finished:
            run.session.cancel_token.cancel()


@pytest.mark.parametrize(
    ("player_id", "ship_class", "segments_finished"),
    [
        pytest.param(WARSHIP_PLAYER_ID, "warship", 0, id="during the window"),
        pytest.param(FREIGHTER_PLAYER_ID, "freighter", 1, id="after the window"),
    ],
)
def test_a_halted_row_n_shows_the_window_builds_it_held(
    player_id: int, ship_class: FleetShipClass, segments_finished: int
):
    game = _game(player_id)
    halted = _halted_row_n(game, segments_finished=segments_finished)
    assert halted.status == STATUS_STOPPED
    assert halted.host_turn_targets is not None
    [window] = [
        target for target in halted.host_turn_targets if target.host_turn == WINDOW_HOST_TURN
    ]
    game.complete_row(BACKFILL_TURN, BACKFILL_ROW)
    game.complete_row(FIRST_RELIABLE_TURN, halted)
    game.materialize_fleet()

    assert game.fleet_is_final()
    [window_builds] = game.builds(BACKFILL_TURN, ship_class)
    assert window_builds
    assert set(window_builds) <= set(_combo_ids(window.solutions))
