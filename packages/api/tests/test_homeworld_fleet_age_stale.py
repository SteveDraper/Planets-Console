"""Durable fleet-age change clock for homeworld evidence satisfaction."""

from __future__ import annotations

import time
from dataclasses import replace
from unittest.mock import patch

import pytest
from api.analytics.compute_context import make_analytic_compute_context
from api.analytics.export_types import ExportScope
from api.analytics.fleet.ledger_persisted_event import FleetAgeIdentityChanged
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.homeworld_locator import compute_orchestration, evidence_ensure
from api.analytics.homeworld_locator.baseline_ensure import materialize_homeworld_candidate_view
from api.analytics.homeworld_locator.compute_orchestration import (
    build_homeworld_refine_job_wire,
    run_homeworld_refine,
)
from api.analytics.homeworld_locator.constants import (
    ANALYTIC_ID,
    HOMEWORLD_EVIDENCE_ALGORITHM_VERSION,
    LAYOUT_PRIOR_ALGORITHM_VERSION,
)
from api.analytics.homeworld_locator.evidence_chain import HomeworldEvidenceChain
from api.analytics.homeworld_locator.evidence_ensure import (
    compute_homeworld_evidence_refine_step,
    current_shell_evidence_aggregate,
    ensure_evidence_floor_algorithm_current,
    ensure_homeworld_evidence_refined,
    evidence_aggregate_is_current,
    refine_homeworld_evidence_step,
)
from api.analytics.homeworld_locator.exports import (
    ensure_homeworld_export,
    is_homeworld_export_ensure_satisfied,
)
from api.analytics.homeworld_locator.fleet_age_input import FleetAgeInputStamp
from api.analytics.homeworld_locator.fleet_age_observation import (
    EvidencePrior,
    FleetAgeObservation,
    stored_observed_generation,
)
from api.analytics.homeworld_locator.fleet_age_refetch import wire_fleet_age_identity_changed
from api.analytics.homeworld_locator.persistence import HomeworldLocatorPersistenceService
from api.analytics.homeworld_locator.serialization import (
    fleet_age_change_clock_from_json,
    fleet_age_change_clock_to_json,
    homeworld_evidence_aggregate_from_json,
    homeworld_evidence_aggregate_to_json,
)
from api.analytics.homeworld_locator.types import (
    FleetAgeChangeClock,
    HomeworldEvidenceAggregate,
)
from api.analytics.turn_roster import iter_turn_players
from api.compute.scope import ComputeScope
from api.errors import ValidationError
from api.models.game import TurnInfo
from api.services.stack import build_service_stack
from api.services.stored_turn_info_reader import StoredTurnInfoReader
from api.storage.base import StorageBackend
from api.storage.memory_asset import MemoryAssetBackend
from api_test_support.export_chain_test_fixtures import turn_settings_from

from tests.fleet_fixtures import delete_ledger_and_notify
from tests.test_homeworld_evidence_refine import (
    _baseline_state,
    _candidate,
    _floor_aggregate,
    _load_turn,
)
from tests.test_homeworld_fleet_age_input import _ledger, _turn_ladder
from tests.test_homeworld_locator_core import _export_services, _services
from tests.turn_stored_harness_helpers import TurnSource

GAME_ID = 628580
PERSPECTIVE = 1


def _stamped_aggregate(turn: int, *, observed_generation: int = 0) -> HomeworldEvidenceAggregate:
    return HomeworldEvidenceAggregate(
        turn=turn,
        baseline_turn=1,
        fleet_age_observed_generation=observed_generation,
        evidence_algorithm_version=HOMEWORLD_EVIDENCE_ALGORITHM_VERSION,
        fleet_age_input_stamp=FleetAgeInputStamp(players=()),
    )


def _event(turn: int, *, player_id: int = 1, game_id: int = 7) -> FleetAgeIdentityChanged:
    return FleetAgeIdentityChanged(
        game_id=game_id,
        perspective=PERSPECTIVE,
        turn=turn,
        player_id=player_id,
    )


def _record(persistence: HomeworldLocatorPersistenceService, turn: int) -> None:
    persistence.record_fleet_age_identity_changed(_event(turn, game_id=GAME_ID))


def _clock(*changed_turns: int) -> FleetAgeChangeClock:
    clock = FleetAgeChangeClock.empty()
    for turn in changed_turns:
        clock = clock.with_identity_change(turn)
    return clock


def _settings_chain(*, accelerated: int, baseline: int) -> HomeworldEvidenceChain:
    settings = replace(_load_turn().settings, turn=baseline, acceleratedturns=accelerated)
    return HomeworldEvidenceChain(settings=settings, baseline_turn=baseline)


