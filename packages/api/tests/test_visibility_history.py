"""Visibility history: the saved union of each turn's coverage, chained turn to turn.

Runs the real service stack and orchestrator over a memory backend. On every turn
the player has one ship on Sensor Sweep, at a place of its own, so the disks of a
history name the turns in it.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

import pytest
from api.analytics.export_turn_fill import DependencyChainFillError
from api.analytics.visibility import compute_orchestration, history_orchestration
from api.analytics.visibility.compute_orchestration import VisibilityPersistencePolicy
from api.analytics.visibility.constants import (
    ANALYTIC_ID,
    COVERAGE_ALGORITHM_VERSION,
    HISTORY_ANALYTIC_ID,
)
from api.analytics.visibility.history_orchestration import (
    HistoryJob,
    VisibilityHistoryPersistencePolicy,
    build_visibility_history_job,
)
from api.analytics.visibility.persistence import VisibilityPersistenceService
from api.analytics.visibility.types import (
    CUMULATIVE_COVERAGE,
    SINGLE_TURN_COVERAGE,
    SavedCoverageType,
)
from api.compute.errors import PersistDependencyRecoveryExhaustedError
from api.compute.registry import COMPUTE_REGISTRY
from api.compute.runtime import get_compute_orchestrator
from api.compute.scope import ComputeScope
from api.concepts.ship_missions import SENSOR_SWEEP_MISSION
from api.exceptions import client_error_detail
from api.models.game import TurnInfo
from api.models.space import Nebula
from api.storage.operations import list_segments

from tests.turn_stored_harness_helpers import (
    GAME_ID,
    PERSPECTIVE,
    USERNAME,
    StoredGame,
    TurnSource,
    build_stored_game,
)

WORMHOLE_KIND = "wormhole-scan-cumulative"
PLANET_KIND = "planet-scan-cumulative"
WORMHOLE_RANGE = 100
PLANET_RANGE = 150
# Further apart than either range, so no turn's disk covers another's.
TURN_SPACING = 1000
REPLACED_Y = 5000


@dataclass
class SweepingTurnSource(TurnSource):
    """Turns with one sweeping ship each, in a game with limited planet visibility."""

    replaced_turns: set[int] = field(default_factory=set)
    idle_turns: set[int] = field(default_factory=set)
    nebula_turns: set[int] = field(default_factory=set)

    def sweep_position(self, turn_number: int) -> tuple[int, int]:
        y = REPLACED_Y if turn_number in self.replaced_turns else TURN_SPACING
        return turn_number * TURN_SPACING, y

    def turn_at(self, turn_number: int) -> TurnInfo:
        turn = super().turn_at(turn_number)
        x, y = self.sweep_position(turn_number)
        ship = replace(
            turn.ships[0],
            ownerid=turn.player.id,
            x=x,
            y=y,
            mission=0 if turn_number in self.idle_turns else SENSOR_SWEEP_MISSION,
        )
        nebula = Nebula(id=1, x=x + 50, y=y, radius=20, intensity=900)
        return replace(
            turn,
            ships=[ship],
            planets=[],
            nebulas=[nebula] if turn_number in self.nebula_turns else [],
            settings=replace(
                turn.settings,
                wormholescanrange=WORMHOLE_RANGE,
                planetscanrange=PLANET_RANGE,
                allplanetsvisible=False,
            ),
        )


@dataclass
class CalculatedTurns:
    """The turns whose coverage, and whose history, were calculated, in order."""

    coverage: list[int] = field(default_factory=list)
    history: list[int] = field(default_factory=list)


@pytest.fixture
def turns(sample_turn) -> SweepingTurnSource:
    return SweepingTurnSource(sample_turn)


@pytest.fixture
def game(turns, monkeypatch) -> StoredGame:
    return build_stored_game(turns, monkeypatch)


@pytest.fixture
def calculated(monkeypatch) -> CalculatedTurns:
    calculated = CalculatedTurns()
    real_build = compute_orchestration.build_turn_coverage
    real_extend = history_orchestration.extend_cumulative_coverage

    def build(turn, turn_number):
        calculated.coverage.append(turn_number)
        return real_build(turn, turn_number)

    def extend(prior, turn_coverage):
        calculated.history.append(turn_coverage.turn)
        return real_extend(prior, turn_coverage)

    monkeypatch.setattr(compute_orchestration, "build_turn_coverage", build)
    monkeypatch.setattr(history_orchestration, "extend_cumulative_coverage", extend)
    return calculated


def _view(
    game: StoredGame, turn: int, analytic_id: str = HISTORY_ANALYTIC_ID, *, username: str = ""
) -> dict:
    return game.stack.analytics.get_turn_analytics(
        GAME_ID, PERSPECTIVE, turn, analytic_id, username=username
    )


def _disks(view: dict, kind: str = WORMHOLE_KIND) -> set[tuple[int, int, float]]:
    overlays = [overlay for overlay in view["regionOverlays"] if overlay["kind"] == kind]
    return {
        (disk["x"], disk["y"], disk["radius"])
        for overlay in overlays
        for disk in overlay["geometry"]["disks"]
    }


def _expected_disks(
    turns: SweepingTurnSource, turn_numbers, *, radius: float = WORMHOLE_RANGE
) -> set[tuple[int, int, float]]:
    return {(*turns.sweep_position(turn_number), radius) for turn_number in turn_numbers}


def _key(coverage_type: SavedCoverageType, turn: int) -> str:
    return VisibilityPersistenceService.coverage_key(coverage_type, GAME_ID, PERSPECTIVE, turn)


def _saved_turns(game: StoredGame, coverage_type: SavedCoverageType) -> list[int]:
    return [
        turn
        for turn in range(1, 7)
        if coverage_type.analytic_id
        in list_segments(game.storage, _key(coverage_type, turn).rsplit("/", 1)[0])
    ]


def _replace_turn(game: StoredGame, turn: int) -> None:
    """Store ``turn`` again with its ship elsewhere, through the turn-stored hook."""
    game.turns.replaced_turns.add(turn)
    game.forget_turns([turn])
    game.store_turn_outside_any_root_plan(turn)


def test_history_is_the_union_of_every_turn_through_the_viewed_one(game, turns):
    game.store_turns(range(1, 7))

    view = _view(game, 4)

    assert view["analyticId"] == HISTORY_ANALYTIC_ID
    assert {overlay["kind"] for overlay in view["regionOverlays"]} == {WORMHOLE_KIND, PLANET_KIND}
    assert _disks(view) == _expected_disks(turns, range(1, 5))
    assert _disks(view, PLANET_KIND) == _expected_disks(turns, range(1, 5), radius=PLANET_RANGE)


def test_earlier_coverage_shows_on_a_turn_that_has_none(game, turns):
    turns.idle_turns = {3}
    game.store_turns(range(1, 4))

    assert _disks(_view(game, 3, ANALYTIC_ID), "wormhole-scan") == set()
    assert _disks(_view(game, 3)) == _expected_disks(turns, [1, 2])


def test_history_keeps_the_nebulae_of_each_turn(game, turns):
    turns.nebula_turns = {2}
    game.store_turns(range(1, 4))

    wormholes = next(
        overlay for overlay in _view(game, 3)["regionOverlays"] if overlay["kind"] == WORMHOLE_KIND
    )

    (patch,) = wormholes["geometry"]["patches"]
    assert patch["originX"] <= 2 * TURN_SPACING + 50 <= patch["originX"] + patch["width"]


def test_a_later_view_calculates_only_the_turns_after_the_newest_saved_history(
    game, turns, calculated
):
    game.store_turns(range(1, 6))
    _view(game, 3)
    # Single turns run in any order; the chain does not.
    assert sorted(calculated.coverage) == [1, 2, 3]
    assert calculated.history == [1, 2, 3]

    view = _view(game, 5)

    assert _disks(view) == _expected_disks(turns, range(1, 6))
    assert sorted(calculated.coverage) == [1, 2, 3, 4, 5]
    assert calculated.history == [1, 2, 3, 4, 5]
    assert _view(game, 5) == view
    assert _view(game, 2)["regionOverlays"]
    assert calculated.history == [1, 2, 3, 4, 5]


def test_resuming_reads_no_turn_before_the_newest_saved_history(game, turns):
    game.store_turns(range(1, 4))
    _view(game, 3)
    # Neither their turns nor their own saved results are there to be read.
    for turn in (1, 2):
        for coverage_type in (SINGLE_TURN_COVERAGE, CUMULATIVE_COVERAGE):
            game.storage.delete(_key(coverage_type, turn))
    game.forget_turns([1, 2])
    game.store_turns([4, 5])

    assert _disks(_view(game, 5)) == _expected_disks(turns, range(1, 6))


def test_history_of_another_version_is_not_resumed_from(game, calculated):
    game.store_turns(range(1, 5))
    _view(game, 3)
    calculated.history.clear()
    game.storage.put(
        f"{_key(CUMULATIVE_COVERAGE, 3)}/algorithmVersion", COVERAGE_ALGORITHM_VERSION + 1
    )

    _view(game, 4)

    assert calculated.history == [3, 4]


def test_a_single_turn_view_calculates_no_history(game, calculated):
    game.store_turns(range(1, 4))

    _view(game, 3, ANALYTIC_ID)

    assert calculated == CalculatedTurns(coverage=[3], history=[])


def test_replacing_a_turn_rebuilds_history_from_it_and_keeps_the_rest(game, turns, calculated):
    game.store_turns(range(1, 6))
    _view(game, 5)
    calculated.coverage.clear()
    calculated.history.clear()

    _replace_turn(game, 3)

    assert _saved_turns(game, CUMULATIVE_COVERAGE) == [1, 2]
    assert _saved_turns(game, SINGLE_TURN_COVERAGE) == [1, 2, 4, 5]
    assert _disks(_view(game, 5)) == _expected_disks(turns, range(1, 6))
    assert calculated == CalculatedTurns(coverage=[3], history=[3, 4, 5])


def _between_reading_the_two_inputs(monkeypatch, write_turn) -> None:
    real = history_orchestration.prior_chain_turn

    def prior_chain_turn(settings, turn):
        write_turn(turn)
        return real(settings, turn)

    monkeypatch.setattr(history_orchestration, "prior_chain_turn", prior_chain_turn)


def _during_the_union(monkeypatch, write_turn) -> None:
    real = history_orchestration.extend_cumulative_coverage

    def extend(prior, turn_coverage):
        write_turn(turn_coverage.turn)
        return real(prior, turn_coverage)

    monkeypatch.setattr(history_orchestration, "extend_cumulative_coverage", extend)


def _just_before_the_save(monkeypatch, write_turn) -> None:
    """After the orchestrator's own epoch check, so only the guarded save can refuse."""
    real = VisibilityHistoryPersistencePolicy.persist

    def persist(self, ctx, scope, result_wire):
        write_turn(scope.turn)
        real(self, ctx, scope, result_wire)

    monkeypatch.setattr(VisibilityHistoryPersistencePolicy, "persist", persist)


