"""Turn-write invalidation widening: a turn write of W reaches row W+1 when board W+1 depends on W.

Board W+1's change columns are derived from W when Planets.nu omits them, so a
row admitted on W+1 before W was stored is stale. ``plan_turn_write`` adds
host turn W+1 then, or as a fail-safe when the lookup fails, and only then does
``invalidate_for_turn_write`` bump the fleet epochs of the owners on boards W
and W+1, before it deletes any row. An admission-skip write classified on a
stale board W+1 either lands before that bump (and the delete removes it) or
is refused by its scores-epoch guard.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

import pytest
from api.analytics.export_types import ExportScope
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.scores.exports import persist_missing_admission_skip
from api.callback_containment import FailureCollector
from api.concepts.accelerated_scoreboard import prior_chain_turn
from api.exceptions import DiscardedWorkRefused
from api.models.game import GameSettings
from api.models.turn_write import TurnWrite
from api.services.inference_invalidation_service import (
    InferenceInvalidationService,
    ScoresTurnWritePlan,
)
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.services.player_scores_row_sweep import RowsSuperseded
from api.services.turn_stored_fan_out import TurnStoredFanOut, TurnStoredInvalidationError
from api.storage.memory_asset import MemoryAssetBackend

from tests.fleet_exports_helpers import partial_persisted_ledger
from tests.scores_exports_helpers import cached_inference_row, scores_query_context

GAME_ID = 628580
PERSPECTIVE = 1
WRITTEN_TURN = 110
NEXT_TURN = WRITTEN_TURN + 1


class _LookupFailed(RuntimeError):
    pass


@dataclass
class _BoardFacts:
    """Stored-turn facts a test sets: which boards depend on their prior, and their owners."""

    turn_settings: GameSettings
    dependent_turns: frozenset[int] = frozenset()
    owners_by_turn: dict[int, frozenset[int]] = field(default_factory=dict)
    lookup_failure: Exception | None = None
    owner_lookup_failure: Exception | None = None
    roster_by_turn: dict[int, frozenset[int]] = field(default_factory=dict)
    roster_lookup_failure: Exception | None = None
    settings_failure: Exception | None = None

    def settings(self, game_id: int, perspective: int, turn_number: int) -> GameSettings:
        if self.settings_failure is not None:
            raise self.settings_failure
        return self.turn_settings

    def roster_player_ids(self, game_id: int, perspective: int, turn_number: int) -> frozenset[int]:
        if self.roster_lookup_failure is not None:
            raise self.roster_lookup_failure
        return self.roster_by_turn.get(turn_number, frozenset())

    def board_depends_on_prior(self, game_id: int, perspective: int, turn_number: int) -> bool:
        if self.lookup_failure is not None:
            raise self.lookup_failure
        return turn_number in self.dependent_turns

    def board_owner_ids(self, game_id: int, perspective: int, turn_number: int) -> frozenset[int]:
        if self.owner_lookup_failure is not None:
            raise self.owner_lookup_failure
        return self.owners_by_turn.get(turn_number, frozenset())


@dataclass
class _Service:
    invalidation: InferenceInvalidationService
    rows: InferenceRowPersistenceService
    fleet: FleetSnapshotPersistenceService
    facts: _BoardFacts

    def put_rows(self, host_turns, player_id: int = 3) -> None:
        for host_turn in host_turns:
            self.rows.put_row_without_notify(
                GAME_ID, PERSPECTIVE, host_turn, player_id, cached_inference_row()
            )

    def has_row(self, host_turn: int, player_id: int = 3) -> bool:
        return self.rows.get_row(GAME_ID, PERSPECTIVE, host_turn, player_id) is not None

    def epochs(self, player_id: int) -> tuple[int, int]:
        """The player's epoch and its turn generation at the written turn."""
        return (
            self.fleet.player_invalidation_generation(GAME_ID, PERSPECTIVE, player_id),
            self.fleet.turn_invalidation_generation(GAME_ID, PERSPECTIVE, player_id, WRITTEN_TURN),
        )


def _service(sample_turn, **facts) -> _Service:
    storage = MemoryAssetBackend(initial={})
    rows = InferenceRowPersistenceService(storage)
    fleet = FleetSnapshotPersistenceService(storage)
    board_facts = _BoardFacts(sample_turn.settings, **facts)
    return _Service(
        invalidation=InferenceInvalidationService(
            rows, stored_turn_facts=board_facts, fleet_persistence=fleet
        ),
        rows=rows,
        fleet=fleet,
        facts=board_facts,
    )


def _write(turn_number: int = WRITTEN_TURN) -> TurnWrite:
    return TurnWrite(GAME_ID, PERSPECTIVE, turn_number)