def _accelerated_ladder(through: int, *, accelerated: int = 3) -> dict[int, TurnInfo]:
    base = _load_turn()
    return {
        number: replace(
            base,
            settings=replace(base.settings, turn=number, acceleratedturns=accelerated),
            game=replace(base.game, turn=number),
        )
        for number in range(1, through + 1)
    }


def _export_ctx(export_services, turns: dict[int, TurnInfo], turn: int):
    return make_analytic_compute_context(
        turns[turn],
        load_turn=lambda n: turns.get(n),
        export_services=export_services,
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
    ).exports


def _ensure(export_services, turns: dict[int, TurnInfo], turn: int) -> bool:
    ctx = _export_ctx(export_services, turns, turn)
    return ensure_homeworld_export(
        ctx,
        ExportScope(game_id=GAME_ID, perspective=PERSPECTIVE, turn=turn),
    )


def _seeded(turns: dict[int, TurnInfo]):
    """Persistence, services and export services with a current floor at turn 1."""
    persistence = HomeworldLocatorPersistenceService(MemoryAssetBackend(initial={}))
    services = _services(persistence, turns)
    persistence.put_baseline(
        GAME_ID,
        PERSPECTIVE,
        _baseline_state(turns[1].settings, _candidate(10)),
        _floor_aggregate(),
    )
    return persistence, services, _export_services(services, turns)


def _is_current(services, turn: int) -> bool:
    chain = services.evidence_chain(1)
    return current_shell_evidence_aggregate(services, chain=chain, shell_turn=turn) is not None


def _stored(persistence: HomeworldLocatorPersistenceService, turn: int):
    aggregate = persistence.get_evidence_aggregate(GAME_ID, PERSPECTIVE, turn)
    assert aggregate is not None
    return aggregate


def _downgrade_to_v5_shape(storage: StorageBackend, turns: list[int]) -> None:
    """Rewrite stored aggregates and the clock as a v5 build left them (game 691384)."""
    for turn in turns:
        key = HomeworldLocatorPersistenceService.evidence_document_key(GAME_ID, PERSPECTIVE, turn)
        document = dict(storage.get(key))
        document["evidenceAlgorithmVersion"] = 5
        document.pop("fleetAgeObservedGeneration", None)
        storage.put(key, document)
    storage.put(
        HomeworldLocatorPersistenceService.fleet_age_change_clock_key(GAME_ID, PERSPECTIVE),
        {
            "generation": 255,
            "staleFromTurn": 2,
            "changes": [[generation, (generation - 1) % 10 + 1] for generation in range(1, 256)],
        },
    )


# --- Change clock: transitions, staleness rule, codecs ---


def test_identity_change_keeps_the_latest_generation_per_turn() -> None:
    clock = _clock(4, 2, 4)

    assert clock.generation == 3
    assert clock.last_change_by_turn == ((2, 2), (4, 3))
    assert FleetAgeChangeClock.empty().generation == 0


# accelerated, baseline, changed turns, aggregate turn, observed generation, expected stale
IS_STALE_CASES = (
    # N = 3: the window turn 2 is a branch off the main chain 1 -> 3 -> 4.
    (3, 1, (2,), 4, 0, False),
    (3, 1, (2,), 3, 0, False),
    (3, 1, (2,), 2, 0, True),
    (3, 1, (3,), 4, 0, True),
    (3, 1, (3,), 2, 0, False),
    (3, 1, (1,), 4, 0, True),
    # Later turns never affect an earlier aggregate.
    (0, 1, (5,), 4, 0, False),
    # A change the aggregate already observed.
    (0, 1, (3,), 4, 1, False),
    (0, 1, (3, 3), 4, 1, True),
    # Below a degraded baseline (N = 5, baseline 3) nothing is read.
    (5, 3, (2,), 4, 0, False),
    (5, 3, (2,), 2, 0, False),
    (5, 3, (3,), 2, 0, True),
    # Clock reset: the observed generation is ahead of the clock.
    (0, 1, (), 4, 3, True),
    (0, 1, (2, 2), 4, 3, True),
)


@pytest.mark.parametrize(
    ("accelerated", "baseline", "changed_turns", "turn", "observed", "expected"),
    IS_STALE_CASES,
)
def test_is_stale_follows_the_evidence_chain(
    accelerated: int,
    baseline: int,
    changed_turns: tuple[int, ...],
    turn: int,
    observed: int,
    expected: bool,
) -> None:
    chain = _settings_chain(accelerated=accelerated, baseline=baseline)

    assert _clock(*changed_turns).is_stale(observed, chain.turns_read(turn)) is expected