@pytest.mark.parametrize("written_turn", [2, 3, 4, 5])
@pytest.mark.parametrize(
    "moment", [_between_reading_the_two_inputs, _during_the_union, _just_before_the_save]
)
def test_a_turn_stored_while_the_chain_runs_is_in_every_saved_history(
    game, turns, monkeypatch, moment, written_turn
):
    """The write lands while turn 4 of 1 to 5 is added to the chain."""
    game.store_turns(range(1, 6))
    pending_writes = [written_turn]

    def write_turn(running_turn: int) -> None:
        if running_turn == 4 and pending_writes:
            _replace_turn(game, pending_writes.pop())

    moment(monkeypatch, write_turn)

    shown = _disks(_view(game, 5))

    assert pending_writes == []
    assert shown == _expected_disks(turns, range(1, 6))
    for turn in range(1, 6):
        assert _disks(_view(game, turn)) == _expected_disks(turns, range(1, turn + 1))


def test_the_job_carries_the_generation_from_before_its_inputs_were_read(game, monkeypatch):
    game.store_turns([1, 2])
    _view(game, 2)
    ctx = game.query_context(2)
    scope = ComputeScope(HISTORY_ANALYTIC_ID, GAME_ID, PERSPECTIVE, 2)
    policy = COMPUTE_REGISTRY[HISTORY_ANALYTIC_ID].persistence_policy
    generation = policy.invalidation_generation(ctx, scope)
    real_find = VisibilityPersistenceService.find_coverage

    def find_then_replace_a_later_turn(self, *args):
        found = real_find(self, *args)
        _replace_turn(game, 3)
        return found

    monkeypatch.setattr(
        VisibilityPersistenceService, "find_coverage", find_then_replace_a_later_turn
    )

    job = build_visibility_history_job(scope, ctx=ctx)

    assert isinstance(job, HistoryJob)
    assert job.invalidation_generation == generation
    assert policy.invalidation_generation(ctx, scope) > generation


