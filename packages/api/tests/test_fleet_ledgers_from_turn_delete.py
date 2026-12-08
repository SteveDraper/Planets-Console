"""A Recompute and a stored turn delete every fleet ledger from their turn on.

Each wakes the open fleet rows whose own ledger went, after the scoreboard
re-admit. The listing and each player's delete are contained, so a failure
loses no other player's delete or wake, nor the scoreboard re-admit.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import pytest
from api.analytics.fleet.fleet_table_stream_registry import get_fleet_table_stream_registry
from api.analytics.fleet.fleet_table_stream_scope import FleetTableStreamScope
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.military_score_inference.inference_table_stream_registry import (
    get_inference_table_stream_registry,
)
from api.models.turn_write import TurnWrite
from api.services import inference_invalidation_service
from api.services.inference_invalidation_service import InferenceInvalidationService
from api.services.turn_stored_fan_out import TurnStoredFanOut, TurnStoredInvalidationError
from api.storage.memory_asset import MemoryAssetBackend

from tests.fleet_fixtures import final_fleet_ledger
from tests.fleet_ledger_delete_helpers import fleet_only_invalidation
from tests.on_walk_live_helpers import LiveStream, attach_stream

GAME_ID = 628580
PERSPECTIVE = 1
TURN = 111
PLAYER_ID = 3
OTHER_PLAYER_ID = 8

pytestmark = pytest.mark.usefixtures("no_live_streams")


def _recompute(invalidation: InferenceInvalidationService) -> None:
    invalidation.recompute_host_turn(GAME_ID, PERSPECTIVE, TURN)


def _store_turn(invalidation: InferenceInvalidationService) -> None:
    fan_out = TurnStoredFanOut(invalidation, (), lambda: None)
    fan_out.on_turn_stored(TurnWrite(GAME_ID, PERSPECTIVE, TURN))


each_trigger = pytest.mark.parametrize(
    "trigger", [_recompute, _store_turn], ids=["recompute", "turn stored"]
)


class _DeleteFailed(RuntimeError):
    pass


@dataclass
class _Ledgers:
    """Ledgers at 110-112 for one player and at 112 only for the other, with open fleet rows."""

    fleet: FleetSnapshotPersistenceService
    invalidation: InferenceInvalidationService
    rows: dict[int, LiveStream]
    # What happened, in order: scores cancels and re-admits, and ledger deletes by player.
    calls: list[str] = field(default_factory=list)

    def turns(self, player_id: int) -> set[int]:
        return {
            turn
            for turn in (110, 111, 112)
            if self.fleet.has_ledger(GAME_ID, PERSPECTIVE, turn, player_id)
        }

    def epochs(self, player_id: int) -> tuple[int, dict[int, int]]:
        """The player epoch, and the turn generations at 110-112."""
        return (
            self.fleet.player_invalidation_generation(GAME_ID, PERSPECTIVE, player_id),
            {
                turn: self.fleet.turn_invalidation_generation(GAME_ID, PERSPECTIVE, player_id, turn)
                for turn in (110, 111, 112)
            },
        )

    def woken(self) -> dict[int, list[int]]:
        return {turn: row.rescheduled_player_ids for turn, row in self.rows.items()}


@pytest.fixture
def ledgers(monkeypatch) -> _Ledgers:
    fleet = FleetSnapshotPersistenceService(MemoryAssetBackend(initial={}))
    for player_id, turns in ((PLAYER_ID, (110, 111, 112)), (OTHER_PLAYER_ID, (112,))):
        for turn in turns:
            fleet.put_ledger(GAME_ID, PERSPECTIVE, turn, player_id, final_fleet_ledger(player_id))
    built = _Ledgers(
        fleet=fleet,
        invalidation=fleet_only_invalidation(fleet),
        rows={
            turn: attach_stream(
                get_fleet_table_stream_registry(),
                FleetTableStreamScope(GAME_ID, PERSPECTIVE, turn),
                None,
                None,
                [PLAYER_ID, OTHER_PLAYER_ID],
            )
            for turn in (110, 111, 112)
        },
    )
    real_delete = fleet.delete_player_ledgers

    def delete(game_id, perspective, player_id, turns):
        built.calls.append(f"delete {player_id}")
        return real_delete(game_id, perspective, player_id, turns)

    def readmit(scope, *, force_schedule) -> None:
        assert force_schedule
        assert not any(built.woken().values())
        built.calls.append(f"re-admit {scope.turn_number}")

    monkeypatch.setattr(fleet, "delete_player_ledgers", delete)
    monkeypatch.setattr(inference_invalidation_service, "reschedule_all_inference_rows", readmit)
    monkeypatch.setattr(
        inference_invalidation_service,
        "cancel_inference_rows_queued",
        lambda scope: built.calls.append(f"cancel {scope.turn_number}"),
    )
    return built


@each_trigger
def test_every_ledger_from_the_turn_goes_with_its_own_players_epochs(
    ledgers, trigger: Callable[[InferenceInvalidationService], None]
):
    before = {player_id: ledgers.epochs(player_id) for player_id in (PLAYER_ID, OTHER_PLAYER_ID)}

    trigger(ledgers.invalidation)

    assert ledgers.turns(PLAYER_ID) == {110}
    assert ledgers.turns(OTHER_PLAYER_ID) == set()
    for player_id, deleted_turns in ((PLAYER_ID, {111, 112}), (OTHER_PLAYER_ID, {112})):
        player_epoch, generations = before[player_id]
        assert ledgers.epochs(player_id) == (
            player_epoch + 1,
            {turn: value + (turn in deleted_turns) for turn, value in generations.items()},
        )


@each_trigger
def test_only_the_fleet_rows_that_lost_a_ledger_are_woken(ledgers, trigger):
    scoreboard = attach_stream(
        get_inference_table_stream_registry(),
        InferenceStreamScope(GAME_ID, PERSPECTIVE, 112),
        None,
        None,
        [PLAYER_ID],
    )

    trigger(ledgers.invalidation)

    assert ledgers.woken() == {110: [], 111: [PLAYER_ID], 112: [PLAYER_ID, OTHER_PLAYER_ID]}
    assert scoreboard.rescheduled_player_ids == []


def test_a_stored_turn_cancels_then_deletes_then_re_admits(ledgers):
    _store_turn(ledgers.invalidation)

    assert ledgers.calls == [
        "cancel 111",
        "cancel 110",
        f"delete {PLAYER_ID}",
        f"delete {OTHER_PLAYER_ID}",
        "re-admit 111",
        "re-admit 110",
    ]


def _first_error_of(trigger, invalidation: InferenceInvalidationService) -> BaseException | None:
    """The injected failure ``trigger`` raises, read through the stored turn's typed error."""
    with pytest.raises((_DeleteFailed, TurnStoredInvalidationError)) as error:
        trigger(invalidation)
    if isinstance(error.value, TurnStoredInvalidationError):
        return error.value.__cause__
    return error.value