def test_stored_observed_generation_for_current_stale_and_absent_priors() -> None:
    chain = _settings_chain(accelerated=0, baseline=1)
    observation = FleetAgeObservation(clock=_clock(2, 6), stamp=FleetAgeInputStamp(players=()))
    current_prior = replace(_stamped_aggregate(3), fleet_age_observed_generation=1)
    stale_prior = replace(_stamped_aggregate(3), fleet_age_observed_generation=0)

    assert stored_observed_generation(observation, None) == 2
    assert stored_observed_generation(observation, EvidencePrior(current_prior, chain)) == 2
    # A prior rewritten after this refine read it is judged as read: the change
    # behind the rewrite is newer than the prior this refine used.
    assert stored_observed_generation(observation, EvidencePrior(stale_prior, chain)) == 0
    assert observation.clock.is_stale(0, chain.turns_read(4))


def test_clock_reset_with_a_stale_prior_keeps_the_result_stale() -> None:
    chain = _settings_chain(accelerated=0, baseline=1)
    reset = FleetAgeObservation(clock=_clock(3), stamp=FleetAgeInputStamp(players=()))
    prior_from_before_reset = replace(_stamped_aggregate(3), fleet_age_observed_generation=4)

    stored = stored_observed_generation(reset, EvidencePrior(prior_from_before_reset, chain))

    assert stored == 4
    assert reset.clock.is_stale(stored, chain.turns_read(4))


def test_change_clock_codec_round_trip_and_v5_document() -> None:
    clock = _clock(4, 2, 4)
    assert fleet_age_change_clock_from_json(fleet_age_change_clock_to_json(clock)) == clock

    v5 = fleet_age_change_clock_from_json(
        {"generation": 255, "staleFromTurn": 2, "changes": [[254, 9], [255, 10]]}
    )
    assert v5 == FleetAgeChangeClock(generation=255, last_change_by_turn=())
    assert fleet_age_change_clock_to_json(v5) == {"generation": 255, "lastChangeByTurn": []}

    with pytest.raises(ValidationError):
        fleet_age_change_clock_from_json({"generation": 0})
    with pytest.raises(ValidationError):
        fleet_age_change_clock_from_json({"generation": 1, "lastChangeByTurn": [[True, 1]]})
    with pytest.raises(ValidationError):
        fleet_age_change_clock_from_json({"generation": 1, "lastChangeByTurn": [[1, 0]]})


def test_aggregate_codec_carries_the_observed_generation_and_decodes_v5_as_zero() -> None:
    aggregate = _stamped_aggregate(3, observed_generation=7)
    wire = homeworld_evidence_aggregate_to_json(aggregate)
    assert wire["fleetAgeObservedGeneration"] == 7
    assert homeworld_evidence_aggregate_from_json(wire) == aggregate

    v5_wire = dict(wire)
    del v5_wire["fleetAgeObservedGeneration"]
    assert homeworld_evidence_aggregate_from_json(v5_wire).fleet_age_observed_generation == 0
    with pytest.raises(ValidationError):
        homeworld_evidence_aggregate_from_json(wire | {"fleetAgeObservedGeneration": -1})


# --- Recording identity changes ---


def test_identity_change_records_the_clock_and_skips_unchanged_saves() -> None:
    storage = MemoryAssetBackend(initial={})
    homeworld = HomeworldLocatorPersistenceService(storage)
    fleet = FleetSnapshotPersistenceService(MemoryAssetBackend(initial={}))
    wire_fleet_age_identity_changed(fleet, homeworld)
    created = _ledger(1, 42, 7, final=False)
    fleet.put_ledger(7, 1, 4, 1, created)
    assert homeworld.get_fleet_age_change_clock(7, 1) == _clock(4)

    same_identity = replace(
        created,
        ledger=replace(created.ledger, records=list(created.ledger.records)),
    )
    fleet.put_ledger(7, 1, 4, 1, same_identity)
    assert homeworld.get_fleet_age_change_clock(7, 1) == _clock(4)

    fleet.put_ledger(7, 1, 4, 1, _ledger(1, 42, 8, final=True))
    fleet.put_ledger(7, 1, 2, 1, _ledger(1, 9, 1, final=False))
    delete_ledger_and_notify(fleet, 7, 1, 2, 1)
    assert homeworld.get_fleet_age_change_clock(7, 1) == _clock(4, 4, 2, 2)

    reloaded = HomeworldLocatorPersistenceService(storage)
    assert reloaded.get_fleet_age_change_clock(7, 1) == _clock(4, 4, 2, 2)
    assert reloaded.get_fleet_age_change_clock(7, 2) == FleetAgeChangeClock.empty()


