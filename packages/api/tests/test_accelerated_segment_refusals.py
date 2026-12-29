"""Each accelerated segment is judged alone, and batch and stream show the same row for it."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.military_score_inference import analytic
from api.analytics.military_score_inference.actions import ActionCatalog, build_inference_problem
from api.analytics.military_score_inference.inference_path import AcceleratedPath
from api.analytics.military_score_inference.inference_row_runner import (
    InferenceTierJobCallbacks,
    TierJobRowComplete,
    run_inference_tier_job,
)
from api.analytics.military_score_inference.inference_stream_domain_events import RowComplete
from api.analytics.military_score_inference.inference_stream_orchestration import (
    InferenceStreamOrchestration,
    new_ladder_state,
)
from api.analytics.military_score_inference.inference_stream_session import (
    InferenceRowStreamSession,
)
from api.analytics.military_score_inference.inference_target import AcceleratedBackfillSource
from api.analytics.military_score_inference.models import (
    InferenceObservation,
    InferenceResult,
    InferenceSolution,
)
from api.analytics.military_score_inference.policy_ladder import finalize_policy_ladder_result
from api.analytics.military_score_inference.policy_ladder_state import PolicyLadderState
from api.analytics.military_score_inference.post_unsat_placeholders import (
    post_unsat_placeholders_from_turn,
)
from api.analytics.military_score_inference.solver import (
    STATUS_EXACT,
    STATUS_INVALID_PROBLEM,
    STATUS_MINE_SCORE_RESIDUAL,
    STATUS_MODERATE_RESIDUAL,
    STATUS_NO_EXACT_SOLUTION,
    STATUS_STOPPED,
    STATUS_TIME_LIMITED,
)
from api.analytics.military_score_inference.uncharacterized_roster import (
    STATUS_UNCHARACTERIZED_ROSTER,
    UNCHARACTERIZED_ROSTER_SUMMARY,
)
from api.analytics.scores.host_turn_export import (
    FunctionalHostTurnPayload,
    resolve_functional_host_turn_payload,
)
from api.analytics.scores.tier_row_run_registry import new_tier_row_run
from api.concepts.accelerated_scoreboard_split import AcceleratedInferenceSegment
from api.models.game import TurnInfo
from api.models.player import Score
from api.serialization.inference_row_persistence import (
    PersistedInferenceRow,
    persisted_inference_row_from_wire_complete,
)
from api.transport.inference_stream_wire import (
    inference_api_payload_to_wire_complete,
    row_complete_to_complete_wire_event,
)

from tests.accelerated_segment_helpers import (
    TWO_SEGMENTS,
    backfill_orchestration,
    split_orchestration,
)
from tests.fixtures.military_score_inference import (
    _observation,
    prior_fleet_without_max_tech,
    without_player_minefields,
)
from tests.fixtures.ship_transfer_families import _singleton_unknown_hull_warship
from tests.scores_exports_helpers import (
    ADMIT_EVERY_WRITE,
    FINISHED_SEARCH_EFFORT,
    GAME_ID,
    NO_FLEET_QUERY_CONTEXT,
)

_WINDOW, _REPORTED = TWO_SEGMENTS
_SOLVED_WINDOW = replace(_WINDOW, military_delta_2x=0, warship_delta=0, freighter_delta=0)
_REFUSED_WINDOW = replace(_WINDOW, military_delta_2x=-40, warship_delta=-1, freighter_delta=0)
_SOLVED_REPORTED = replace(_REPORTED, military_delta_2x=0, warship_delta=0)
_REFUSED_REPORTED = replace(_REPORTED, military_delta_2x=-60, warship_delta=-1)
_NO_ACTIONS = ActionCatalog((), (), {})
_SOLUTION = InferenceSolution(objective_value=1, actions=(), ship_builds=())
_PRIOR_FLEET = prior_fleet_without_max_tech(_singleton_unknown_hull_warship())

# The parts of a row that batch and stream must agree on.
_ROW_FIELDS = (
    "status",
    "summary",
    "solutionCount",
    "isComplete",
    "solutions",
    "placeholders",
    "unexplainedMilitaryDelta2x",
    "leftover",
    "latticeSignatures",
    "departurePins",
    "departureReceivers",
    "donorLedgers",
    "hostTurnTargets",
)


@pytest.fixture
def row(sample_turn) -> tuple[Score, TurnInfo]:
    """A scoreboard row whose one prior warship has no known hull, so a warship drop is refused."""
    player_id = _observation().player_id
    turn = without_player_minefields(sample_turn, player_id)
    return next(score for score in turn.scores if score.ownerid == player_id), turn


@pytest.fixture
def every_admitted_segment_solves_exact(monkeypatch) -> None:
    package = "api.analytics.military_score_inference.policy_ladder_tier_step"
    monkeypatch.setattr(
        f"{package}.solve_inference_problem",
        lambda *_args, **_kwargs: InferenceResult(
            status=STATUS_EXACT, solutions=(), diagnostics={}
        ),
    )
    monkeypatch.setattr(
        f"{package}.build_action_catalog_from_turn", lambda *_args, **_kwargs: _NO_ACTIONS
    )


def _orchestration(row, segments, *, backfill: bool) -> InferenceStreamOrchestration:
    score, turn = row
    if not backfill:
        return split_orchestration(turn, score, segments)
    source = AcceleratedBackfillSource(
        source_turn_number=3, source_turn=turn, source_score=score, segments=segments
    )
    return backfill_orchestration(turn, score, source, target_host_turn=_WINDOW.host_turn)


def _stream_row(row, orchestration, *, cancel_after_first_step: bool = False) -> RowComplete:
    """Run a row's tier jobs to its terminal."""
    score, turn = row
    session = InferenceRowStreamSession(
        player_id=score.ownerid,
        observation=orchestration.path.row_observation(score, turn),
        turn=turn,
        game_id=628580,
        perspective=1,
        turn_number=turn.settings.turn,
        prior_fleet=_PRIOR_FLEET,
    )
    run = new_tier_row_run(session)
    run.ladder = replace(
        run.ladder, orchestration=orchestration, ladder_state=new_ladder_state(session)
    )
    callbacks = InferenceTierJobCallbacks(
        emit_tier_started_progress=lambda: None,
        emit_progress=session.cancel_token.cancel if cancel_after_first_step else lambda: None,
        emit_held_solutions=lambda: None,
    )
    while not isinstance(outcome := run_inference_tier_job(run, callbacks), TierJobRowComplete):
        pass
    return outcome.row_complete