# --- the plan ---


@pytest.mark.parametrize(("turn_number", "host_turns"), [(110, (110, 109)), (1, (1,))])
def test_a_write_whose_next_board_does_not_depend_on_it_plans_the_turn_and_the_one_before(
    sample_turn, turn_number, host_turns
):
    plan = _service(sample_turn).invalidation.plan_turn_write(_write(turn_number))

    assert (plan.write, plan.host_turns, plan.lookup_failures) == (
        _write(turn_number),
        host_turns,
        (),
    )
    assert not plan.widens_to_next_turn


def test_a_write_whose_next_board_depends_on_it_widens_to_the_next_turn(sample_turn):
    service = _service(sample_turn, dependent_turns=frozenset({NEXT_TURN}))

    plan = service.invalidation.plan_turn_write(_write())

    assert plan.host_turns == (WRITTEN_TURN, WRITTEN_TURN - 1, NEXT_TURN)
    assert plan.lookup_failures == ()
    assert plan.widens_to_next_turn


@pytest.mark.allows_contained_callback_errors
def test_a_failed_lookup_widens_the_plan_as_a_fail_safe_and_is_kept(sample_turn):
    failure = _LookupFailed("board 111 unreadable")
    service = _service(sample_turn, lookup_failure=failure)

    plan = service.invalidation.plan_turn_write(_write())

    assert plan.host_turns == (WRITTEN_TURN, WRITTEN_TURN - 1, NEXT_TURN)
    assert plan.lookup_failures == (failure,)


# --- the conditional bump ---


def test_a_widened_write_bumps_the_owners_of_both_boards_before_any_row_is_deleted(
    sample_turn, monkeypatch
):
    service = _service(
        sample_turn,
        dependent_turns=frozenset({NEXT_TURN}),
        owners_by_turn={WRITTEN_TURN: frozenset({3}), NEXT_TURN: frozenset({3, 8})},
    )
    service.put_rows((WRITTEN_TURN - 1, WRITTEN_TURN, NEXT_TURN))
    before = {player_id: service.epochs(player_id) for player_id in (3, 8, 9)}
    epochs_at_delete: list[dict[int, tuple[int, int]]] = []
    real_delete = service.rows.delete_host_turn_documents

    def delete(game_id, perspective, host_turns) -> RowsSuperseded:
        epochs_at_delete.append({player_id: service.epochs(player_id) for player_id in (3, 8, 9)})
        return real_delete(game_id, perspective, host_turns)

    monkeypatch.setattr(service.rows, "delete_host_turn_documents", delete)
    failures = FailureCollector()

    plan = service.invalidation.plan_turn_write(_write())
    service.invalidation.invalidate_for_turn_write(plan, failures)

    assert failures.first_error is None
    bumped = {3: (before[3][0] + 1, before[3][1] + 1), 8: (before[8][0] + 1, before[8][1] + 1)}
    assert epochs_at_delete == [{**bumped, 9: before[9]}]
    assert not any(service.has_row(turn) for turn in (WRITTEN_TURN - 1, WRITTEN_TURN, NEXT_TURN))


def test_an_ordinary_write_bumps_no_fleet_epoch_and_keeps_the_next_row(sample_turn):
    service = _service(
        sample_turn,
        owners_by_turn={WRITTEN_TURN: frozenset({3}), NEXT_TURN: frozenset({3})},
    )
    service.put_rows((WRITTEN_TURN, NEXT_TURN))
    before = service.epochs(3)
    failures = FailureCollector()

    plan = service.invalidation.plan_turn_write(_write())
    service.invalidation.invalidate_for_turn_write(plan, failures)

    assert failures.first_error is None
    assert service.epochs(3) == before
    assert not service.has_row(WRITTEN_TURN)
    assert service.has_row(NEXT_TURN)


@pytest.mark.allows_contained_callback_errors
def test_a_fail_safe_plan_bumps_deletes_and_raises_the_lookup_failure_after_the_wake(
    sample_turn,
):
    failure = _LookupFailed("board 111 unreadable")
    service = _service(
        sample_turn, lookup_failure=failure, owners_by_turn={NEXT_TURN: frozenset({3})}
    )
    service.put_rows((NEXT_TURN,))
    before = service.epochs(3)
    woken: list[tuple[int, ...]] = []
    real_wake = service.invalidation.wake_for_turn_write

    def wake(plan: ScoresTurnWritePlan, ledger_wake) -> None:
        woken.append(plan.host_turns)
        real_wake(plan, ledger_wake)

    service.invalidation.wake_for_turn_write = wake
    fan_out = TurnStoredFanOut(service.invalidation, (), lambda: None)

    with pytest.raises(TurnStoredInvalidationError) as error:
        fan_out.on_turn_stored(_write())

    assert error.value.__cause__ is failure
    assert woken == [(WRITTEN_TURN, WRITTEN_TURN - 1, NEXT_TURN)]
    assert service.epochs(3) == (before[0] + 1, before[1] + 1)
    assert not service.has_row(NEXT_TURN)