@pytest.mark.allows_contained_callback_errors
@each_trigger
def test_one_players_failed_delete_loses_no_other_wake_or_the_re_admit(
    ledgers, monkeypatch, trigger
):
    real_delete = ledgers.fleet.delete_player_ledgers

    def fail_for_the_first_player(game_id, perspective, player_id, turns):
        if player_id == PLAYER_ID:
            raise _DeleteFailed
        return real_delete(game_id, perspective, player_id, turns)

    monkeypatch.setattr(ledgers.fleet, "delete_player_ledgers", fail_for_the_first_player)

    assert isinstance(_first_error_of(trigger, ledgers.invalidation), _DeleteFailed)

    assert ledgers.turns(OTHER_PLAYER_ID) == set()
    assert ledgers.woken() == {110: [], 111: [], 112: [OTHER_PLAYER_ID]}
    assert "re-admit 111" in ledgers.calls


@pytest.mark.allows_contained_callback_errors
@each_trigger
def test_a_failed_listing_keeps_the_scoreboard_re_admit(ledgers, monkeypatch, trigger):
    def fail(*_args):
        raise _DeleteFailed

    monkeypatch.setattr(ledgers.fleet, "stored_ledger_turns_from", fail)

    assert isinstance(_first_error_of(trigger, ledgers.invalidation), _DeleteFailed)

    assert "re-admit 111" in ledgers.calls
