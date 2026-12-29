"""Unit tests for homogeneous per-axis degrade → aggregate probe."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from functools import partial

import pytest
from api.analytics.military_score_inference import degrade_aggregate_probe as probe_mod
from api.analytics.military_score_inference import policy_ladder_tier_step as tier_step_mod
from api.analytics.military_score_inference.actions import ActionCatalog
from api.analytics.military_score_inference.clipped_solve import ClippedSolve
from api.analytics.military_score_inference.degrade_aggregate_probe import (
    PROBE_SOLVE_MAX_SECONDS,
    probe_degrade_aggregate_rewrites,
    torpedo_id_from_ship_torps_loaded_action_id,
)
from api.analytics.military_score_inference.inference_cancel import InferenceCancelToken
from api.analytics.military_score_inference.models import (
    CandidateAction,
    EffortSolveClip,
    InferenceObservation,
    InferenceSolution,
    InferenceSolutionAction,
    InferenceSolutionShipBuild,
    ShipBuildCombo,
    WallSolveClip,
)
from api.analytics.military_score_inference.policy_ladder_state import PolicyLadderState
from api.analytics.military_score_inference.policy_ladder_tier_budget import (
    TierStepRun,
    TierStopKind,
)
from api.analytics.military_score_inference.scoring import loaded_ship_torpedo_score_delta_2x
from api.analytics.military_score_inference.search_effort import (
    InferenceSearchHangFuse,
    SearchEffortLimits,
)
from api.analytics.military_score_inference.ship_build_combos import (
    ship_build_combo_id,
    ship_build_combo_label,
)
from api.analytics.military_score_inference.tier_policy import (
    resolve_search_effort_limits,
    resolve_tier_policies,
)
from api.concepts.scoreboard_deltas import ScoreboardDeltaSource
from api.concepts.ship_build_military import (
    ship_build_military_score_delta_2x,
    ship_construction_score_delta_2x,
)
from api.models.components import Beam, Engine, Hull, Torpedo
from api.models.game import TurnInfo
from api.models.search_effort_level import SearchEffortLevel

from tests.search_clock_helpers import install_search_clock


def _hull(
    *,
    hull_id: int = 70,
    name: str = "Lizard Cruiser",
    beams: int = 4,
    launchers: int = 3,
    engines: int = 2,
    techlevel: int = 5,
    cost: int = 180,
) -> Hull:
    return Hull(
        id=hull_id,
        name=name,
        tritanium=40,
        duranium=20,
        molybdenum=10,
        fueltank=200,
        crew=100,
        engines=engines,
        mass=120,
        techlevel=techlevel,
        cargo=50,
        fighterbays=0,
        launchers=launchers,
        beams=beams,
        cancloak=False,
        cost=cost,
        special="",
        description="",
        advantage=0,
        isbase=False,
        dur=0,
        tri=0,
        mol=0,
        mc=0,
        parentid=0,
        academy=False,
    )


def _engine(*, engine_id: int, tech: int, cost: int, name: str | None = None) -> Engine:
    return Engine(
        id=engine_id,
        name=name or f"Engine T{tech}",
        cost=cost,
        tritanium=0,
        duranium=0,
        molybdenum=0,
        techlevel=tech,
        warp1=0,
        warp2=0,
        warp3=0,
        warp4=0,
        warp5=0,
        warp6=0,
        warp7=0,
        warp8=0,
        warp9=0,
    )


def _beam(*, beam_id: int, tech: int, cost: int, name: str | None = None) -> Beam:
    return Beam(
        id=beam_id,
        name=name or f"Beam T{tech}",
        cost=cost,
        tritanium=0,
        duranium=0,
        molybdenum=0,
        mass=1,
        techlevel=tech,
        crewkill=1,
        damage=1,
    )


def _torpedo(
    *,
    torp_id: int,
    tech: int,
    launchercost: int,
    torpedocost: int,
    name: str | None = None,
) -> Torpedo:
    return Torpedo(
        id=torp_id,
        fullid=torp_id,
        name=name or f"Torp T{tech}",
        torpedocost=torpedocost,
        launchercost=launchercost,
        tritanium=0,
        duranium=0,
        molybdenum=0,
        mass=1,
        techlevel=tech,
        crewkill=1,
        damage=1,
        combatrange=300,
    )


def _minimal_turn(
    *,
    hulls: list[Hull],
    engines: list[Engine],
    beams: list[Beam],
    torpedos: list[Torpedo],
) -> TurnInfo:
    import json
    from pathlib import Path

    from api.serialization.turn import turn_info_from_json

    assets = Path(__file__).resolve().parent.parent / "api" / "storage" / "assets"
    base = turn_info_from_json(json.loads((assets / "turn_sample.json").read_text()))
    return replace(
        base,
        hulls=tuple(hulls),
        engines=tuple(engines),
        beams=tuple(beams),
        torpedos=tuple(torpedos),
    )


def _combo(
    hull: Hull,
    engine: Engine,
    beam: Beam | None,
    torpedo: Torpedo | None,
    *,
    beam_count: int,
    launcher_count: int,
    probability_weight: int = 50,
) -> ShipBuildCombo:
    score = ship_build_military_score_delta_2x(
        hull,
        engine,
        beam,
        torpedo,
        beam_count=beam_count,
        launcher_count=launcher_count,
    )
    combo_id = ship_build_combo_id(
        hull_id=hull.id,
        engine_id=engine.id,
        beam_id=beam.id if beam is not None else None,
        torp_id=torpedo.id if torpedo is not None else None,
        beam_count=beam_count,
        launcher_count=launcher_count,
    )
    label = ship_build_combo_label(
        hull,
        engine,
        beam,
        torpedo,
        beam_count=beam_count,
        launcher_count=launcher_count,
    )
    return ShipBuildCombo(
        combo_id=combo_id,
        hull_id=hull.id,
        engine_id=engine.id,
        beam_id=beam.id if beam is not None else None,
        torp_id=torpedo.id if torpedo is not None else None,
        beam_count=beam_count,
        launcher_count=launcher_count,
        labels=(label,),
        score_delta_2x=score,
        warship_delta=1,
        freighter_delta=0,
        upper_bound=2,
        probability_weight=probability_weight,
    )


def _ammo_action(*, torp_id: int, torpedocost: int, upper: int = 40) -> CandidateAction:
    score = loaded_ship_torpedo_score_delta_2x(torpedocost, count=1)
    return CandidateAction(
        id=f"ship_torps_loaded_{torp_id}",
        label=f"Load Mark ammo {torp_id}",
        score_delta_2x=score,
        upper_bound=upper,
    )


def _ship_build_from_combo(combo: ShipBuildCombo, *, count: int = 1) -> InferenceSolutionShipBuild:
    return InferenceSolutionShipBuild(
        combo_id=combo.combo_id,
        label=combo.labels[0],
        count=count,
        hull_id=combo.hull_id,
        engine_id=combo.engine_id,
        beam_id=combo.beam_id,
        torp_id=combo.torp_id,
        beam_count=combo.beam_count,
        launcher_count=combo.launcher_count,
    )


def _catalog(
    *,
    combos: list[ShipBuildCombo],
    actions: list[CandidateAction],
) -> ActionCatalog:
    return ActionCatalog(
        aggregate_actions=tuple(actions),
        ship_build_combos=tuple(combos),
        probability_buckets_by_action_id={},
        policy_step_id="admit_ship_torpedoes",
        policy_step_index=4,
    )


def _observation(*, military_delta_2x: int, warship_delta: int = 1) -> InferenceObservation:
    return InferenceObservation(
        player_id=2,
        turn=9,
        military_delta_2x=military_delta_2x,
        warship_delta=warship_delta,
        freighter_delta=0,
        priority_point_delta=0,
        starbases_owned=3,
        is_after_ship_limit=False,
        scoreboard_delta_source=ScoreboardDeltaSource.REPORTED_CHANGE_FIELDS,
    )


def test_torpedo_id_parser() -> None:
    assert torpedo_id_from_ship_torps_loaded_action_id("ship_torps_loaded_6") == 6
    assert torpedo_id_from_ship_torps_loaded_action_id("planet_defense_posts_added_total") is None


def test_single_ship_beam_degrade_funds_exact_ammo_count() -> None:
    high = _beam(beam_id=10, tech=5, cost=100, name="Disruptor")
    low = _beam(beam_id=1, tech=1, cost=0, name="Laser")
    engine = _engine(engine_id=1, tech=1, cost=1)
    torp = _torpedo(torp_id=6, tech=5, launchercost=20, torpedocost=35, name="Mark 4")
    hull = _hull(beams=1, launchers=0, engines=1)
    high_combo = _combo(hull, engine, high, None, beam_count=1, launcher_count=0)
    low_combo = _combo(hull, engine, low, None, beam_count=1, launcher_count=0)
    action = _ammo_action(torp_id=6, torpedocost=35)
    assert action.score_delta_2x == 100
    assert high_combo.score_delta_2x - low_combo.score_delta_2x == 200

    military = high_combo.score_delta_2x
    catalog = _catalog(combos=[high_combo, low_combo], actions=[action])
    turn = _minimal_turn(hulls=[hull], engines=[engine], beams=[high, low], torpedos=[torp])
    held = InferenceSolution(
        objective_value=-50,
        actions=(),
        ship_builds=(_ship_build_from_combo(high_combo),),
    )
    observation = _observation(military_delta_2x=military)

    rewrites = probe_degrade_aggregate_rewrites(
        [held],
        turn=turn,
        observation=observation,
        catalog=catalog,
    )
    assert len(rewrites) == 1
    rewrite = rewrites[0]
    assert rewrite.actions[0].action_id == "ship_torps_loaded_6"
    assert rewrite.actions[0].count == 2
    assert rewrite.ship_builds[0].combo_id == low_combo.combo_id
    assert not rewrite.ship_builds[0].combo_id.startswith("degrade_probe:")
    assert low_combo.score_delta_2x + action.score_delta_2x * rewrite.actions[0].count == military


def test_two_ship_gap_funding() -> None:
    high = _beam(beam_id=10, tech=5, cost=50, name="Heavy")
    low = _beam(beam_id=1, tech=1, cost=0, name="Light")
    engine = _engine(engine_id=1, tech=1, cost=1)
    torp = _torpedo(torp_id=6, tech=5, launchercost=20, torpedocost=35)
    hull_a = _hull(hull_id=70, name="LCC", beams=1, launchers=0, engines=1)
    hull_b = _hull(hull_id=47, name="Eros", beams=1, launchers=0, engines=1)
    high_a = _combo(hull_a, engine, high, None, beam_count=1, launcher_count=0)
    low_a = _combo(hull_a, engine, low, None, beam_count=1, launcher_count=0)
    high_b = _combo(hull_b, engine, high, None, beam_count=1, launcher_count=0)
    low_b = _combo(hull_b, engine, low, None, beam_count=1, launcher_count=0)
    action = _ammo_action(torp_id=6, torpedocost=35)
    military = high_a.score_delta_2x + high_b.score_delta_2x
    catalog = _catalog(
        combos=[high_a, low_a, high_b, low_b],
        actions=[action],
    )
    turn = _minimal_turn(
        hulls=[hull_a, hull_b],
        engines=[engine],
        beams=[high, low],
        torpedos=[torp],
    )
    held = InferenceSolution(
        objective_value=0,
        actions=(),
        ship_builds=(
            _ship_build_from_combo(high_a),
            _ship_build_from_combo(high_b),
        ),
    )
    rewrites = probe_degrade_aggregate_rewrites(
        [held],
        turn=turn,
        observation=_observation(military_delta_2x=military, warship_delta=2),
        catalog=catalog,
    )
    assert rewrites
    rewrite = rewrites[0]
    assert rewrite.actions[0].count == 2
    assert {sb.combo_id for sb in rewrite.ship_builds} == {low_a.combo_id, low_b.combo_id}


def test_lizard_shaped_lcc_eros_launcher_degrade_funds_mk4_ammo() -> None:
    high_tube = _torpedo(torp_id=10, tech=10, launchercost=100, torpedocost=50, name="Heavy Tube")
    mk4 = _torpedo(torp_id=6, tech=5, launchercost=0, torpedocost=35, name="Mark 4 Photon")
    engine = _engine(engine_id=1, tech=6, cost=10, name="Transwarp")
    beam = _beam(beam_id=5, tech=5, cost=10, name="Disruptor")
    lcc = _hull(hull_id=70, name="Lizard Class Cruiser", beams=4, launchers=3, engines=2)
    eros = _hull(hull_id=47, name="Eros Class", beams=2, launchers=0, engines=1)
    held_lcc = _combo(lcc, engine, beam, high_tube, beam_count=4, launcher_count=1)
    rewritten_lcc = _combo(lcc, engine, beam, mk4, beam_count=4, launcher_count=1)
    eros_combo = _combo(eros, engine, beam, None, beam_count=2, launcher_count=0)
    action = _ammo_action(torp_id=6, torpedocost=35)
    military = held_lcc.score_delta_2x + eros_combo.score_delta_2x
    catalog = _catalog(
        combos=[held_lcc, rewritten_lcc, eros_combo],
        actions=[action],
    )
    turn = _minimal_turn(
        hulls=[lcc, eros],
        engines=[engine],
        beams=[beam],
        torpedos=[high_tube, mk4],
    )
    held = InferenceSolution(
        objective_value=-100,
        actions=(),
        ship_builds=(
            _ship_build_from_combo(held_lcc),
            _ship_build_from_combo(eros_combo),
        ),
    )
    rewrites = probe_degrade_aggregate_rewrites(
        [held],
        turn=turn,
        observation=_observation(military_delta_2x=military, warship_delta=2),
        catalog=catalog,
    )
    assert rewrites
    rewrite = rewrites[0]
    assert rewrite.actions[0].action_id == "ship_torps_loaded_6"
    assert rewrite.actions[0].count >= 1
    assert rewrite.ship_builds[0].combo_id == rewritten_lcc.combo_id
    assert all(not sb.combo_id.startswith("degrade_probe:") for sb in rewrite.ship_builds)


def test_noop_when_no_tech_le_downgrade_funds_aggregate() -> None:
    only = _beam(beam_id=10, tech=5, cost=100)
    engine = _engine(engine_id=1, tech=1, cost=1)
    torp = _torpedo(torp_id=6, tech=5, launchercost=20, torpedocost=35)
    hull = _hull(beams=1, launchers=0, engines=1)
    combo = _combo(hull, engine, only, None, beam_count=1, launcher_count=0)
    action = _ammo_action(torp_id=6, torpedocost=35)
    catalog = _catalog(combos=[combo], actions=[action])
    turn = _minimal_turn(hulls=[hull], engines=[engine], beams=[only], torpedos=[torp])
    held = InferenceSolution(
        objective_value=0,
        actions=(),
        ship_builds=(_ship_build_from_combo(combo),),
    )
    rewrites = probe_degrade_aggregate_rewrites(
        [held],
        turn=turn,
        observation=_observation(military_delta_2x=combo.score_delta_2x),
        catalog=catalog,
    )
    assert rewrites == []


def test_rejects_rewrite_when_catalog_combo_missing() -> None:
    """Degrade target not in catalog must not emit synthetic combo ids."""
    high = _beam(beam_id=10, tech=5, cost=100)
    low = _beam(beam_id=1, tech=1, cost=0)
    engine = _engine(engine_id=1, tech=1, cost=1)
    torp = _torpedo(torp_id=6, tech=5, launchercost=20, torpedocost=35)
    hull = _hull(beams=1, launchers=0, engines=1)
    high_combo = _combo(hull, engine, high, None, beam_count=1, launcher_count=0)
    # Intentionally omit low_combo from catalog.
    action = _ammo_action(torp_id=6, torpedocost=35)
    catalog = _catalog(combos=[high_combo], actions=[action])
    turn = _minimal_turn(hulls=[hull], engines=[engine], beams=[high, low], torpedos=[torp])
    # Eligible beams come from catalog only -- low is absent, so no variants.
    # Force a path where turn has low but catalog does not: still no rewrite.
    held = InferenceSolution(
        objective_value=0,
        actions=(),
        ship_builds=(_ship_build_from_combo(high_combo),),
    )
    rewrites = probe_degrade_aggregate_rewrites(
        [held],
        turn=turn,
        observation=_observation(military_delta_2x=high_combo.score_delta_2x),
        catalog=catalog,
    )
    assert rewrites == []


def test_skips_solutions_that_already_have_aggregates() -> None:
    high = _beam(beam_id=10, tech=5, cost=100)
    low = _beam(beam_id=1, tech=1, cost=0)
    engine = _engine(engine_id=1, tech=1, cost=1)
    torp = _torpedo(torp_id=6, tech=5, launchercost=20, torpedocost=35)
    hull = _hull(beams=1, launchers=0, engines=1)
    high_combo = _combo(hull, engine, high, None, beam_count=1, launcher_count=0)
    low_combo = _combo(hull, engine, low, None, beam_count=1, launcher_count=0)
    action = _ammo_action(torp_id=6, torpedocost=35)
    pd = CandidateAction(
        id="planet_defense_posts_added_total",
        label="PD",
        score_delta_2x=11,
        upper_bound=100,
    )
    catalog = _catalog(combos=[high_combo, low_combo], actions=[action, pd])
    turn = _minimal_turn(hulls=[hull], engines=[engine], beams=[high, low], torpedos=[torp])
    held = InferenceSolution(
        objective_value=0,
        actions=(InferenceSolutionAction(action_id=pd.id, label=pd.label, count=1),),
        ship_builds=(_ship_build_from_combo(high_combo),),
    )
    assert (
        probe_degrade_aggregate_rewrites(
            [held],
            turn=turn,
            observation=_observation(
                military_delta_2x=high_combo.score_delta_2x + pd.score_delta_2x
            ),
            catalog=catalog,
        )
        == []
    )


def test_homogeneous_axis_emits_single_beam_id_per_ship() -> None:
    high = _beam(beam_id=10, tech=5, cost=100)
    mid = _beam(beam_id=5, tech=3, cost=40)
    low = _beam(beam_id=1, tech=1, cost=0)
    engine = _engine(engine_id=1, tech=1, cost=1)
    torp = _torpedo(torp_id=6, tech=5, launchercost=20, torpedocost=35)
    hull = _hull(beams=4, launchers=0, engines=1)
    combos = [
        _combo(hull, engine, beam, None, beam_count=4, launcher_count=0)
        for beam in (high, mid, low)
    ]
    action = _ammo_action(torp_id=6, torpedocost=35)
    military = combos[0].score_delta_2x
    catalog = _catalog(combos=combos, actions=[action])
    turn = _minimal_turn(hulls=[hull], engines=[engine], beams=[high, mid, low], torpedos=[torp])
    held = InferenceSolution(
        objective_value=0,
        actions=(),
        ship_builds=(_ship_build_from_combo(combos[0]),),
    )
    rewrites = probe_degrade_aggregate_rewrites(
        [held],
        turn=turn,
        observation=_observation(military_delta_2x=military),
        catalog=catalog,
    )
    assert rewrites
    for rewrite in rewrites:
        for ship_build in rewrite.ship_builds:
            assert ship_build.beam_id in {high.id, mid.id, low.id}
            assert ship_build.beam_count == 4
            assert not ship_build.combo_id.startswith("degrade_probe:")


class _ProbeBudget:
    """Injectable stop/remaining that counts granted solve caps (no real sleep)."""

    def __init__(self, *, max_solves: int, solve_cap: float = PROBE_SOLVE_MAX_SECONDS) -> None:
        self._granted = 0
        self._max_solves = max_solves
        self._solve_cap = solve_cap
        self.solve_time_caps: list[float] = []

    def should_stop(self) -> bool:
        return self._granted >= self._max_solves

    def remaining_seconds(self) -> float:
        if self._granted >= self._max_solves:
            return 0.0
        self._granted += 1
        self.solve_time_caps.append(self._solve_cap)
        return self._solve_cap


def _beam_degrade_fixture() -> tuple[
    list[InferenceSolution],
    TurnInfo,
    InferenceObservation,
    ActionCatalog,
]:
    high = _beam(beam_id=10, tech=5, cost=100, name="Disruptor")
    low = _beam(beam_id=1, tech=1, cost=0, name="Laser")
    engine = _engine(engine_id=1, tech=1, cost=1)
    torp_a = _torpedo(torp_id=6, tech=5, launchercost=20, torpedocost=35, name="Mark 4")
    torp_b = _torpedo(torp_id=7, tech=6, launchercost=20, torpedocost=35, name="Mark 5")
    hull = _hull(beams=1, launchers=0, engines=1)
    high_combo = _combo(hull, engine, high, None, beam_count=1, launcher_count=0)
    low_combo = _combo(hull, engine, low, None, beam_count=1, launcher_count=0)
    actions = [
        _ammo_action(torp_id=6, torpedocost=35),
        _ammo_action(torp_id=7, torpedocost=35),
    ]
    catalog = _catalog(combos=[high_combo, low_combo], actions=actions)
    turn = _minimal_turn(
        hulls=[hull],
        engines=[engine],
        beams=[high, low],
        torpedos=[torp_a, torp_b],
    )
    held = InferenceSolution(
        objective_value=-50,
        actions=(),
        ship_builds=(_ship_build_from_combo(high_combo),),
    )
    observation = _observation(military_delta_2x=high_combo.score_delta_2x)
    return [held], turn, observation, catalog


def _effort_run(*, allowance: float) -> TierStepRun:
    return TierStepRun.for_effort(
        PolicyLadderState(policy_steps=()),
        cancel_token=None,
        allowance=allowance,
        reserved_for_later=0.0,
        spendable=allowance,
        row_effort_allowance=allowance,
        hang_fuse_seconds=50.0,
    )


class _FixedCostSolves:
    """Real solves of a fixed cost, on a clock that only they advance."""

    def __init__(
        self,
        monkeypatch,
        *,
        effort: float,
        wall_seconds: float,
        during_solve: Callable[[], None] = lambda: None,
    ) -> None:
        self.count = 0
        solver_class = probe_mod.cp_model.CpSolver
        real_solve = solver_class.solve

        def solve(solver, *args):
            self.count += 1
            during_solve()
            return real_solve(solver, *args)

        monkeypatch.setattr(solver_class, "solve", solve)
        monkeypatch.setattr(solver_class, "deterministic_time", property(lambda _solver: effort))
        install_search_clock(monkeypatch, lambda: self.count * wall_seconds)


def test_probe_returns_empty_when_should_stop_before_any_solve() -> None:
    helds, turn, observation, catalog = _beam_degrade_fixture()
    budget = _ProbeBudget(max_solves=0)
    rewrites = probe_degrade_aggregate_rewrites(
        helds,
        turn=turn,
        observation=observation,
        catalog=catalog,
        should_stop=budget.should_stop,
        remaining_seconds=budget.remaining_seconds,
    )
    assert rewrites == []
    assert budget.solve_time_caps == []


def test_probe_stops_after_budget_grants_one_solve() -> None:
    helds, turn, observation, catalog = _beam_degrade_fixture()
    unlimited = probe_degrade_aggregate_rewrites(
        helds,
        turn=turn,
        observation=observation,
        catalog=catalog,
    )
    assert len(unlimited) >= 2

    budget = _ProbeBudget(max_solves=1)
    rewrites = probe_degrade_aggregate_rewrites(
        helds,
        turn=turn,
        observation=observation,
        catalog=catalog,
        should_stop=budget.should_stop,
        remaining_seconds=budget.remaining_seconds,
    )
    assert len(rewrites) == 1
    assert budget.solve_time_caps == [PROBE_SOLVE_MAX_SECONDS]
    assert not rewrites[0].ship_builds[0].combo_id.startswith("degrade_probe:")


def test_probe_caps_inner_solve_to_remaining_seconds(monkeypatch) -> None:
    helds, turn, observation, catalog = _beam_degrade_fixture()
    short_cap = 0.05
    recorded_caps: list[float] = []
    original = probe_mod._solve_degrade_for_aggregate

    def _spy(*args, **kwargs):
        clip = kwargs["solve_clip"]
        assert isinstance(clip, WallSolveClip)
        recorded_caps.append(float(clip.max_time_in_seconds))
        return original(*args, **kwargs)

    monkeypatch.setattr(probe_mod, "_solve_degrade_for_aggregate", _spy)
    budget = _ProbeBudget(max_solves=1, solve_cap=short_cap)
    rewrites = probe_degrade_aggregate_rewrites(
        helds,
        turn=turn,
        observation=observation,
        catalog=catalog,
        should_stop=budget.should_stop,
        remaining_seconds=budget.remaining_seconds,
    )
    assert recorded_caps == [short_cap]
    assert short_cap < PROBE_SOLVE_MAX_SECONDS
    assert len(rewrites) <= 1


def test_probe_asks_effort_budget_for_deterministic_clip(monkeypatch) -> None:
    helds, turn, observation, catalog = _beam_degrade_fixture()
    recorded: list[object] = []
    thread_counts: list[int] = []
    original = probe_mod._solve_degrade_for_aggregate
    original_solve = probe_mod.cp_model.CpSolver.solve

    def _spy(*args, **kwargs):
        clip = kwargs["solve_clip"]
        recorded.append(clip)
        return original(*args, **kwargs)

    def _solve_and_record_thread_count(solver, model):
        thread_counts.append(solver.parameters.num_workers)
        return original_solve(solver, model)

    monkeypatch.setenv("MILITARY_SCORE_INFERENCE_NUM_SEARCH_WORKERS", "4")
    monkeypatch.setattr(probe_mod, "_solve_degrade_for_aggregate", _spy)
    monkeypatch.setattr(probe_mod.cp_model.CpSolver, "solve", _solve_and_record_thread_count)
    run = _effort_run(allowance=5.0)
    rewrites = probe_degrade_aggregate_rewrites(
        helds,
        turn=turn,
        observation=observation,
        catalog=catalog,
        search_budget=run,
        should_stop=lambda: len(recorded) >= 1,
    )
    assert recorded
    clip = recorded[0]
    assert isinstance(clip, EffortSolveClip)
    assert clip.max_deterministic_time == PROBE_SOLVE_MAX_SECONDS
    assert clip.hang_fuse_remaining == 50.0
    assert thread_counts == [1]
    assert len(rewrites) <= 1


def test_probe_charges_each_solve_to_the_step_and_the_row(monkeypatch) -> None:
    helds, turn, observation, catalog = _beam_degrade_fixture()
    solves = _FixedCostSolves(monkeypatch, effort=0.125, wall_seconds=2.0)
    run = _effort_run(allowance=5.0)

    probe_degrade_aggregate_rewrites(
        helds, turn=turn, observation=observation, catalog=catalog, search_budget=run
    )

    assert solves.count == 2
    assert run.remaining_allowance() == 4.75
    assert run.global_remaining_effort() == 4.75
    assert run.hang_fuse_remaining() == 46.0


def test_probe_charges_a_solve_that_finds_no_rewrite(monkeypatch) -> None:
    helds, turn, observation, catalog = _beam_degrade_fixture()
    unfundable = tuple(
        replace(action, score_delta_2x=action.score_delta_2x + 1)
        for action in catalog.aggregate_actions
    )
    _FixedCostSolves(monkeypatch, effort=0.125, wall_seconds=2.0)
    run = _effort_run(allowance=5.0)

    rewrites = probe_degrade_aggregate_rewrites(
        helds,
        turn=turn,
        observation=observation,
        catalog=replace(catalog, aggregate_actions=unfundable),
        search_budget=run,
    )

    assert rewrites == []
    assert run.remaining_allowance() == 4.75


@pytest.mark.parametrize(
    ("allowance", "status", "effort", "is_cut_off"),
    [
        pytest.param(5.0, probe_mod.cp_model.UNKNOWN, 0.25, False, id="stopped-by-the-slice"),
        pytest.param(0.125, probe_mod.cp_model.UNKNOWN, 0.03, True, id="stopped-by-the-tier"),
        pytest.param(0.125, probe_mod.cp_model.INFEASIBLE, 0.125, True, id="used-it-all"),
        pytest.param(0.125, probe_mod.cp_model.INFEASIBLE, 0.03, False, id="finished"),
    ],
)
def test_only_the_tiers_own_allowance_makes_a_probe_cut_the_search_off(
    monkeypatch, allowance, status, effort, is_cut_off
) -> None:
    helds, turn, observation, catalog = _beam_degrade_fixture()
    monkeypatch.setattr(
        probe_mod,
        "run_clipped_solve",
        lambda *_args: ClippedSolve(status=status, effort=effort, wall_seconds=0.0),
    )
    run = _effort_run(allowance=allowance)

    probe_degrade_aggregate_rewrites(
        helds, turn=turn, observation=observation, catalog=catalog, search_budget=run
    )

    assert run.state.search_effort_spent > 0
    assert run.state.search_cut_off is is_cut_off


def test_probe_stops_when_its_own_solves_use_up_the_allowance(monkeypatch) -> None:
    helds, turn, observation, catalog = _beam_degrade_fixture()
    solves = _FixedCostSolves(monkeypatch, effort=0.125, wall_seconds=2.0)
    run = _effort_run(allowance=0.125)

    probe_degrade_aggregate_rewrites(
        helds, turn=turn, observation=observation, catalog=catalog, search_budget=run
    )

    assert solves.count == 1
    assert run.peek_stop() is TierStopKind.TIER_TIME


def test_probe_does_not_charge_a_wall_budget(monkeypatch) -> None:
    helds, turn, observation, catalog = _beam_degrade_fixture()
    solves = _FixedCostSolves(monkeypatch, effort=0.125, wall_seconds=2.0)
    state = PolicyLadderState(policy_steps=())
    run = TierStepRun.for_wall(
        state,
        time_limit_seconds=None,
        cancel_token=None,
        budget_started_at=0.0,
        allowance_seconds=float("inf"),
        tier_started_at=0.0,
    )

    probe_degrade_aggregate_rewrites(
        helds, turn=turn, observation=observation, catalog=catalog, search_budget=run
    )

    assert solves.count == 2
    assert state.search_effort_spent == 0.0
    assert state.search_wall_seconds == 0.0


def _probe_tier_step(
    monkeypatch, *, search_effort: SearchEffortLimits | None
) -> tuple[PolicyLadderState, list[InferenceSolution], Callable[..., None]]:
    """A probing tier step over one held exact: its state, what it admits, and its runner."""
    helds, turn, observation, catalog = _beam_degrade_fixture()
    monkeypatch.setattr(
        tier_step_mod, "build_action_catalog_from_turn", lambda *_args, **_kwargs: catalog
    )
    state = PolicyLadderState(
        policy_steps=tuple(
            step for step in resolve_tier_policies() if step.run_degrade_aggregate_probe
        ),
        search_effort=search_effort,
        catalog=catalog,
        merged_solutions=helds,
        prior_combo_ids=frozenset(combo.combo_id for combo in catalog.ship_build_combos),
    )
    admitted: list[InferenceSolution] = []
    run_step = partial(
        tier_step_mod.run_policy_ladder_tier_step,
        state,
        observation,
        turn,
        prior_fleet=None,
        time_limit_seconds=None,
        on_admitted=admitted.append,
    )
    return state, admitted, run_step


BALANCED_LIMITS = resolve_search_effort_limits(SearchEffortLevel.BALANCED)


@pytest.mark.parametrize(
    ("search_effort", "time_limit_seconds"),
    [
        pytest.param(BALANCED_LIMITS, None, id="effort"),
        pytest.param(None, 10.0, id="wall"),
    ],
)
def test_tier_step_keeps_a_rewrite_whose_solve_used_up_the_allowance(
    monkeypatch, search_effort, time_limit_seconds
) -> None:
    solves = _FixedCostSolves(monkeypatch, effort=5.0, wall_seconds=10.0)
    state, admitted, run_step = _probe_tier_step(monkeypatch, search_effort=search_effort)
    held_before = list(state.merged_solutions)

    run_step(time_limit_seconds=time_limit_seconds)

    assert solves.count == 1
    assert len(admitted) == 1
    assert len(state.merged_solutions) == 2
    assert all(solution in state.merged_solutions for solution in held_before + admitted)
    assert state.time_limited


def test_tier_step_fails_closed_when_a_probe_solve_trips_the_hang_fuse(monkeypatch) -> None:
    solves = _FixedCostSolves(monkeypatch, effort=0.125, wall_seconds=10.0)
    state, admitted, run_step = _probe_tier_step(monkeypatch, search_effort=BALANCED_LIMITS)
    held_before = list(state.merged_solutions)

    with pytest.raises(InferenceSearchHangFuse):
        run_step(hang_fuse_seconds=10.0)

    assert solves.count == 1
    assert admitted == []
    assert state.merged_solutions == held_before
    assert not state.time_limited


def test_tier_step_admits_no_rewrite_after_a_cancel_during_the_probe(monkeypatch) -> None:
    cancel_token = InferenceCancelToken()
    solves = _FixedCostSolves(
        monkeypatch, effort=0.125, wall_seconds=2.0, during_solve=cancel_token.cancel
    )
    state, admitted, run_step = _probe_tier_step(monkeypatch, search_effort=BALANCED_LIMITS)
    held_before = list(state.merged_solutions)

    run_step(cancel_token=cancel_token)

    assert solves.count == 1
    assert admitted == []
    assert state.merged_solutions == held_before
    assert state.cancelled


# Keep scoring helper import referenced for gap arithmetic assertions above.
_ = ship_construction_score_delta_2x