@pytest.mark.allows_contained_callback_errors
def test_a_failed_bump_still_deletes_the_planned_rows(sample_turn):
    failure = _LookupFailed("board 111 owners unreadable")
    service = _service(
        sample_turn, dependent_turns=frozenset({NEXT_TURN}), owner_lookup_failure=failure
    )
    service.put_rows((NEXT_TURN,))
    failures = FailureCollector()

    plan = service.invalidation.plan_turn_write(_write())
    service.invalidation.invalidate_for_turn_write(plan, failures)

    assert failures.first_error is failure
    assert not service.has_row(NEXT_TURN)


# --- the admission-skip write on a stale board ---


@dataclass
class _SkipRace:
    """A viewpoint-owner skip at the sample turn T, raced by a widening write of T-1."""

    service: _Service
    ctx: object
    scope: ExportScope
    plan: ScoresTurnWritePlan

    def has_skip_row(self) -> bool:
        scope = self.scope
        return (
            self.service.rows.get_row(scope.game_id, scope.perspective, scope.turn, scope.player_id)
            is not None
        )


def _skip_race(sample_turn) -> _SkipRace:
    owner_id = sample_turn.player.id
    host_turn = sample_turn.settings.turn
    written_turn = prior_chain_turn(sample_turn.settings, host_turn)
    assert written_turn == host_turn - 1
    storage = MemoryAssetBackend(initial={})
    rows = InferenceRowPersistenceService(storage)
    fleet = FleetSnapshotPersistenceService(storage)
    facts = _BoardFacts(
        sample_turn.settings,
        dependent_turns=frozenset({host_turn}),
        owners_by_turn={host_turn: frozenset({owner_id})},
    )
    service = _Service(
        invalidation=InferenceInvalidationService(
            rows, stored_turn_facts=facts, fleet_persistence=fleet
        ),
        rows=rows,
        fleet=fleet,
        facts=facts,
    )
    # The player has no stored fleet ledger: only the bump moves its scores epoch.
    assert fleet.list_ledger_player_ids(GAME_ID, owner_id, written_turn) == []
    ctx = scores_query_context(sample_turn, persistence=rows, fleet_persistence=fleet)
    write = TurnWrite(GAME_ID, owner_id, written_turn)
    return _SkipRace(
        service=service,
        ctx=ctx,
        scope=ExportScope(
            game_id=GAME_ID, perspective=owner_id, turn=host_turn, player_id=owner_id
        ),
        plan=service.invalidation.plan_turn_write(write),
    )


def test_a_skip_written_before_the_bump_is_deleted_by_the_widened_write(sample_turn):
    race = _skip_race(sample_turn)

    assert persist_missing_admission_skip(race.ctx, race.scope)
    assert race.has_skip_row()

    failures = FailureCollector()
    race.service.invalidation.invalidate_for_turn_write(race.plan, failures)

    assert failures.first_error is None
    assert not race.has_skip_row()


def test_a_skip_landing_between_the_bump_and_the_delete_is_refused(sample_turn, monkeypatch):
    race = _skip_race(sample_turn)
    deferred_deletes: list[tuple] = []
    real_delete = race.service.rows.delete_host_turn_documents
    monkeypatch.setattr(
        race.service.rows,
        "delete_host_turn_documents",
        lambda *args: deferred_deletes.append(args) or RowsSuperseded.empty(GAME_ID),
    )
    real_load_turn = race.ctx.load_turn
    failures = FailureCollector()

    def load_turn_then_write_the_prior_turn(turn_number: int):
        # The skip has taken its epoch and now reads board T; T-1 is stored
        # right after, and its fan-out bumps before the skip writes.
        turn = real_load_turn(turn_number)
        race.service.invalidation.invalidate_for_turn_write(race.plan, failures)
        return turn

    race.ctx.load_turn = load_turn_then_write_the_prior_turn

    with pytest.raises(DiscardedWorkRefused):
        persist_missing_admission_skip(race.ctx, race.scope)

    assert not race.has_skip_row()
    real_delete(*deferred_deletes[0])
    assert failures.first_error is None
    assert not race.has_skip_row()


# --- the opening-turn roster bump ---

OPENING_TURN = 1