def test_identity_callback_runs_after_the_ledger_file_is_readable() -> None:
    fleet = FleetSnapshotPersistenceService(MemoryAssetBackend(initial={}))
    seen: list[tuple[int, bool]] = []

    def on_changed(event: FleetAgeIdentityChanged) -> None:
        on_disk = fleet.get_ledger(event.game_id, event.perspective, event.turn, event.player_id)
        seen.append((event.turn, on_disk is not None))

    fleet.on_fleet_age_identity_changed = on_changed
    fleet.put_ledger(7, 1, 4, 1, _ledger(1, 42, 7, final=False))
    fleet.put_ledger(7, 1, 4, 1, _ledger(1, 42, 8, final=False))
    delete_ledger_and_notify(fleet, 7, 1, 4, 1)

    assert seen == [(4, True), (4, True), (4, False)]


def test_service_stack_records_fleet_age_identity_on_ledger_save() -> None:
    stack = build_service_stack(MemoryAssetBackend(initial={}))
    try:
        stack.analytics._fleet_persistence.put_ledger(
            7,
            1,
            4,
            1,
            _ledger(1, 42, 7, final=False),
        )
        check = stack.analytics.fleet_age_refetch_check(7, 1, 4, observed_generation=None)
        assert check.generation == 1
        assert check.is_stale is False
    finally:
        stack.analytics.shutdown_background_workers()


# --- Satisfaction ---


def test_satisfaction_reads_no_ledgers_and_does_not_walk_turns() -> None:
    persistence = HomeworldLocatorPersistenceService(MemoryAssetBackend(initial={}))
    turns = _turn_ladder()
    load_calls: list[int] = []

    def load_turn(turn_number: int):
        load_calls.append(turn_number)
        return turns.get(turn_number)

    services = replace(_services(persistence, turns), load_turn=load_turn)
    persistence.put_baseline(
        GAME_ID,
        PERSPECTIVE,
        _baseline_state(turns[1].settings, _candidate(10)),
        _stamped_aggregate(1),
    )
    for turn_number in range(2, 21):
        persistence.put_evidence_aggregate(GAME_ID, PERSPECTIVE, _stamped_aggregate(turn_number))

    evidence_reads: list[int] = []
    original = persistence.get_evidence_aggregate

    def track_evidence(game_id: int, perspective: int, turn_number: int):
        evidence_reads.append(turn_number)
        return original(game_id, perspective, turn_number)

    persistence.get_evidence_aggregate = track_evidence  # type: ignore[method-assign]
    with patch.object(FleetSnapshotPersistenceService, "get_ledger") as get_ledger:
        assert _is_current(services, 20)
        _record(persistence, 8)
        assert _is_current(services, 7)
        assert _is_current(services, 8) is False
        assert _is_current(services, 20) is False
        get_ledger.assert_not_called()
    assert evidence_reads == [20, 7, 8, 20]
    assert load_calls == []


def test_export_satisfaction_does_not_read_ledgers() -> None:
    turns = _turn_ladder()
    persistence, services, export_services = _seeded(turns)
    for turn_number in range(2, 6):
        persistence.put_evidence_aggregate(GAME_ID, PERSPECTIVE, _stamped_aggregate(turn_number))
    fleet = export_services["fleet"]
    with patch.object(
        fleet.persistence,
        "get_ledger",
        wraps=fleet.persistence.get_ledger,
    ) as get_ledger:
        assert is_homeworld_export_ensure_satisfied(
            _export_ctx(export_services, turns, 4),
            ExportScope(game_id=GAME_ID, perspective=PERSPECTIVE, turn=4),
        )
        get_ledger.assert_not_called()


def test_satisfaction_for_an_unstored_scope_turn_and_unreadable_baseline_settings() -> None:
    turns = _turn_ladder()
    persistence, services, export_services = _seeded(turns)
    persistence.put_evidence_aggregate(GAME_ID, PERSPECTIVE, _stamped_aggregate(7))
    unstored = ExportScope(game_id=GAME_ID, perspective=PERSPECTIVE, turn=7)
    ctx = _export_ctx(export_services, turns, 4)

    assert is_homeworld_export_ensure_satisfied(ctx, unstored)

    without_baseline_settings = replace(services, turn_settings=turn_settings_from({}.get))
    blind_ctx = _export_ctx(
        export_services | {ANALYTIC_ID: without_baseline_settings},
        turns,
        4,
    )
    assert is_homeworld_export_ensure_satisfied(blind_ctx, unstored) is False