def _batch_payload(row, path: AcceleratedPath, monkeypatch) -> dict[str, object]:
    score, turn = row
    monkeypatch.setattr(analytic, "resolve_inference_path", lambda *_args, **_kwargs: path)
    return analytic.run_inference_with_artifacts(score, turn, prior_fleet=_PRIOR_FLEET).payload


def _row_fields(wire_event: dict[str, object]) -> dict[str, object]:
    return {name: wire_event.get(name) for name in _ROW_FIELDS}


def _batch_and_stream_rows(row, segments, monkeypatch, *, backfill: bool):
    """The complete event each path sends for the same row."""
    orchestration = _orchestration(row, segments, backfill=backfill)
    batch = inference_api_payload_to_wire_complete(
        _batch_payload(row, orchestration.path, monkeypatch)
    )
    stream = row_complete_to_complete_wire_event(_stream_row(row, orchestration))
    return batch, stream


def _segment_statuses(wire_event: dict[str, object]) -> list[tuple[int, str]]:
    return [
        (segment["hostTurn"], segment["status"])
        for segment in wire_event["diagnostics"]["accelerated_segments"]
    ]


@pytest.mark.usefixtures("every_admitted_segment_solves_exact")
@pytest.mark.parametrize("backfill", [False, True], ids=["row N", "backfill row"])
@pytest.mark.parametrize(
    "segments",
    [
        pytest.param((_REFUSED_WINDOW, _SOLVED_REPORTED), id="window refused"),
        pytest.param((_SOLVED_WINDOW, _REFUSED_REPORTED), id="reported refused"),
        pytest.param((_REFUSED_WINDOW, _REFUSED_REPORTED), id="both refused"),
    ],
)
def test_a_row_shows_only_its_own_segments_refusal(row, segments, backfill, monkeypatch):
    batch, stream = _batch_and_stream_rows(row, segments, monkeypatch, backfill=backfill)
    assert _row_fields(batch) == _row_fields(stream)

    window, reported = segments
    refused = {_REFUSED_WINDOW, _REFUSED_REPORTED}
    own_segment = window if backfill else reported
    if own_segment in refused:
        assert stream["status"] == STATUS_UNCHARACTERIZED_ROSTER
        assert stream["summary"] == UNCHARACTERIZED_ROSTER_SUMMARY
        assert stream["leftover"] == {
            "kind": "unknown_loss_bound",
            "lowerBound2x": -own_segment.military_delta_2x,
        }
        assert [entry["shipClass"] for entry in stream["placeholders"]] == ["warship"]
    else:
        assert stream["status"] == STATUS_EXACT
        assert stream.get("leftover") is None

    statuses = [
        (
            segment.host_turn,
            STATUS_UNCHARACTERIZED_ROSTER if segment in refused else STATUS_EXACT,
        )
        for segment in segments
    ]
    assert [
        (target["hostTurn"], target["status"]) for target in stream["hostTurnTargets"]
    ] == statuses
    assert _segment_statuses(batch) == _segment_statuses(stream) == statuses


