"""Stored scoreboard rows compare a missing generation as 0 against the fleet mark."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from api.analytics.evidence_gap import EvidenceGapKind
from api.analytics.export_context import make_analytic_query_context
from api.analytics.export_types import ExportScope
from api.analytics.fleet.constants import FLEET_MATERIALIZATION_VERSION
from api.analytics.fleet.persistence import FleetSnapshotPersistenceService
from api.analytics.fleet.serialization import fleet_evidence_mark_to_json
from api.analytics.fleet.types import FleetEvidenceMark, PersistedFleetLedger
from api.analytics.military_score_inference.inference_scheduler import InferenceRowScheduler
from api.analytics.military_score_inference.inference_stream_rows import (
    ImmediateRowAdmission,
    _stamp_live_complete_evidence,
    session_domain_event_to_wire_events,
)
from api.analytics.military_score_inference.inference_stream_scope import InferenceStreamScope
from api.analytics.military_score_inference.inference_stream_session import (
    InferenceRowStreamSession,
)
from api.analytics.military_score_inference.inference_table_stream_controller import (
    InferenceTableStreamController,
)
from api.analytics.military_score_inference.models import InferenceResult
from api.analytics.military_score_inference.row_complete_factory import row_complete_with_summary
from api.analytics.military_score_inference.search_effort import DEFAULT_SEARCH_EFFORT_LEVEL
from api.analytics.military_score_inference.solver import STATUS_EXACT
from api.analytics.options import TurnAnalyticsOptions
from api.analytics.scoreboard_evidence import (
    annotate_scoreboard_paint,
    scoreboard_row_evidence_gaps,
    stamp_scoreboard_row_for_context,
)
from api.analytics.scores.exports import _persist_immediate_row_admission
from api.concepts.accelerated_scoreboard import prior_chain_turn
from api.serialization.inference_row_persistence import PersistedInferenceRow
from api.services.evidence_bump import ledger_deletes_for
from api.services.inference_invalidation_service import InferenceInvalidationService
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.services.player_scores_row_sweep import RowsSuperseded, ScoresRowLocation
from api_test_support.export_chain_test_fixtures import (
    PROCESS_SCOPE_NODE_VIEWS,
    SettingsOnlyTurnFacts,
    fixed_turn_settings,
)
from api_test_support.fleet_compute_services_helpers import fleet_compute_services_over_turns

from tests.fleet_fixtures import final_fleet_ledger, refuse_whole_ledger_reads
from tests.inference_observation_helpers import reported_row_observation
from tests.off_mode_catch_up_helpers import write_evidence_mark
from tests.scores_exports_helpers import (
    ADMIT_EVERY_WRITE,
    FINISHED_SEARCH_EFFORT,
    GAME_ID,
    scores_export_context,
)

_API_ROOT = Path(__file__).resolve().parents[1] / "api"
_MARK_READER_SOURCES = (
    _API_ROOT / "analytics/military_score_inference/inference_table_stream_controller.py",
    _API_ROOT / "analytics/military_score_inference/inference_stream_rows.py",
    _API_ROOT / "analytics/scores/exports.py",
    _API_ROOT / "services/inference_row_persistence_service.py",
)


def _dead_complete() -> dict[str, object]:
    return {
        "type": "complete",
        "status": "dead",
        "summary": "Player is dead",
        "solutionCount": 0,
        "isComplete": True,
    }


def _stored_skip(persistence: InferenceRowPersistenceService, *, turn: int, player_id: int) -> None:
    persistence.put_row_without_notify(
        GAME_ID,
        1,
        turn,
        player_id,
        PersistedInferenceRow(
            status="dead",
            summary="Player is dead",
            solution_count=0,
            is_complete=True,
            solutions=[],
        ),
    )


def _context_with_mark(storage, turn, *, player_id: int, mark: int, persistence):
    fleet_persistence = FleetSnapshotPersistenceService(storage)
    if mark != 0:
        storage.put(
            fleet_persistence.evidence_mark_key(GAME_ID, 1, player_id),
            fleet_evidence_mark_to_json(FleetEvidenceMark(evidence_generation=mark)),
        )
    return _query_context(turn, fleet_persistence=fleet_persistence, persistence=persistence)


def _query_context(turn, *, fleet_persistence, persistence):
    return make_analytic_query_context(
        turn,
        TurnAnalyticsOptions(),
        game_id=GAME_ID,
        perspective=1,
        export_services={
            "fleet": fleet_compute_services_over_turns(
                persistence=fleet_persistence,
                game_id=GAME_ID,
                perspective=1,
                load_turn=lambda turn_number: turn if turn_number == turn.settings.turn else None,
                scope_views=PROCESS_SCOPE_NODE_VIEWS,
            ),
            "scores": scores_export_context(
                fleet_persistence=fleet_persistence,
                persistence=persistence,
                turn_settings=fixed_turn_settings(turn.settings),
            ),
        },
    )


def _controller(sample_turn, persistence, query_context) -> InferenceTableStreamController:
    player_id = sample_turn.scores[0].ownerid
    return InferenceTableStreamController(
        scope=InferenceStreamScope(
            game_id=GAME_ID,
            perspective=1,
            turn_number=sample_turn.settings.turn,
        ),
        stream_token="scoreboard-evidence",
        turn=sample_turn,
        reload_host_turn=lambda: sample_turn,
        player_ids=(player_id,),
        scheduler=InferenceRowScheduler(worker_count=0),
        game_id=GAME_ID,
        perspective=1,
        persistence=persistence,
        query_context=query_context,
        search_effort_level=DEFAULT_SEARCH_EFFORT_LEVEL,
    )


def _replay_dead_skip(controller, player_id: int) -> dict[str, object]:
    dispatched = controller.dispatch_admission(
        player_id,
        ImmediateRowAdmission(events=(_dead_complete(),)),
    )
    assert len(dispatched.wire_events) == 1
    return dispatched.wire_events[0]


def test_replay_of_a_stored_skip_row_paints_no_gaps_behind_a_positive_mark(
    sample_turn,
    persistence,
    memory_backend,
):
    player_id = sample_turn.scores[0].ownerid
    turn = sample_turn.settings.turn
    _stored_skip(persistence, turn=turn, player_id=player_id)
    stored_json = memory_backend.get(persistence.row_store_key(GAME_ID, 1, turn, player_id))
    assert "evidenceGeneration" not in stored_json

    controller = _controller(
        sample_turn,
        persistence,
        _context_with_mark(
            memory_backend,
            sample_turn,
            player_id=player_id,
            mark=4,
            persistence=persistence,
        ),
    )
    event = _replay_dead_skip(controller, player_id)
    assert event["status"] == "dead"
    assert event["evidenceGaps"] == []
    assert "evidenceGeneration" not in event
    assert "evidenceMark" not in event


def test_replay_without_a_stored_row_stays_unmarked(sample_turn, persistence, memory_backend):
    player_id = sample_turn.scores[0].ownerid
    controller = _controller(
        sample_turn,
        persistence,
        _context_with_mark(
            memory_backend,
            sample_turn,
            player_id=player_id,
            mark=4,
            persistence=persistence,
        ),
    )
    event = _replay_dead_skip(controller, player_id)
    assert event["type"] == "complete"
    assert event["status"] == "dead"
    assert "evidenceGaps" not in event
    assert event.get("type") != "no_stored_row"


def test_both_write_paths_call_the_persist_stamp(
    monkeypatch: pytest.MonkeyPatch,
    sample_turn,
    persistence,
    memory_backend,
) -> None:
    calls: list[tuple[int, int]] = []
    real = stamp_scoreboard_row_for_context

    def spy(row, query_context, *, game_id, perspective, player_id):
        calls.append((game_id, player_id))
        return real(
            row,
            query_context,
            game_id=game_id,
            perspective=perspective,
            player_id=player_id,
        )

    monkeypatch.setattr(
        "api.services.inference_row_persistence_service.stamp_scoreboard_row_for_context",
        spy,
    )
    monkeypatch.setattr(
        "api.analytics.scores.exports.stamp_scoreboard_row_for_context",
        spy,
    )

    turn = sample_turn.settings.turn
    durable_player = 41
    immediate_player = 42
    fleet_persistence = FleetSnapshotPersistenceService(memory_backend)
    for player_id in (durable_player, immediate_player):
        memory_backend.put(
            fleet_persistence.evidence_mark_key(GAME_ID, 1, player_id),
            fleet_evidence_mark_to_json(FleetEvidenceMark(evidence_generation=5)),
        )
    context = _context_with_mark(
        memory_backend,
        sample_turn,
        player_id=durable_player,
        mark=0,
        persistence=persistence,
    )

    persistence.persist_row_complete_guarded(
        row_complete_with_summary(
            InferenceResult(status=STATUS_EXACT, solutions=(), diagnostics={}),
            summary="Best build",
        ),
        guard=ADMIT_EVERY_WRITE,
        game_id=GAME_ID,
        perspective=1,
        host_turn=turn,
        player_id=durable_player,
        query_context=context,
        on_walk=False,
        search_effort=FINISHED_SEARCH_EFFORT,
        run_id="run",
        improves_stored_row=False,
    )
    _persist_immediate_row_admission(
        persistence,
        ExportScope(game_id=GAME_ID, perspective=1, turn=turn, player_id=immediate_player),
        immediate_player,
        ImmediateRowAdmission(events=(_dead_complete(),)),
        query_context=context,
        guard=ADMIT_EVERY_WRITE,
    )

    assert calls == [(GAME_ID, durable_player), (GAME_ID, immediate_player)]
    durable = persistence.get_row(GAME_ID, 1, turn, durable_player)
    immediate = persistence.get_row(GAME_ID, 1, turn, immediate_player)
    assert durable is not None and durable.evidence_generation == 5
    assert immediate is not None and immediate.evidence_generation == 5


def test_live_durable_complete_reads_the_generation_persist_just_wrote(
    sample_turn,
    persistence,
    memory_backend,
) -> None:
    """Ordering contract: persist stamps the row, then the live paint reads it.

    The row is stamped with mark 3 over a final prior on that mark, so the
    paint has no gaps: it reads the generation the write stored.
    """
    player_id = sample_turn.scores[0].ownerid
    turn = sample_turn.settings.turn
    context = _context_with_mark(
        memory_backend,
        sample_turn,
        player_id=player_id,
        mark=3,
        persistence=persistence,
    )
    FleetSnapshotPersistenceService(memory_backend).put_ledger(
        GAME_ID,
        1,
        prior_chain_turn(sample_turn.settings, turn),
        player_id,
        final_fleet_ledger(player_id),
    )
    complete = row_complete_with_summary(
        InferenceResult(status=STATUS_EXACT, solutions=(), diagnostics={}),
        summary="Best build",
    )
    persistence.persist_row_complete_guarded(
        complete,
        guard=ADMIT_EVERY_WRITE,
        game_id=GAME_ID,
        perspective=1,
        host_turn=turn,
        player_id=player_id,
        query_context=context,
        on_walk=False,
        search_effort=FINISHED_SEARCH_EFFORT,
        run_id="run",
        improves_stored_row=False,
    )
    session = InferenceRowStreamSession(
        player_id=player_id,
        observation=reported_row_observation(sample_turn.scores[0], sample_turn),
        turn=sample_turn,
        game_id=GAME_ID,
        perspective=1,
        turn_number=turn,
        persistence=persistence,
        query_context=context,
    )
    wire = session_domain_event_to_wire_events(session, complete)
    stored = persistence.get_row(GAME_ID, 1, turn, player_id)
    assert stored is not None
    assert len(wire) == 1
    assert stored.evidence_generation == 3
    assert wire[0]["evidenceGaps"] == []


def test_live_complete_paints_the_stored_row_gaps_not_the_mark_it_reads(
    sample_turn,
    persistence,
    memory_backend,
) -> None:
    player_id = sample_turn.scores[0].ownerid
    turn = sample_turn.settings.turn
    _stored_skip(persistence, turn=turn, player_id=player_id)
    context = _context_with_mark(
        memory_backend,
        sample_turn,
        player_id=player_id,
        mark=4,
        persistence=persistence,
    )
    session = InferenceRowStreamSession(
        player_id=player_id,
        observation=reported_row_observation(sample_turn.scores[0], sample_turn),
        turn=sample_turn,
        game_id=GAME_ID,
        perspective=1,
        turn_number=turn,
        persistence=persistence,
        query_context=context,
    )
    complete = row_complete_with_summary(
        InferenceResult(status=STATUS_EXACT, solutions=(), diagnostics={}),
        summary="Best build",
    )
    wire = session_domain_event_to_wire_events(session, complete)
    assert wire[0]["evidenceGaps"] == ["fleet_history_behind_mark", "prior_fleet_incomplete"]


def test_missing_generation_on_a_stored_row_is_zero_and_a_missing_row_is_unmarked(
    sample_turn,
    persistence,
    memory_backend,
) -> None:
    event = {**_dead_complete(), "status": STATUS_EXACT}
    player_id = sample_turn.scores[0].ownerid
    stored = PersistedInferenceRow(
        status="dead",
        summary="Player is dead",
        solution_count=0,
        is_complete=True,
        solutions=[],
        evidence_generation=True,  # type: ignore[arg-type]
    )

    class _Rows:
        def __init__(self, row: PersistedInferenceRow | None) -> None:
            self._row = row

        def get_row(
            self,
            game_id: int,
            perspective: int,
            host_turn: int,
            player_id: int,
        ) -> PersistedInferenceRow | None:
            del game_id, perspective, host_turn, player_id
            return self._row

    context = _context_with_mark(
        memory_backend,
        sample_turn,
        player_id=player_id,
        mark=2,
        persistence=persistence,
    )
    marked = annotate_scoreboard_paint(
        event,
        persistence=_Rows(stored),
        query_context=context,
        game_id=GAME_ID,
        perspective=1,
        settings=sample_turn.settings,
        player_id=player_id,
    )
    # The bool generation reads as 0, which is off mark 2.
    assert marked["evidenceGaps"] == ["fleet_history_behind_mark", "prior_fleet_incomplete"]

    unmarked = annotate_scoreboard_paint(
        event,
        persistence=_Rows(None),
        query_context=context,
        game_id=GAME_ID,
        perspective=1,
        settings=sample_turn.settings,
        player_id=player_id,
    )
    assert unmarked is event
    assert "evidenceGaps" not in unmarked

    progress = {"type": "progress"}
    assert (
        annotate_scoreboard_paint(
            progress,
            persistence=_Rows(stored),
            query_context=context,
            game_id=GAME_ID,
            perspective=1,
            settings=sample_turn.settings,
            player_id=player_id,
        )
        is progress
    )

    unchanged = stamp_scoreboard_row_for_context(
        stored,
        None,
        game_id=GAME_ID,
        perspective=1,
        player_id=player_id,
    )
    assert unchanged.evidence_generation is True
    # Absent fleet mark reads as generation 0. Use a player with no mark written.
    zero_player = player_id + 1
    stamped = stamp_scoreboard_row_for_context(
        stored,
        _context_with_mark(
            memory_backend,
            sample_turn,
            player_id=zero_player,
            mark=0,
            persistence=persistence,
        ),
        game_id=GAME_ID,
        perspective=1,
        player_id=zero_player,
    )
    assert stamped.evidence_generation == 0


def test_mark_readers_do_not_import_the_fleet_analytic() -> None:
    for path in _MARK_READER_SOURCES:
        text = path.read_text()
        assert "fleet.injected_services" not in text
        assert "fleet_evidence_generation_for_player" not in text


BEHIND = EvidenceGapKind.FLEET_HISTORY_BEHIND_MARK
PRIOR = EvidenceGapKind.PRIOR_FLEET_INCOMPLETE


def _prior(generation: int, *, is_final: bool = True) -> PersistedFleetLedger:
    final = final_fleet_ledger(1)
    if not is_final:
        final = replace(
            final, provenance=replace(final.provenance, prior_ledger_at_n_minus_1=False)
        )
    return replace(
        final, materialization_version=FLEET_MATERIALIZATION_VERSION, evidence_generation=generation
    )


def _row_gaps(
    settings,
    *,
    turn: int,
    row_generation: int,
    mark: FleetEvidenceMark | None,
    prior_ledger: PersistedFleetLedger | None,
    is_skip: bool = False,
) -> frozenset[EvidenceGapKind]:
    return scoreboard_row_evidence_gaps(
        row_generation,
        is_skip=is_skip,
        turn_number=turn,
        settings=settings,
        mark=mark,
        prior_ledger=prior_ledger,
    )


@pytest.mark.parametrize(
    ("row_generation", "mark", "prior_generation"),
    [
        (0, FleetEvidenceMark(9, 24), 7),
        (0, FleetEvidenceMark(47, 49), 7),
        (1, FleetEvidenceMark(1, 11), 1),
    ],
    ids=["players 2-11, lowest mark", "players 2-11, highest mark", "player 1"],
)
def test_turn_ten_rows_from_the_report_have_no_gaps(
    sample_turn, row_generation, mark, prior_generation
):
    """Every player's prior (turn 9) is below ``appliesFromTurn`` or on the generation."""
    settings = replace(sample_turn.settings, acceleratedturns=0)

    assert (
        _row_gaps(
            settings,
            turn=10,
            row_generation=row_generation,
            mark=mark,
            prior_ledger=_prior(prior_generation),
        )
        == frozenset()
    )