def test_clock_reset_with_aggregates_kept_makes_every_aggregate_stale() -> None:
    turns = _turn_ladder()
    persistence, services, export_services = _seeded(turns)
    for turn in (1, 2, 3):
        _record(persistence, turn)
    assert _ensure(export_services, turns, 3)
    assert all(_is_current(services, turn) for turn in (1, 2, 3))

    persistence._storage.delete(
        HomeworldLocatorPersistenceService.fleet_age_change_clock_key(GAME_ID, PERSPECTIVE)
    )

    assert not any(_is_current(services, turn) for turn in (1, 2, 3))


# --- Refine, floor rewrite and baseline write ---


def test_change_on_the_main_chain_rerefines_it_and_a_window_change_never_covers_it() -> None:
    turns = _accelerated_ladder(10)
    persistence, services, export_services = _seeded(turns)
    assert _ensure(export_services, turns, 10)
    assert persistence.get_evidence_aggregate(GAME_ID, PERSPECTIVE, 2) is None
    first = {turn: _stored(persistence, turn) for turn in (3, 10)}

    _record(persistence, 3)
    assert _is_current(services, 1)
    assert not any(_is_current(services, turn) for turn in range(3, 11))
    assert _ensure(export_services, turns, 10)
    for turn in range(3, 11):
        assert _stored(persistence, turn).fleet_age_observed_generation == 1, turn
        assert _is_current(services, turn), turn
    assert _stored(persistence, 1).fleet_age_observed_generation == 0
    assert _stored(persistence, 10) != first[10]

    _record(persistence, 2)
    assert all(_is_current(services, turn) for turn in range(3, 11))
    assert _ensure(export_services, turns, 2)
    assert _stored(persistence, 2).fleet_age_observed_generation == 2
    assert _is_current(services, 10)


def test_ledger_delete_unsatisfies_its_chain_and_rerefine_keeps_a_later_aggregate() -> None:
    turns = _turn_ladder()
    turns[5] = replace(turns[4], settings=replace(turns[4].settings, turn=5))
    persistence, services, export_services = _seeded(turns)
    fleet = export_services["fleet"]
    owner = next(iter(iter_turn_players(turns[1]))).id
    assert _ensure(export_services, turns, 5)
    kept = _stored(persistence, 5)

    wire_fleet_age_identity_changed(fleet.persistence, persistence)
    delete_ledger_and_notify(fleet.persistence, GAME_ID, PERSPECTIVE, 3, owner)
    assert _is_current(services, 2)
    assert _is_current(services, 3) is False
    assert _is_current(services, 5) is False

    assert _ensure(export_services, turns, 4)
    assert _is_current(services, 4)
    assert _stored(persistence, 5) == kept
    assert _is_current(services, 5) is False


def test_v5_aggregates_from_game_691384_refine_on_export_ensure() -> None:
    turns = _accelerated_ladder(4)
    persistence, services, export_services = _seeded(turns)
    assert _ensure(export_services, turns, 2)
    assert _ensure(export_services, turns, 4)
    _downgrade_to_v5_shape(persistence._storage, [1, 2, 3, 4])
    assert not any(_is_current(services, turn) for turn in (1, 2, 3, 4))

    assert _ensure(export_services, turns, 4)

    for turn in (1, 3, 4):
        assert _is_current(services, turn), turn
        assert _stored(persistence, turn).fleet_age_observed_generation == 255, turn
    assert _is_current(services, 2) is False
    assert _ensure(export_services, turns, 2)
    assert _is_current(services, 2)


def test_change_between_the_clock_and_stamp_reads_leaves_the_aggregate_stale() -> None:
    turns = _turn_ladder()
    persistence, services, _export = _seeded(turns)
    from api.analytics.homeworld_locator import fleet_age_observation

    real_read = fleet_age_observation.read_fleet_age_input_stamp

    def save_during_read(fleet_persistence, *, game_id, perspective, turn):
        _record(persistence, turn.settings.turn)
        return real_read(fleet_persistence, game_id=game_id, perspective=perspective, turn=turn)

    with patch.object(fleet_age_observation, "read_fleet_age_input_stamp", save_during_read):
        ensure_homeworld_evidence_refined(
            services, shell_turn=turns[2], chain=services.evidence_chain(1)
        )

    assert _stored(persistence, 2).fleet_age_observed_generation == 0
    assert _is_current(services, 2) is False