def _finish_segments_as(
    monkeypatch, results: dict[AcceleratedInferenceSegment, InferenceResult]
) -> None:
    """Give each segment's finished ladder, batch or stream, its result in ``results``.

    A segment without one keeps the result its ladder reached.
    """
    result_by_military_delta = {
        segment.military_delta_2x: result for segment, result in results.items()
    }

    def finalize(state: PolicyLadderState, observation: InferenceObservation, *args, **kwargs):
        result = result_by_military_delta.get(observation.military_delta_2x)
        if result is None:
            return finalize_policy_ladder_result(state, observation, *args, **kwargs)
        return result, _NO_ACTIONS, build_inference_problem(observation, _NO_ACTIONS), [], []

    package = "api.analytics.military_score_inference"
    monkeypatch.setattr(f"{package}.policy_ladder.finalize_policy_ladder_result", finalize)
    monkeypatch.setattr(
        f"{package}.inference_stream_orchestration.finalize_policy_ladder_result", finalize
    )


def _segment_result(status: str, *solutions: InferenceSolution) -> InferenceResult:
    return InferenceResult(status=status, solutions=solutions, diagnostics={})


@pytest.mark.usefixtures("every_admitted_segment_solves_exact")
@pytest.mark.parametrize(
    ("window_result", "summary"),
    [
        (_segment_result(STATUS_MINE_SCORE_RESIDUAL), "Mine-score leftover (55)"),
        (_segment_result(STATUS_NO_EXACT_SOLUTION), "No feasible build explanation found"),
    ],
    ids=["mine score", "no exact"],
)
def test_an_unexplained_window_keeps_its_leftover_and_placeholders(
    row, window_result, summary, monkeypatch
):
    _finish_segments_as(monkeypatch, {_WINDOW: window_result})
    batch, stream = _batch_and_stream_rows(row, TWO_SEGMENTS, monkeypatch, backfill=True)
    assert _row_fields(batch) == _row_fields(stream)

    _score, turn = row
    placeholders = post_unsat_placeholders_from_turn(
        _observation(
            military_delta_2x=_WINDOW.military_delta_2x,
            warship_delta=_WINDOW.warship_delta,
            freighter_delta=_WINDOW.freighter_delta,
        ),
        turn,
    )
    assert placeholders
    for shown in (stream, stream["hostTurnTargets"][0]):
        assert shown["status"] == window_result.status
        assert shown["unexplainedMilitaryDelta2x"] == _WINDOW.military_delta_2x
        assert shown["placeholders"] == placeholders
    assert stream["summary"] == summary