@pytest.mark.parametrize("applies_from_turn", [8, 9], ids=["prior after", "prior at"])
def test_a_stale_stamp_with_its_prior_at_or_after_applies_from_is_behind_the_mark(
    sample_turn, applies_from_turn
):
    settings = replace(sample_turn.settings, acceleratedturns=0)

    assert _row_gaps(
        settings,
        turn=10,
        row_generation=4,
        mark=FleetEvidenceMark(5, applies_from_turn),
        prior_ledger=_prior(5),
    ) == {BEHIND}


@pytest.mark.parametrize(
    ("accelerated_turns", "turn"),
    [(0, 1), (6, 6)],
    ids=["turn 1", "first reliable accelerated turn"],
)
def test_a_row_with_no_prior_chain_turn_has_no_gaps(sample_turn, accelerated_turns, turn):
    """It reads no fleet, so neither the stamp nor a missing prior is a gap."""
    settings = replace(sample_turn.settings, acceleratedturns=accelerated_turns)
    assert prior_chain_turn(settings, turn) is None

    assert (
        _row_gaps(
            settings, turn=turn, row_generation=0, mark=FleetEvidenceMark(5, 1), prior_ledger=None
        )
        == frozenset()
    )


def test_accelerated_window_rows_take_the_turn_before_as_prior(sample_turn):
    """Rows 2..N-1 chain to T-1, and superseding row N deletes every such prior but turn 1."""
    accelerated_turns = 6
    settings = replace(sample_turn.settings, acceleratedturns=accelerated_turns)
    mark = FleetEvidenceMark(5, 3)
    window = range(2, accelerated_turns)

    for turn in window:
        assert prior_chain_turn(settings, turn) == turn - 1
        assert (
            _row_gaps(settings, turn=turn, row_generation=5, mark=mark, prior_ledger=_prior(5))
            == frozenset()
        ), turn
        assert _row_gaps(settings, turn=turn, row_generation=5, mark=mark, prior_ledger=None) == {
            PRIOR
        }, turn

    (stale,) = ledger_deletes_for(
        RowsSuperseded.from_listing(GAME_ID, (ScoresRowLocation(1, accelerated_turns, 7),)),
        fixed_turn_settings(settings),
    )
    assert {turn - 1 for turn in window if turn - 1 > 1} <= stale.turns


