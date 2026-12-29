"""Each stored scores row mutator reports the rows it removed or overwrote, and records a loss."""

from __future__ import annotations

from contextlib import nullcontext

import pytest
from api.errors import CoreAPIError
from api.exceptions import DiscardedWorkRefused
from api.services.inference_row_persistence_service import InferenceRowPersistenceService
from api.services.player_scores_row_sweep import (
    RowsSuperseded,
    RowsSupersededPartially,
    RowsSupersededTally,
    ScoresRowLocation,
)

from tests.scores_exports_helpers import (
    FINISHED_SEARCH_EFFORT,
    NO_FLEET_QUERY_CONTEXT,
    cached_inference_row,
)
from tests.scores_ladder_helpers import durable_row_complete
from tests.storage_failure_helpers import FailingDeleteBackend

GAME_ID = 628580


class _AdmittingGuard:
    def admitted(self):
        return nullcontext()


class _RefusingGuard:
    def admitted(self):
        raise DiscardedWorkRefused("stale claim epoch")


@pytest.fixture
def backend() -> FailingDeleteBackend:
    return FailingDeleteBackend()


@pytest.fixture
def persistence(backend) -> InferenceRowPersistenceService:
    return InferenceRowPersistenceService(backend)


def _put_rows(
    persistence: InferenceRowPersistenceService, rows: tuple[tuple[int, int, int], ...]
) -> None:
    for perspective, host_turn, player_id in rows:
        persistence.put_row_without_notify(
            GAME_ID, perspective, host_turn, player_id, cached_inference_row()
        )


def _report(*rows: tuple[int, int, int]) -> RowsSuperseded:
    """The report naming each (perspective, host turn, player) row."""
    return RowsSuperseded.from_listing(GAME_ID, (ScoresRowLocation(*row) for row in rows))


def _losses(persistence: InferenceRowPersistenceService, *row: int) -> int:
    """The evidence losses recorded for one (perspective, host turn, player) row."""
    return persistence.evidence_losses.counts(((GAME_ID, *row),))[0]


def test_from_listing_groups_rows_by_perspective_then_player():
    assert _report((1, 4, 8), (1, 5, 8), (1, 4, 9), (2, 4, 8)) == RowsSuperseded(
        game_id=GAME_ID,
        rows={1: {8: frozenset({4, 5}), 9: frozenset({4})}, 2: {8: frozenset({4})}},
    )
    assert _report() == RowsSuperseded.empty(GAME_ID)


def test_union_names_the_rows_of_both_reports():
    assert _report((1, 4, 8), (2, 4, 8)).union(_report((1, 5, 8), (1, 4, 9))) == _report(
        (1, 4, 8), (1, 5, 8), (1, 4, 9), (2, 4, 8)
    )
    assert RowsSuperseded.empty(GAME_ID).union(_report((1, 4, 8))) == _report((1, 4, 8))


def test_a_tally_adds_and_returns_what_each_recorded_mutation_superseded():
    tally = RowsSupersededTally(_report((1, 4, 8)))

    superseded = tally.record(lambda: _report((1, 5, 8)))

    assert superseded == _report((1, 5, 8))
    assert tally.report == _report((1, 4, 8), (1, 5, 8))


def test_a_tally_keeps_a_partial_report_and_re_raises():
    tally = RowsSupersededTally(_report((1, 4, 8)))
    partial_failure = RowsSupersededPartially(_report((1, 5, 8)), OSError("disk failure"))

    def fail_partway() -> RowsSuperseded:
        raise partial_failure

    with pytest.raises(RowsSupersededPartially) as raised:
        tally.record(fail_partway)

    assert raised.value is partial_failure
    assert tally.report == _report((1, 4, 8), (1, 5, 8))


def test_a_tally_adds_nothing_for_a_mutation_failing_before_any_supersede():
    tally = RowsSupersededTally(_report((1, 4, 8)))

    def fail() -> RowsSuperseded:
        raise OSError("disk failure")

    with pytest.raises(OSError):
        tally.record(fail)

    assert tally.report == _report((1, 4, 8))


def test_union_of_two_games_raises():
    with pytest.raises(CoreAPIError, match="game"):
        RowsSuperseded.empty(GAME_ID).union(RowsSuperseded.empty(GAME_ID + 1))


def test_delete_row_reports_the_row_only_when_it_was_stored(persistence):
    _put_rows(persistence, ((1, 4, 8),))

    assert persistence.delete_row(GAME_ID, 1, 4, 8) == _report((1, 4, 8))
    assert persistence.delete_row(GAME_ID, 1, 4, 8) == RowsSuperseded.empty(GAME_ID)
    assert _losses(persistence, 1, 4, 8) == 1


def test_delete_host_turn_document_reports_every_row_of_the_turn(persistence):
    _put_rows(persistence, ((1, 4, 8), (1, 4, 9), (1, 3, 8), (2, 4, 8)))

    assert persistence.delete_host_turn_document(GAME_ID, 1, 4) == _report((1, 4, 8), (1, 4, 9))
    assert persistence.delete_host_turn_document(GAME_ID, 1, 4) == RowsSuperseded.empty(GAME_ID)


def test_delete_host_turn_documents_reports_the_rows_of_every_host_turn(persistence):
    _put_rows(persistence, ((1, 5, 8), (1, 4, 9), (1, 3, 8)))

    assert persistence.delete_host_turn_documents(GAME_ID, 1, (5, 4)) == _report(
        (1, 5, 8), (1, 4, 9)
    )