def test_a_stale_prior_is_refined_anyway_and_stays_stale_until_rerefined() -> None:
    turns = _turn_ladder()
    persistence, services, export_services = _seeded(turns)
    assert _ensure(export_services, turns, 3)
    _record(persistence, 2)

    aggregate = ensure_homeworld_evidence_refined(
        services,
        shell_turn=turns[4],
        chain=services.evidence_chain(1),
    )

    assert aggregate == _stored(persistence, 4)
    assert aggregate.fleet_age_observed_generation == 0
    assert _is_current(services, 4) is False
    assert _ensure(export_services, turns, 4)
    assert _is_current(services, 3)
    assert _is_current(services, 4)
    assert _stored(persistence, 4).fleet_age_observed_generation == 1


def test_mid_ensure_change_on_the_prior_chain_completes_and_renders() -> None:
    turns = _turn_ladder()
    persistence, services, export_services = _seeded(turns)
    assert _ensure(export_services, turns, 3)
    real_step = evidence_ensure.compute_homeworld_evidence_refine_step

    def save_before_step(step_services, *, turn, chain):
        if turn.settings.turn == 4:
            _record(persistence, 3)
        return real_step(step_services, turn=turn, chain=chain)

    ctx = _export_ctx(export_services, turns, 4)
    with patch.object(
        evidence_ensure,
        "compute_homeworld_evidence_refine_step",
        save_before_step,
    ):
        view = materialize_homeworld_candidate_view(ctx, shell_turn=turns[4])

    assert view.available
    assert _stored(persistence, 4).fleet_age_observed_generation == 0
    assert _is_current(services, 4) is False
    assert _ensure(export_services, turns, 4)
    assert _is_current(services, 3)
    assert _is_current(services, 4)


def test_floor_rewrite_reads_baseline_stamps_only_when_the_floor_is_stale() -> None:
    turns = {1: replace(_load_turn(), settings=replace(_load_turn().settings, turn=1))}
    persistence, services, export_services = _seeded(turns)
    chain = services.evidence_chain(1)
    fleet = export_services["fleet"].persistence
    with patch.object(fleet, "get_ledger", wraps=fleet.get_ledger) as get_ledger:
        assert ensure_evidence_floor_algorithm_current(services, chain=chain) is False
        get_ledger.assert_not_called()

    _record(persistence, 1)
    with patch.object(fleet, "get_ledger", wraps=fleet.get_ledger) as get_ledger:
        assert ensure_evidence_floor_algorithm_current(services, chain=chain)
        assert get_ledger.call_count > 0
        assert {call.args[2] for call in get_ledger.call_args_list} == {1}
    stored = _stored(persistence, 1)
    assert stored.fleet_age_input_stamp is not None
    assert stored.fleet_age_observed_generation == 1
    assert _is_current(services, 1)


def test_floor_stale_from_a_baseline_change_is_current_after_an_orchestrated_ensure() -> None:
    turns = _turn_ladder()
    persistence, services, export_services = _seeded(turns)
    assert _ensure(export_services, turns, 2)
    _record(persistence, 1)
    assert not _is_current(services, 1)

    assert _ensure(export_services, turns, 2)

    assert _stored(persistence, 1).fleet_age_observed_generation == 1
    assert _stored(persistence, 2).fleet_age_observed_generation == 1
    assert _is_current(services, 1)
    assert _is_current(services, 2)


def test_baseline_floor_write_stores_the_generation_read_before_its_stamps() -> None:
    turns = _turn_ladder()
    persistence = HomeworldLocatorPersistenceService(MemoryAssetBackend(initial={}))
    services = _services(persistence, turns)
    export_services = _export_services(services, turns)
    _record(persistence, 1)
    _record(persistence, 3)

    assert _ensure(export_services, turns, 2)

    assert _stored(persistence, 1).fleet_age_observed_generation == 2
    assert _stored(persistence, 2).fleet_age_observed_generation == 2


