"""The reported host turn solves with the ships the accelerated window's solutions built."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.fleet.types import FleetShipRecord
from api.analytics.military_score_inference.accelerated_segment_result import (
    AcceleratedSegmentResult,
)
from api.analytics.military_score_inference.accelerated_window_fleet import (
    prior_fleet_for_segment,
)
from api.analytics.military_score_inference.fleet_torp_overlay import FleetTorpOverlay
from api.analytics.military_score_inference.inference_accelerated import (
    solve_accelerated_segments,
)
from api.analytics.military_score_inference.inference_stream_domain_events import RowComplete
from api.analytics.military_score_inference.inference_stream_rows import build_inference_row_plan
from api.analytics.military_score_inference.models import (
    InferenceResult,
    InferenceSolution,
    InferenceSolutionShipBuild,
)
from api.analytics.military_score_inference.prior_turn_fleet_resolution import (
    PriorTurnFleetTorpResolution,
)
from api.analytics.military_score_inference.ship_build_combos import GENERIC_FREIGHTER_COMBO_ID
from api.analytics.military_score_inference.solver import STATUS_EXACT
from api.analytics.military_score_inference.uncharacterized_roster import (
    STATUS_UNCHARACTERIZED_ROSTER,
)
from api.analytics.scores.compute_orchestration import run_scores_tier_solve
from api.analytics.scores.tier_row_run_registry import (
    ClaimPrecedence,
    get_row_run,
    new_tier_row_run,
    register_row_run,
)
from api.models.game import TurnInfo
from api.models.player import Score

from tests import scoreboard_691384_fixtures as game_691384
from tests.accelerated_segment_helpers import TWO_SEGMENTS, split_orchestration
from tests.fixtures.military_score_inference import _observation
from tests.scores_ladder_helpers import ShellLadder, finish_ladder

pytestmark = pytest.mark.usefixtures("no_scores_row_runs")

WINDOW, REPORTED_HOST_TURN = TWO_SEGMENTS
SPLIT_SEGMENTS = (replace(WINDOW, warship_delta=1, freighter_delta=0), REPORTED_HOST_TURN)


def _not_applicable(*records: FleetShipRecord) -> PriorTurnFleetTorpResolution:
    return PriorTurnFleetTorpResolution(
        overlay=None, input_status="not_applicable", records=records or None
    )


def _row_score(turn: TurnInfo, player_id: int) -> Score:
    return next(row for row in turn.scores if row.ownerid == player_id)


def _solution(objective_value: int, *ship_builds: InferenceSolutionShipBuild) -> InferenceSolution:
    return InferenceSolution(objective_value=objective_value, actions=(), ship_builds=ship_builds)


def _warship(torp_id: int) -> InferenceSolutionShipBuild:
    return InferenceSolutionShipBuild(
        combo_id=f"warship_{torp_id}",
        label=f"Warship {torp_id}",
        count=1,
        torp_id=torp_id,
        launcher_count=2,
    )


def _refused_window() -> AcceleratedSegmentResult:
    solved = _solved_window()
    refusal = InferenceResult(status=STATUS_UNCHARACTERIZED_ROSTER, solutions=(), diagnostics={})
    return replace(solved, result=refusal)


def _solved_window(
    *solutions: InferenceSolution, warship_delta: int = 1
) -> AcceleratedSegmentResult:
    return AcceleratedSegmentResult(
        segment=replace(WINDOW, warship_delta=warship_delta),
        observation=_observation(),
        result=InferenceResult(status=STATUS_EXACT, solutions=solutions, diagnostics={}),
        catalog=None,
        problem=None,
        policy_steps_attempted=[],
        step_diagnostics=[],
    )


FREIGHTER = InferenceSolutionShipBuild(
    combo_id=GENERIC_FREIGHTER_COMBO_ID, label="Freighter", count=1
)


@pytest.mark.parametrize("base", [None, _not_applicable()], ids=["no base", "not applicable"])
@pytest.mark.parametrize(
    "solved_segments",
    [
        pytest.param([], id="nothing solved"),
        pytest.param([_solved_window()], id="window without solutions"),
        pytest.param([_refused_window()], id="refused window"),
        pytest.param([_solved_window(_solution(0, FREIGHTER))], id="only freighters built"),
        pytest.param(
            [_solved_window(_solution(0, _warship(4)), warship_delta=0)], id="no warship gained"
        ),
    ],
)
def test_without_window_warships_the_segment_keeps_its_base(sample_turn, base, solved_segments):
    assert prior_fleet_for_segment(base, solved_segments, solve_turn=sample_turn) is base


def test_a_disabled_overlay_stays_disabled(sample_turn):
    base = replace(_not_applicable(), overlay=FleetTorpOverlay.disabled())
    solved = [_solved_window(_solution(0, _warship(4)))]

    assert prior_fleet_for_segment(base, solved, solve_turn=sample_turn) is base


@pytest.mark.parametrize(
    "base",
    [
        None,
        _not_applicable(),
        PriorTurnFleetTorpResolution(overlay=None, input_status="applied", records=()),
        PriorTurnFleetTorpResolution(
            overlay=None,
            input_status="applied",
            records=(FleetShipRecord(record_id="ledger ship"),),
        ),
    ],
    ids=["no base", "no loaded fleet", "loaded empty fleet", "loaded fleet"],
)
def test_window_warships_give_belief_set_and_max_tech_but_not_records(sample_turn, base):
    torpedo = sample_turn.torpedos[0]
    solved = [_solved_window(_solution(0, _warship(torpedo.id)))]

    prior_fleet = prior_fleet_for_segment(base, solved, solve_turn=sample_turn)

    assert prior_fleet.overlay.belief_set.torp_ids == {torpedo.id}
    assert prior_fleet.prior_fleet_max_tech_for_admission() == {"launchers": torpedo.techlevel}
    assert prior_fleet.input_status == "applied"
    assert prior_fleet.records == (None if base is None else base.records)


def test_window_evidence_replaces_the_bases_own(sample_turn):
    base = PriorTurnFleetTorpResolution(
        overlay=FleetTorpOverlay.from_torp_ids({8}),
        input_status="applied",
        max_tech_by_axis={"hulls": 10},
    )
    solved = [_solved_window(_solution(0, _warship(4)))]

    prior_fleet = prior_fleet_for_segment(base, solved, solve_turn=sample_turn)

    assert prior_fleet.overlay.belief_set.torp_ids == {4}
    assert "hulls" not in prior_fleet.max_tech_by_axis


def test_an_unlikely_window_launcher_has_mass_but_is_not_believed(sample_turn):
    solved = [_solved_window(_solution(-100, _warship(4)), _solution(-400, _warship(8)))]

    overlay = prior_fleet_for_segment(None, solved, solve_turn=sample_turn).overlay

    assert overlay.belief_set.torp_ids == {4}
    assert 0 < overlay.belief_mass_for_torp_id(8) < 0.25


def test_every_window_warship_adds_its_launcher(sample_turn):
    solved = [_solved_window(_solution(0, _warship(4), _warship(8)), warship_delta=2)]

    overlay = prior_fleet_for_segment(None, solved, solve_turn=sample_turn).overlay

    assert overlay.belief_set.torp_ids == {4, 8}


# --- Both paths, with the tier steps and ladder results stubbed ---


@pytest.fixture
def every_ladder_builds_a_warship(monkeypatch) -> None:
    """Every finished ladder, batch or stream, results in one solution with one warship."""

    def finalize(*_args, **_kwargs):
        result = InferenceResult(
            status=STATUS_EXACT, solutions=(_solution(0, _warship(4)),), diagnostics={}
        )
        return result, None, None, [], []

    package = "api.analytics.military_score_inference"
    monkeypatch.setattr(f"{package}.policy_ladder.finalize_policy_ladder_result", finalize)
    monkeypatch.setattr(
        f"{package}.inference_stream_orchestration.finalize_policy_ladder_result", finalize
    )


def _start_split_row(ladder: ShellLadder) -> None:
    run = get_row_run(ladder.session.run_id)
    run.ladder = replace(
        run.ladder,
        orchestration=split_orchestration(
            ladder.sample_turn, _row_score(ladder.sample_turn, ladder.player_id), SPLIT_SEGMENTS
        ),
    )
    ladder.submit()


def _batch_segment_prior_fleets(
    ladder: ShellLadder, base: PriorTurnFleetTorpResolution, monkeypatch
) -> list[PriorTurnFleetTorpResolution | None]:
    prior_fleets: list[PriorTurnFleetTorpResolution | None] = []

    def tier_step(state, *_args, prior_fleet, **_kwargs) -> None:
        prior_fleets.append(prior_fleet)
        finish_ladder(state)

    monkeypatch.setattr(
        "api.analytics.military_score_inference.policy_ladder.run_policy_ladder_tier_step",
        tier_step,
    )
    solve_accelerated_segments(
        _row_score(ladder.sample_turn, ladder.player_id),
        ladder.sample_turn,
        SPLIT_SEGMENTS,
        prior_fleet=base,
    )
    return prior_fleets


@pytest.mark.usefixtures("every_ladder_builds_a_warship")
def test_batch_and_stream_give_the_reported_host_turn_the_same_prior_fleet(ladder, monkeypatch):
    first_wire, second_wire = _not_applicable(), _not_applicable()
    _start_split_row(ladder)

    assert ladder.run_tier_solving_with(first_wire, advance_ladder=finish_ladder) is first_wire
    stream_reported = ladder.run_tier_solving_with(second_wire)
    batch_window, batch_reported = _batch_segment_prior_fleets(ladder, first_wire, monkeypatch)

    assert batch_window is first_wire
    assert stream_reported.overlay.belief_set.torp_ids == {4}
    assert stream_reported == batch_reported
    assert ladder.session.prior_fleet is second_wire


@pytest.mark.usefixtures("every_ladder_builds_a_warship")
def test_a_restarted_ladders_window_gets_no_window_evidence(ladder):
    base = _not_applicable()
    _start_split_row(ladder)
    ladder.run_tier_solving_with(base, advance_ladder=finish_ladder)
    assert ladder.run_tier_solving_with(base) is not base

    ladder.change_mask()

    assert ladder.run_tier_solving_with(base) is base


# --- A real solve ---


def _solve_stream_row(turn: TurnInfo, player_id: int) -> RowComplete:
    """Solve a row with no prior fleet ledger to its terminal, one real tier step at a time."""
    plan = build_inference_row_plan(
        score=_row_score(turn, player_id),
        turn=turn,
        player_id=player_id,
        game_id=game_691384.GAME_ID,
        perspective=game_691384.PERSPECTIVE,
        prior_fleet=_not_applicable(),
    )
    run = new_tier_row_run(plan.session, orchestration=plan.orchestration)
    register_row_run(run, precedence=ClaimPrecedence.BACKGROUND)
    while (step := run_scores_tier_solve({"runId": run.run_id})).outcome == "continue":
        pass
    return step.payload["rowComplete"]


def test_691384_turn_3_player_2_loads_the_torpedoes_its_window_cruiser_fires():
    turn = game_691384.prior_turn_691384_with_player_2_components()
    mark_4 = next(torpedo for torpedo in turn.torpedos if torpedo.name == "Mark 4 Photon")

    row_complete = _solve_stream_row(turn, player_id=2)

    explanations = [
        (
            [(build.label, build.count) for build in solution.ship_builds],
            {action.action_id: action.count for action in solution.actions},
        )
        for solution in row_complete.result.solutions
    ]
    cruiser = (
        "Build Lizard Class Cruiser: 2x Transwarp Drive, 4x Heavy Blaster, "
        "3x Mark 4 Photon launchers"
    )
    assert ([(cruiser, 1)], {f"ship_torps_loaded_{mark_4.id}": 20}) in explanations