@pytest.mark.parametrize("is_prior_saved_before_planning", [True, False])
@pytest.mark.parametrize("lost", [(SINGLE_TURN_COVERAGE, 4), (CUMULATIVE_COVERAGE, 3)])
def test_an_input_lost_after_planning_is_rebuilt(
    game, turns, calculated, monkeypatch, lost, is_prior_saved_before_planning
):
    """History 4 is about to run when one of its two inputs goes, with no turn write."""
    game.store_turns(range(1, 5))
    if is_prior_saved_before_planning:
        _view(game, 3)
    pending_losses = [lost]
    real_find = VisibilityPersistenceService.find_coverage

    def find(self, coverage_type, game_id, perspective, turn_number):
        if pending_losses == [(coverage_type, turn_number)]:
            pending_losses.clear()
            game.storage.delete(_key(coverage_type, turn_number))
        return real_find(self, coverage_type, game_id, perspective, turn_number)

    monkeypatch.setattr(VisibilityPersistenceService, "find_coverage", find)

    shown = _disks(_view(game, 4))

    assert pending_losses == []
    assert shown == _expected_disks(turns, range(1, 5))
    lost_type, lost_turn = lost
    recalculated = calculated.coverage if lost_type is SINGLE_TURN_COVERAGE else calculated.history
    assert recalculated.count(lost_turn) == 2