def test_refine_step_completes_without_a_write_back_when_it_did_not_compute() -> None:
    turns = _turn_ladder()
    persistence, services, export_services = _seeded(turns)
    assert _ensure(export_services, turns, 2)

    def refine(turn: int):
        ctx = _export_ctx(export_services, turns, turn)
        scope = ComputeScope(
            analytic_id=ANALYTIC_ID,
            game_id=GAME_ID,
            perspective=PERSPECTIVE,
            turn=turn,
        )
        return run_homeworld_refine(build_homeworld_refine_job_wire(scope, ctx=ctx))

    assert refine(2).outcome == "complete"

    real_rewrite = evidence_ensure.ensure_evidence_floor_algorithm_current

    def save_after_rewrite(rewrite_services, *, chain, expected_generation):
        rewritten = real_rewrite(rewrite_services, chain=chain)
        _record(persistence, 1)
        return rewritten

    _record(persistence, 1)
    with patch.object(
        evidence_ensure,
        "ensure_evidence_floor_algorithm_current",
        save_after_rewrite,
    ):
        result = refine(1)

    floor = _stored(persistence, 1)
    assert result.outcome == "complete"
    assert homeworld_evidence_aggregate_from_json(result.payload["evidenceAggregate"]) == floor
    assert floor.fleet_age_observed_generation == 1
    assert _is_current(services, 1) is False


@pytest.mark.parametrize(("turn", "is_computed"), [(2, False), (3, True)])
def test_refine_step_probes_satisfaction_once_above_the_baseline(
    turn: int, is_computed: bool
) -> None:
    turns = _turn_ladder()
    persistence, services, export_services = _seeded(turns)
    assert _ensure(export_services, turns, 2)

    with patch.object(
        evidence_ensure,
        "current_shell_evidence_aggregate",
        wraps=current_shell_evidence_aggregate,
    ) as probe:
        step = refine_homeworld_evidence_step(
            services, turn=turns[turn], chain=services.evidence_chain(1)
        )

    assert probe.call_count == 1
    assert step.computed is is_computed
    if not is_computed:
        assert step.aggregate == _stored(persistence, turn)


def test_refine_step_at_the_baseline_returns_the_rewritten_floor() -> None:
    turns = _turn_ladder()
    persistence, services, _ = _seeded(turns)
    _record(persistence, 1)

    with patch.object(
        evidence_ensure,
        "current_shell_evidence_aggregate",
        wraps=current_shell_evidence_aggregate,
    ) as probe:
        step = refine_homeworld_evidence_step(
            services, turn=turns[1], chain=services.evidence_chain(1)
        )

    assert probe.call_count == 1
    assert step.computed is False
    assert step.aggregate == _stored(persistence, 1)
    assert step.aggregate.fleet_age_observed_generation == 1
    assert _is_current(services, 1)


def test_refine_step_rejects_a_chain_rooted_off_the_game_global_baseline() -> None:
    turns = _turn_ladder()
    _, services, export_services = _seeded(turns)
    assert _ensure(export_services, turns, 2)

    with pytest.raises(ValidationError, match="chain baseline_turn does not match"):
        compute_homeworld_evidence_refine_step(
            services, turn=turns[3], chain=services.evidence_chain(2)
        )


def test_refine_step_rejects_a_satisfied_aggregate_rooted_off_the_game_global_baseline() -> None:
    turns = _turn_ladder()
    persistence, services, export_services = _seeded(turns)
    assert _ensure(export_services, turns, 2)
    state = persistence.get_game_state(GAME_ID)
    assert state is not None
    persistence.put_game_state(GAME_ID, replace(state, baseline_turn=2))

    with pytest.raises(ValidationError, match="chain baseline_turn does not match"):
        refine_homeworld_evidence_step(services, turn=turns[2], chain=services.evidence_chain(1))


@pytest.mark.parametrize(("turn", "is_computed"), [(2, False), (3, True)])
def test_refine_step_elapsed_covers_the_satisfaction_probe(turn: int, is_computed: bool) -> None:
    turns = _turn_ladder()
    _, services, export_services = _seeded(turns)
    assert _ensure(export_services, turns, 2)
    probe_seconds = 0.05

    def slow_probe(*args, **kwargs):
        time.sleep(probe_seconds)
        return current_shell_evidence_aggregate(*args, **kwargs)

    with patch.object(evidence_ensure, "current_shell_evidence_aggregate", slow_probe):
        step = refine_homeworld_evidence_step(
            services, turn=turns[turn], chain=services.evidence_chain(1)
        )

    assert step.computed is is_computed
    assert step.step_elapsed_ms >= probe_seconds * 1000.0


def test_baseline_step_that_only_read_keeps_a_concurrent_baseline_write() -> None:
    turns = _turn_ladder()
    persistence, _, export_services = _seeded(turns)
    assert _ensure(export_services, turns, 2)
    state = persistence.get_game_state(GAME_ID)
    assert state is not None
    concurrent_state = replace(state, candidates=(*state.candidates, _candidate(11)))
    concurrent_floor = replace(_stored(persistence, 1), origin_distance_evidence_through_turn=1)
    real_baseline = compute_orchestration.compute_homeworld_baseline

    def write_after_baseline_read(ctx, *, shell_turn):
        result = real_baseline(ctx, shell_turn=shell_turn)
        assert result.recomputed is False
        persistence.put_baseline(GAME_ID, PERSPECTIVE, concurrent_state, concurrent_floor)
        return result

    with patch.object(
        compute_orchestration,
        "compute_homeworld_baseline",
        write_after_baseline_read,
    ):
        assert _ensure(export_services, turns, 3)

    assert persistence.get_game_state(GAME_ID) == concurrent_state
    assert _stored(persistence, 1) == concurrent_floor
    assert _stored(persistence, 3).turn == 3