def test_a_skip_row_has_no_gaps(sample_turn):
    settings = replace(sample_turn.settings, acceleratedturns=0)

    assert (
        _row_gaps(
            settings,
            turn=10,
            row_generation=0,
            mark=FleetEvidenceMark(5, 1),
            prior_ledger=None,
            is_skip=True,
        )
        == frozenset()
    )


def test_a_row_without_a_fleet_mark_has_no_gaps(sample_turn):
    settings = replace(sample_turn.settings, acceleratedturns=0)

    assert (
        _row_gaps(settings, turn=10, row_generation=0, mark=None, prior_ledger=None) == frozenset()
    )


@pytest.mark.parametrize(
    "prior_ledger",
    [None, _prior(5, is_final=False), _prior(4)],
    ids=["missing", "not final", "final but behind the mark"],
)
def test_a_prior_that_is_not_ensure_final_is_incomplete(sample_turn, prior_ledger):
    settings = replace(sample_turn.settings, acceleratedturns=0)

    assert _row_gaps(
        settings,
        turn=10,
        row_generation=5,
        mark=FleetEvidenceMark(5, 8),
        prior_ledger=prior_ledger,
    ) == {PRIOR}


@pytest.mark.parametrize(
    ("applies_from_offset", "expected"),
    [(-1, frozenset({BEHIND, PRIOR})), (2, frozenset())],
    ids=["appliesFromTurn at or below T-1", "appliesFromTurn above T"],
)
def test_a_row_that_bumps_the_mark_reads_its_own_bump(
    sample_turn, persistence, memory_backend, applies_from_offset, expected
):
    """A durable persist at T stamps the old generation, then the bump widens the mark to T.

    Below T-1 the prior stays behind the new generation; above T the mark moves
    back to T, which leaves the prior below it.
    """
    player_id = sample_turn.scores[0].ownerid
    turn = sample_turn.settings.turn
    fleet_persistence = FleetSnapshotPersistenceService(memory_backend)
    fleet_persistence.put_ledger(
        GAME_ID, 1, turn - 1, player_id, final_fleet_ledger(player_id), evidence_generation=3
    )
    write_evidence_mark(
        fleet_persistence,
        GAME_ID,
        1,
        player_id,
        generation=3,
        applies_from=turn + applies_from_offset,
    )
    InferenceInvalidationService(
        persistence,
        fleet_persistence=fleet_persistence,
        stored_turn_facts=SettingsOnlyTurnFacts(fixed_turn_settings(sample_turn.settings)),
    ).wire_fleet_invalidation_to_persistence()

    persistence.persist_row_complete_guarded(
        row_complete_with_summary(
            InferenceResult(status=STATUS_EXACT, solutions=(), diagnostics={}),
            summary="Best build",
        ),
        guard=ADMIT_EVERY_WRITE,
        game_id=GAME_ID,
        perspective=1,
        host_turn=turn,
        player_id=player_id,
        query_context=_query_context(
            sample_turn, fleet_persistence=fleet_persistence, persistence=persistence
        ),
        on_walk=False,
        search_effort=FINISHED_SEARCH_EFFORT,
        run_id="run",
        improves_stored_row=False,
    )

    mark = fleet_persistence.evidence_mark(GAME_ID, 1, player_id)
    stored = persistence.get_row(GAME_ID, 1, turn, player_id)
    assert stored is not None and stored.evidence_generation == 3
    assert mark.evidence_generation == 4
    assert mark.applies_from_turn == min(turn, turn + applies_from_offset)
    assert (
        _row_gaps(
            sample_turn.settings,
            turn=turn,
            row_generation=stored.evidence_generation,
            mark=mark,
            prior_ledger=fleet_persistence.get_ledger(GAME_ID, 1, turn - 1, player_id),
        )
        == expected
    )