def _accelerated(sample_turn, accelerated_turns: int):
    return replace(
        sample_turn, settings=replace(sample_turn.settings, acceleratedturns=accelerated_turns)
    )


def _player_epoch(service: _Service, player_id: int) -> int:
    return service.fleet.player_invalidation_generation(GAME_ID, PERSPECTIVE, player_id)


def _opening_generation(service: _Service, player_id: int) -> int:
    return service.fleet.turn_invalidation_generation(GAME_ID, PERSPECTIVE, player_id, OPENING_TURN)


@pytest.mark.parametrize(
    ("accelerated_turns", "turn_number", "bumps"),
    [(10, OPENING_TURN, True), (0, OPENING_TURN, False), (10, 2, False)],
    ids=["accelerated_turn_one", "not_accelerated", "another_turn"],
)
def test_only_a_turn_one_write_in_an_accelerated_game_plans_the_roster_bump(
    sample_turn, accelerated_turns, turn_number, bumps
):
    service = _service(_accelerated(sample_turn, accelerated_turns))

    plan = service.invalidation.plan_turn_write(_write(turn_number))

    assert plan.bumps_roster_for_opening_turn is bumps
    assert plan.lookup_failures == ()


@pytest.mark.allows_contained_callback_errors
def test_a_failed_settings_lookup_plans_the_roster_bump_as_a_fail_safe(sample_turn):
    failure = _LookupFailed("turn 1 settings unreadable")
    service = _service(_accelerated(sample_turn, 0), settings_failure=failure)

    plan = service.invalidation.plan_turn_write(_write(OPENING_TURN))

    assert plan.bumps_roster_for_opening_turn
    assert plan.lookup_failures == (failure,)


def test_the_roster_bump_runs_first_over_turn_one_players_and_board_owners_one_and_two(
    sample_turn, monkeypatch
):
    service = _service(
        _accelerated(sample_turn, 10),
        roster_by_turn={OPENING_TURN: frozenset({3, 4})},
        owners_by_turn={OPENING_TURN: frozenset({4}), 2: frozenset({8})},
    )
    players = (3, 4, 8, 9)
    before = {player_id: _player_epoch(service, player_id) for player_id in players}
    epochs_at_delete: list[dict[int, int]] = []
    real_delete = service.rows.delete_host_turn_documents

    def delete(game_id, perspective, host_turns) -> RowsSuperseded:
        epochs_at_delete.append(
            {player_id: _player_epoch(service, player_id) for player_id in players}
        )
        return real_delete(game_id, perspective, host_turns)

    monkeypatch.setattr(service.rows, "delete_host_turn_documents", delete)
    failures = FailureCollector()

    plan = service.invalidation.plan_turn_write(_write(OPENING_TURN))
    service.invalidation.invalidate_for_turn_write(plan, failures)

    assert failures.first_error is None
    assert epochs_at_delete == [
        {3: before[3] + 1, 4: before[4] + 1, 8: before[8] + 1, 9: before[9]}
    ]
    assert all(_opening_generation(service, player_id) == 0 for player_id in players)


@pytest.mark.allows_contained_callback_errors
def test_a_failed_roster_lookup_is_raised_and_the_board_owners_are_still_bumped(sample_turn):
    failure = _LookupFailed("turn 1 roster unreadable")
    service = _service(
        _accelerated(sample_turn, 10),
        roster_lookup_failure=failure,
        owners_by_turn={2: frozenset({8})},
    )
    before = _player_epoch(service, 8)
    fan_out = TurnStoredFanOut(service.invalidation, (), lambda: None)

    with pytest.raises(TurnStoredInvalidationError) as error:
        fan_out.on_turn_stored(_write(OPENING_TURN))

    assert error.value.__cause__ is failure
    assert _player_epoch(service, 8) == before + 1


def test_an_in_flight_put_of_a_player_with_no_stored_ledger_is_refused(sample_turn):
    player_id = 5
    service = _service(
        _accelerated(sample_turn, 10), roster_by_turn={OPENING_TURN: frozenset({player_id})}
    )
    job_epoch = _player_epoch(service, player_id)
    assert service.fleet.stored_ledger_turns_from(GAME_ID, PERSPECTIVE, OPENING_TURN) == {}

    TurnStoredFanOut(service.invalidation, (), lambda: None).on_turn_stored(_write(OPENING_TURN))

    with pytest.raises(DiscardedWorkRefused):
        service.fleet.put_ledger(
            GAME_ID,
            PERSPECTIVE,
            WRITTEN_TURN,
            player_id,
            partial_persisted_ledger(player_id),
            expected_player_epoch=job_epoch,
        )