def test_layout_prior_write_back_keeps_the_observed_generation() -> None:
    turns = _turn_ladder()
    persistence, services, export_services = _seeded(turns)
    _record(persistence, 3)
    ctx = _export_ctx(export_services, turns, 3)

    materialize_homeworld_candidate_view(ctx, shell_turn=turns[3])

    stored = _stored(persistence, 3)
    assert stored.layout_prior_algorithm_version == LAYOUT_PRIOR_ALGORITHM_VERSION
    assert stored.fleet_age_observed_generation == 1
    assert _is_current(services, 3)


# --- Production map path ---


@pytest.fixture
def map_stack():
    storage = MemoryAssetBackend(initial={})
    TurnSource(sample_turn=_load_turn(), accelerated_turns=3).store(storage, range(1, 5))
    stack = build_service_stack(storage)
    try:
        yield storage, stack.analytics
    finally:
        stack.analytics.shutdown_background_workers()


def _map_is_current(storage: StorageBackend, turn: int) -> bool:
    persistence = HomeworldLocatorPersistenceService(storage)
    chain = HomeworldEvidenceChain.from_baseline(
        StoredTurnInfoReader(storage).settings,
        game_id=GAME_ID,
        perspective=PERSPECTIVE,
        baseline_turn=1,
    )
    aggregate = persistence.get_evidence_aggregate(GAME_ID, PERSPECTIVE, turn)
    clock = persistence.get_fleet_age_change_clock(GAME_ID, PERSPECTIVE)
    return aggregate is not None and evidence_aggregate_is_current(
        aggregate, chain=chain, clock=clock
    )


def test_v5_aggregates_from_game_691384_render_on_the_map_path(map_stack) -> None:
    storage, analytics = map_stack
    analytics.get_turn_analytics(GAME_ID, PERSPECTIVE, 2, ANALYTIC_ID)
    analytics.get_turn_analytics(GAME_ID, PERSPECTIVE, 4, ANALYTIC_ID)
    _downgrade_to_v5_shape(storage, [1, 2, 3, 4])

    analytics.get_turn_analytics(GAME_ID, PERSPECTIVE, 4, ANALYTIC_ID)

    assert [_map_is_current(storage, turn) for turn in (1, 2, 3, 4)] == [True, False, True, True]
    analytics.get_turn_analytics(GAME_ID, PERSPECTIVE, 2, ANALYTIC_ID)
    assert _map_is_current(storage, 2)


def test_mid_ensure_change_renders_on_the_map_path(map_stack) -> None:
    storage, analytics = map_stack
    analytics.get_turn_analytics(GAME_ID, PERSPECTIVE, 3, ANALYTIC_ID)
    persistence = HomeworldLocatorPersistenceService(storage)
    real_step = evidence_ensure.compute_homeworld_evidence_refine_step

    def save_before_step(step_services, *, turn, chain):
        if turn.settings.turn == 4:
            _record(persistence, 3)
        return real_step(step_services, turn=turn, chain=chain)

    with patch.object(
        evidence_ensure,
        "compute_homeworld_evidence_refine_step",
        save_before_step,
    ):
        stale_payload = analytics.get_turn_analytics(GAME_ID, PERSPECTIVE, 4, ANALYTIC_ID)

    assert _map_is_current(storage, 4) is False
    served = stale_payload["fleetAgeObservedGeneration"]
    assert served == _stored(persistence, 4).fleet_age_observed_generation
    assert analytics.fleet_age_refetch_check(
        GAME_ID, PERSPECTIVE, 4, observed_generation=served
    ).is_stale
    current_payload = analytics.get_turn_analytics(GAME_ID, PERSPECTIVE, 4, ANALYTIC_ID)
    assert _map_is_current(storage, 3)
    assert _map_is_current(storage, 4)
    assert not analytics.fleet_age_refetch_check(
        GAME_ID,
        PERSPECTIVE,
        4,
        observed_generation=current_payload["fleetAgeObservedGeneration"],
    ).is_stale