def test_player_row_keys_lists_one_perspectives_stored_rows_of_the_player_by_turn(persistence):
    _put_rows(persistence, ((1, 111, 8), (1, 109, 8), (1, 110, 9), (2, 111, 8)))

    assert persistence.player_row_keys(GAME_ID, 1, 8) == {
        109: persistence.row_store_key(GAME_ID, 1, 109, 8),
        111: persistence.row_store_key(GAME_ID, 1, 111, 8),
    }
    assert persistence.player_row_keys(GAME_ID, 3, 8) == {}


def test_delete_player_rows_deletes_and_reports_only_that_players_rows(backend, persistence):
    backend.put(f"games/{GAME_ID}/1/turns/4", {"turn": 4})
    _put_rows(persistence, ((1, 4, 8), (1, 6, 8), (2, 3, 8), (1, 4, 9), (2, 3, 9)))

    assert persistence.delete_player_rows(GAME_ID, 8) == _report((1, 4, 8), (1, 6, 8), (2, 3, 8))
    for row in ((1, 4, 8), (1, 6, 8), (2, 3, 8)):
        assert _losses(persistence, *row) == 1
    for row in ((1, 4, 9), (2, 3, 9)):
        assert _losses(persistence, *row) == 0
    for perspective, host_turn in ((1, 4), (1, 6), (2, 3)):
        assert persistence.get_row(GAME_ID, perspective, host_turn, 8) is None
    assert persistence.get_row(GAME_ID, 1, 4, 9) is not None
    assert persistence.get_row(GAME_ID, 2, 3, 9) is not None
    assert backend.get(f"games/{GAME_ID}/1/turns/4")
    assert persistence.delete_player_rows(GAME_ID, 8) == RowsSuperseded.empty(GAME_ID)


def _persist_guarded(persistence: InferenceRowPersistenceService, guard) -> None:
    persistence.persist_row_complete_guarded(
        durable_row_complete("guarded").row_complete,
        guard=guard,
        game_id=GAME_ID,
        perspective=1,
        host_turn=4,
        player_id=8,
        query_context=NO_FLEET_QUERY_CONTEXT,
        on_walk=False,
        search_effort=FINISHED_SEARCH_EFFORT,
    )


def _record_persists(persistence: InferenceRowPersistenceService) -> list[RowsSuperseded]:
    reports: list[RowsSuperseded] = []

    def on_row_persisted(game_id, perspective, host_turn, player_id, *, on_walk, superseded, rerun):
        reports.append(superseded)

    persistence.on_row_persisted = on_row_persisted
    return reports


def test_a_guarded_first_write_supersedes_nothing(persistence):
    _put_rows(persistence, ((1, 4, 9), (1, 3, 8)))
    reports = _record_persists(persistence)

    _persist_guarded(persistence, _AdmittingGuard())

    assert reports == [RowsSuperseded.empty(GAME_ID)]
    assert _losses(persistence, 1, 4, 8) == 0


def test_a_guarded_overwrite_reports_the_overwritten_row(persistence):
    _put_rows(persistence, ((1, 4, 8), (1, 4, 9)))
    reports = _record_persists(persistence)

    _persist_guarded(persistence, _AdmittingGuard())

    assert reports == [_report((1, 4, 8))]
    assert _losses(persistence, 1, 4, 8) == 1
    assert _losses(persistence, 1, 4, 9) == 0


def test_a_refused_guarded_write_reports_nothing(persistence):
    _put_rows(persistence, ((1, 4, 8),))
    reports = _record_persists(persistence)

    with pytest.raises(DiscardedWorkRefused):
        _persist_guarded(persistence, _RefusingGuard())

    assert reports == []
    assert _losses(persistence, 1, 4, 8) == 0


def test_a_row_delete_failing_partway_carries_the_rows_already_deleted(backend, persistence):
    _put_rows(persistence, ((1, 4, 7), (1, 4, 8), (1, 4, 9)))
    backend.failing_key = persistence.row_store_key(GAME_ID, 1, 4, 8)

    with pytest.raises(RowsSupersededPartially) as raised:
        persistence.delete_host_turn_document(GAME_ID, 1, 4)

    assert raised.value.report == _report((1, 4, 7))
    assert isinstance(raised.value.cause, OSError)
    assert raised.value.__cause__ is raised.value.cause
    assert _losses(persistence, 1, 4, 7) == 1
    assert _losses(persistence, 1, 4, 8) == 0
    assert persistence.get_row(GAME_ID, 1, 4, 9) is not None


def test_a_failing_shared_document_delete_carries_every_deleted_row(backend, persistence):
    _put_rows(persistence, ((1, 4, 7), (1, 4, 8)))
    backend.failing_key = persistence.host_turn_document_key(GAME_ID, 1, 4)

    with pytest.raises(RowsSupersededPartially) as raised:
        persistence.delete_host_turn_document(GAME_ID, 1, 4)

    assert raised.value.report == _report((1, 4, 7), (1, 4, 8))


def test_host_turn_deletes_failing_at_the_second_turn_carry_the_first_turns_rows(
    backend, persistence
):
    _put_rows(persistence, ((1, 5, 8), (1, 4, 7), (1, 4, 8)))
    backend.failing_key = persistence.row_store_key(GAME_ID, 1, 4, 8)

    with pytest.raises(RowsSupersededPartially) as raised:
        persistence.delete_host_turn_documents(GAME_ID, 1, (5, 4))

    assert raised.value.report == _report((1, 5, 8), (1, 4, 7))


def test_a_player_sweep_failing_partway_carries_the_rows_already_deleted(backend, persistence):
    _put_rows(persistence, ((1, 4, 8), (2, 3, 8)))
    backend.failing_key = persistence.row_store_key(GAME_ID, 2, 3, 8)

    with pytest.raises(RowsSupersededPartially) as raised:
        persistence.delete_player_rows(GAME_ID, 8)

    assert raised.value.report == _report((1, 4, 8))