def test_history_whose_input_keeps_vanishing_fails_and_leaves_visibility_working(
    game, turns, monkeypatch
):
    game.store_turns([1, 2])
    real_persist = VisibilityPersistencePolicy.persist

    def persist_then_lose(self, ctx, scope, result_wire):
        real_persist(self, ctx, scope, result_wire)
        game.storage.delete(_key(SINGLE_TURN_COVERAGE, scope.turn))

    with monkeypatch.context() as losing:
        losing.setattr(VisibilityPersistencePolicy, "persist", persist_then_lose)
        with pytest.raises(PersistDependencyRecoveryExhaustedError):
            _view(game, 2)

    assert 2 not in _saved_turns(game, CUMULATIVE_COVERAGE)
    assert _disks(_view(game, 2, ANALYTIC_ID), "wormhole-scan") == _expected_disks(turns, [2])
    assert _disks(_view(game, 2)) == _expected_disks(turns, [1, 2])


def test_missing_turns_are_fetched_with_a_login(game, turns):
    game.store_turns([1, 3, 5])

    view = _view(game, 5, username=USERNAME)

    assert game.planets.fetched_turns() == [2, 4]
    assert _disks(view) == _expected_disks(turns, range(1, 6))


def test_a_turn_fetched_after_later_histories_were_saved_replaces_them(game, turns):
    """Turn 2 is fetched by a walk from turn 6, above histories saved while it was stored."""
    game.store_turns(range(1, 5))
    _view(game, 4)
    game.forget_turns([2])
    turns.replaced_turns.add(2)
    game.store_turns([6])

    view = _view(game, 6, username=USERNAME)

    assert game.planets.fetched_turns() == [2, 5]
    assert _disks(view) == _expected_disks(turns, range(1, 7))


@pytest.mark.parametrize(
    ("username", "reason", "shown"),
    [
        (
            "",
            "turn_not_stored",
            "turn 3 is not stored (sign in to auto-fetch missing turns for the evidence chain)",
        ),
        (
            USERNAME,
            "turn_fetch_failed",
            "could not load turn 3 from Planets.nu (required for the evidence chain)",
        ),
    ],
)
def test_a_turn_that_cannot_be_fetched_is_named_and_leaves_visibility_working(
    game, turns, calculated, username, reason, shown
):
    """The Visibility panel reads the turn from this client text (visibilityHistoryErrorText.ts)."""
    game.store_turns([1, 2, 4])
    game.planets.failing_turns = {3}

    with pytest.raises(DependencyChainFillError, match="turn 3") as error:
        _view(game, 4, username=username)

    assert error.value.missing_turn == 3
    assert error.value.reason == reason
    assert client_error_detail(error.value, "") == f"cannot plan compute DAG: {shown}"
    assert calculated == CalculatedTurns()
    assert _disks(_view(game, 4, ANALYTIC_ID), "wormhole-scan") == _expected_disks(turns, [4])


def test_an_accelerated_start_begins_at_the_first_reliable_turn(game, turns):
    turns.accelerated_turns = 3
    game.store_turns([3, 4, 5])

    assert _disks(_view(game, 5, username=USERNAME)) == _expected_disks(turns, [3, 4, 5])
    assert _disks(_view(game, 3, username=USERNAME)) == _expected_disks(turns, [3])
    assert game.planets.fetches == []


def test_turns_before_the_first_reliable_one_chain_back_to_turn_1(game, turns):
    turns.accelerated_turns = 3
    game.store_turns([1, 2, 3])

    assert _disks(_view(game, 2)) == _expected_disks(turns, [1, 2])
    assert _disks(_view(game, 3)) == _expected_disks(turns, [3])


def test_a_finished_history_keeps_no_geometry_in_memory(game):
    game.store_turns([1])
    _view(game, 1)

    node = get_compute_orchestrator().peek_scope_view(
        ComputeScope(HISTORY_ANALYTIC_ID, GAME_ID, PERSPECTIVE, 1)
    )

    assert node is not None
    assert node.result_wire == {}


def test_the_export_gives_counts_of_the_cumulative_kinds(game):
    game.store_turns([1, 2])

    result = game.query_context(2).query(HISTORY_ANALYTIC_ID, ["$.meta", "$.regionKinds"])

    assert result.paths["$.meta"].value == {"hostTurn": 2}
    assert result.paths["$.regionKinds"].value == [
        {"kind": "planet-scan", "diskCount": 2, "patchCount": 0},
        {"kind": "wormhole-scan", "diskCount": 2, "patchCount": 0},
    ]