@pytest.mark.usefixtures("every_admitted_segment_solves_exact")
def test_a_target_with_a_near_solution_keeps_what_that_solution_leaves(row, monkeypatch):
    _finish_segments_as(
        monkeypatch, {_WINDOW: _segment_result(STATUS_MINE_SCORE_RESIDUAL, _SOLUTION)}
    )
    batch, stream = _batch_and_stream_rows(row, TWO_SEGMENTS, monkeypatch, backfill=True)
    assert _row_fields(batch) == _row_fields(stream)
    target = stream["hostTurnTargets"][0]
    assert stream["unexplainedMilitaryDelta2x"] == -_WINDOW.military_delta_2x
    assert target["unexplainedMilitaryDelta2x"] == -_WINDOW.military_delta_2x
    assert target["placeholders"] == []
    assert target["solutions"] == stream["solutions"]


@pytest.mark.usefixtures("every_admitted_segment_solves_exact")
@pytest.mark.parametrize(
    ("window_result", "reported_result", "summary", "is_complete"),
    [
        pytest.param(
            _segment_result(STATUS_EXACT, _SOLUTION),
            _segment_result(STATUS_MINE_SCORE_RESIDUAL),
            "Mine-score leftover (10)",
            True,
            id="reported mine-score residual",
        ),
        pytest.param(
            _segment_result(STATUS_EXACT, _SOLUTION),
            _segment_result(STATUS_MODERATE_RESIDUAL),
            "Moderate military leftover (10)",
            True,
            id="reported moderate residual",
        ),
        pytest.param(
            _segment_result(STATUS_NO_EXACT_SOLUTION),
            _segment_result(STATUS_EXACT, _SOLUTION),
            "Feasible build explanation found",
            True,
            id="window unexplained",
        ),
        pytest.param(
            _segment_result(STATUS_INVALID_PROBLEM),
            _segment_result(STATUS_EXACT, _SOLUTION),
            "Feasible build explanation found",
            True,
            id="window invalid",
        ),
        pytest.param(
            _segment_result(STATUS_TIME_LIMITED, _SOLUTION),
            _segment_result(STATUS_EXACT, _SOLUTION),
            "Feasible build explanation found",
            True,
            id="window out of time",
        ),
        pytest.param(
            _segment_result(STATUS_NO_EXACT_SOLUTION),
            _segment_result(STATUS_TIME_LIMITED, _SOLUTION),
            "Feasible build explanation found",
            False,
            id="window unexplained, reported out of time",
        ),
    ],
)
def test_row_n_shows_its_reported_segments_own_status(
    row, window_result, reported_result, summary, is_complete, monkeypatch
):
    _finish_segments_as(monkeypatch, {_WINDOW: window_result, _REPORTED: reported_result})
    batch, stream = _batch_and_stream_rows(row, TWO_SEGMENTS, monkeypatch, backfill=False)
    assert _row_fields(batch) == _row_fields(stream)
    assert stream["status"] == reported_result.status
    assert stream["summary"] == summary
    assert stream["isComplete"] is is_complete
    assert [target["status"] for target in stream["hostTurnTargets"]] == [
        window_result.status,
        reported_result.status,
    ]


@pytest.mark.usefixtures("every_admitted_segment_solves_exact")
def test_a_backfill_row_stopped_after_its_refusal_keeps_the_refused_product(row):
    orchestration = _orchestration(row, (_REFUSED_WINDOW, _SOLVED_REPORTED), backfill=True)
    stopped = _stream_row(row, orchestration, cancel_after_first_step=True)
    assert stopped.result.status == STATUS_STOPPED
    assert stopped.wire_payload.leftover == {"kind": "unknown_loss_bound", "lowerBound2x": 40}
    assert stopped.result.leftover is not None
    assert stopped.result.placeholder_departures


