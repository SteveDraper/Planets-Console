"""How a guarded scores persist tells ``on_row_persisted`` that its run was a re-run."""

from __future__ import annotations

from dataclasses import replace

import pytest
from api.analytics.military_score_inference.solver import STATUS_NO_EXACT_SOLUTION
from api.errors import ValidationError
from api.services.inference_row_persistence_service import (
    InferenceRowPersistenceService,
    RerunPersist,
)
from api.storage.memory_asset import MemoryAssetBackend

from tests.off_mode_catch_up_helpers import context_at_turn
from tests.scores_exports_helpers import (
    ADMIT_EVERY_WRITE,
    FINISHED_SEARCH_EFFORT,
    GAME_ID,
    first_player_id,
)
from tests.scores_ladder_helpers import durable_row_complete
from tests.scores_rerun_helpers import CUT_OFF

HOST_TURN = 13
RUN_ID = "re-run"


class _RowPersists:
    """Guarded persists of one row, and the ``rerun`` each one reported."""

    def __init__(self, sample_turn) -> None:
        host, self.ctx = context_at_turn(sample_turn, HOST_TURN)
        self.player_id = first_player_id(host)
        self.backend = MemoryAssetBackend(initial={})
        self.rows = InferenceRowPersistenceService(self.backend)
        self.reruns: list[RerunPersist | None] = []
        self.rows.on_row_persisted = lambda *_args, rerun, **_kwargs: self.reruns.append(rerun)

    @property
    def place(self) -> tuple[int, int, int, int]:
        return GAME_ID, self.ctx.perspective, HOST_TURN, self.player_id

    def persist(self, *, improves_stored_row: bool, query_context: object) -> None:
        self.rows.persist_row_complete_guarded(
            durable_row_complete("solved").row_complete,
            guard=ADMIT_EVERY_WRITE,
            game_id=GAME_ID,
            perspective=self.ctx.perspective,
            host_turn=HOST_TURN,
            player_id=self.player_id,
            query_context=query_context,
            on_walk=False,
            search_effort=FINISHED_SEARCH_EFFORT,
            run_id=RUN_ID,
            improves_stored_row=improves_stored_row,
        )

    def persist_rerun(self) -> RerunPersist | None:
        self.persist(improves_stored_row=True, query_context=self.ctx)
        return self.reruns[-1]

    def store_changed(self, **changes: object) -> None:
        row = self.rows.get_row(*self.place)
        assert row is not None
        self.rows.put_row_without_notify(*self.place, replace(row, **changes))


@pytest.fixture
def persists(sample_turn) -> _RowPersists:
    """The row stored once by an ordinary persist, which reported no re-run."""
    persists = _RowPersists(sample_turn)
    persists.persist(improves_stored_row=False, query_context=persists.ctx)
    assert persists.reruns == [None]
    return persists


def test_an_ordinary_overwrite_reports_no_rerun_and_reads_no_row(persists, monkeypatch) -> None:
    def refuse_read(*_args) -> None:
        raise AssertionError("an ordinary persist read a stored row")

    monkeypatch.setattr(persists.rows, "get_row", refuse_read)

    persists.persist(improves_stored_row=False, query_context=persists.ctx)

    assert persists.reruns == [None, None]


@pytest.mark.parametrize(
    ("stored", "is_new_evidence"),
    [
        pytest.param({"search_effort": CUT_OFF, "summary": "cut off"}, False, id="same-answer"),
        pytest.param({"status": STATUS_NO_EXACT_SOLUTION}, True, id="other-answer"),
    ],
)
def test_a_rerun_reports_whether_its_answer_differs(persists, stored, is_new_evidence) -> None:
    persists.store_changed(**stored)

    assert persists.persist_rerun() == RerunPersist(
        is_new_evidence=is_new_evidence, run_id=RUN_ID, query_context=persists.ctx
    )


def test_a_rerun_whose_stored_row_is_gone_reports_new_evidence(persists) -> None:
    persists.rows.delete_row(*persists.place)

    rerun = persists.persist_rerun()

    assert rerun is not None and rerun.is_new_evidence


@pytest.mark.parametrize("unreadable", ["not a row", {"status": 7}])
def test_a_rerun_whose_stored_row_cannot_be_decoded_reports_new_evidence(
    persists, unreadable
) -> None:
    persists.backend.put(persists.rows.row_store_key(*persists.place), unreadable)

    rerun = persists.persist_rerun()

    assert rerun is not None and rerun.is_new_evidence
    assert persists.rows.get_row(*persists.place).summary == "solved"


def test_a_rerun_without_its_query_context_writes_nothing(persists) -> None:
    persists.store_changed(summary="stored")

    with pytest.raises(ValidationError, match="query context"):
        persists.persist(improves_stored_row=True, query_context=None)

    assert persists.rows.get_row(*persists.place).summary == "stored"