def test_every_live_complete_paints_the_stored_row(sample_turn, persistence, memory_backend):
    """A non-durable complete does not replace the stored row, so it paints that row's gaps."""
    player_id = sample_turn.scores[0].ownerid
    turn = sample_turn.settings.turn
    _stored_skip(persistence, turn=turn, player_id=player_id)
    session = InferenceRowStreamSession(
        player_id=player_id,
        observation=reported_row_observation(sample_turn.scores[0], sample_turn),
        turn=sample_turn,
        game_id=GAME_ID,
        perspective=1,
        turn_number=turn,
        persistence=persistence,
        query_context=_context_with_mark(
            memory_backend,
            sample_turn,
            player_id=player_id,
            mark=4,
            persistence=persistence,
        ),
    )
    progress = {"type": "progress"}
    painted = _stamp_live_complete_evidence(
        session,
        [progress, {"type": "complete", "status": "cancelled", "summary": "Cancelled"}],
    )
    assert painted[0] is progress
    assert painted[1]["evidenceGaps"] == ["fleet_history_behind_mark", "prior_fleet_incomplete"]


def test_a_stale_version_prior_is_peeked_and_reads_as_incomplete(
    monkeypatch: pytest.MonkeyPatch,
    sample_turn,
    persistence,
    memory_backend,
) -> None:
    """The paint peeks at the prior's metadata: no stale-version delete, no epoch bump."""
    player_id = sample_turn.scores[0].ownerid
    turn = sample_turn.settings.turn
    prior_turn = prior_chain_turn(sample_turn.settings, turn)
    assert prior_turn is not None
    fleet_persistence = FleetSnapshotPersistenceService(memory_backend)
    fleet_persistence.put_ledger(GAME_ID, 1, prior_turn, player_id, final_fleet_ledger(player_id))
    prior_key = fleet_persistence.ledger_key(GAME_ID, 1, prior_turn, player_id)
    stale = memory_backend.get(prior_key)
    stale["materializationVersion"] = FLEET_MATERIALIZATION_VERSION - 1
    memory_backend.put(prior_key, stale)
    prior_epoch = fleet_persistence.turn_invalidation_generation(GAME_ID, 1, player_id, prior_turn)
    persistence.put_row_without_notify(
        GAME_ID,
        1,
        turn,
        player_id,
        PersistedInferenceRow(
            status=STATUS_EXACT,
            summary="Best build",
            solution_count=0,
            is_complete=True,
            solutions=[],
        ),
    )

    refuse_whole_ledger_reads(monkeypatch)
    context = _query_context(
        sample_turn, fleet_persistence=fleet_persistence, persistence=persistence
    )

    painted = annotate_scoreboard_paint(
        {"type": "stored_row", "status": STATUS_EXACT},
        persistence=persistence,
        query_context=context,
        game_id=GAME_ID,
        perspective=1,
        settings=sample_turn.settings,
        player_id=player_id,
    )

    assert painted["evidenceGaps"] == ["prior_fleet_incomplete"]
    assert memory_backend.get(prior_key) is not None
    assert (
        fleet_persistence.turn_invalidation_generation(GAME_ID, 1, player_id, prior_turn)
        == prior_epoch
    )