@pytest.mark.usefixtures("every_admitted_segment_solves_exact")
def test_row_n_stopped_after_a_refused_window_shows_none_of_the_windows_product(row):
    orchestration = _orchestration(row, (_REFUSED_WINDOW, _SOLVED_REPORTED), backfill=False)
    stopped = _stream_row(row, orchestration, cancel_after_first_step=True)
    assert stopped.result.status == STATUS_STOPPED
    assert stopped.wire_payload.leftover is None
    assert stopped.wire_payload.departure_receivers is None


@pytest.fixture(params=["batch", "stream"])
def row_n_with_a_refused_reported_turn(
    request, row, every_admitted_segment_solves_exact, monkeypatch
) -> dict[str, object]:
    batch, stream = _batch_and_stream_rows(
        row, (_SOLVED_WINDOW, _REFUSED_REPORTED), monkeypatch, backfill=False
    )
    return batch if request.param == "batch" else stream


def _exported_from_row_n(
    row, stored_row_n: PersistedInferenceRow, scoreboard_turn: int
) -> FunctionalHostTurnPayload:
    """What ``scoreboard_turn`` exports when only row N, on turn 3, is stored."""
    score, turn = row
    turn = replace(turn, settings=replace(turn.settings, turn=scoreboard_turn, acceleratedturns=3))
    exported = resolve_functional_host_turn_payload(
        scoreboard_turn=scoreboard_turn,
        turn=turn,
        score=score,
        persisted_row=stored_row_n if scoreboard_turn == 3 else None,
        load_scoreboard_turn=lambda _turn_number: None,
        get_persisted_row=lambda turn_number, _player_id: (
            stored_row_n if turn_number == 3 else None
        ),
    )
    assert exported is not None
    return exported


@pytest.mark.parametrize(
    ("scoreboard_turn", "status"), [(2, STATUS_EXACT), (3, STATUS_UNCHARACTERIZED_ROSTER)]
)
def test_exports_resolve_every_host_turn_when_the_reported_one_is_refused(
    row, row_n_with_a_refused_reported_turn, scoreboard_turn, status
):
    stored_row = persisted_inference_row_from_wire_complete(row_n_with_a_refused_reported_turn)
    exported = _exported_from_row_n(row, stored_row, scoreboard_turn)
    assert exported.search_status == "complete"
    assert exported.product.status == status


@pytest.mark.usefixtures("every_admitted_segment_solves_exact")
@pytest.mark.parametrize(
    ("reported", "status"),
    [
        pytest.param(_SOLVED_REPORTED, STATUS_EXACT, id="reported exact"),
        pytest.param(_REFUSED_REPORTED, STATUS_UNCHARACTERIZED_ROSTER, id="reported refused"),
    ],
)
def test_row_n_is_stored_with_its_own_status_when_the_window_ran_out_of_time(
    row, persistence, reported, status, monkeypatch
):
    _finish_segments_as(monkeypatch, {_WINDOW: _segment_result(STATUS_TIME_LIMITED, _SOLUTION)})
    segments = (_WINDOW, reported)
    batch, stream = _batch_and_stream_rows(row, segments, monkeypatch, backfill=False)
    assert _row_fields(batch) == _row_fields(stream)

    score, turn = row
    persistence.persist_row_complete_guarded(
        _stream_row(row, _orchestration(row, segments, backfill=False)),
        guard=ADMIT_EVERY_WRITE,
        game_id=GAME_ID,
        perspective=turn.player.id,
        host_turn=3,
        player_id=score.ownerid,
        query_context=NO_FLEET_QUERY_CONTEXT,
        on_walk=False,
        search_effort=FINISHED_SEARCH_EFFORT,
    )
    stored = persistence.get_row(GAME_ID, turn.player.id, 3, score.ownerid)
    assert stored is not None
    assert stored.status == status
    assert stored.is_complete

    window_export = _exported_from_row_n(row, stored, 2)
    assert window_export.search_status == "stopped"
    assert window_export.solutions_held == 1
    reported_export = _exported_from_row_n(row, stored, 3)
    assert reported_export.search_status == "complete"
    assert reported_export.product.status == status
