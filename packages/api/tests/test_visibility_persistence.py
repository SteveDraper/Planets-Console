"""The saved visibility coverage document, and which turn writes discard it."""

from __future__ import annotations

import copy
import threading

import pytest
from api.analytics.visibility.constants import COVERAGE_ALGORITHM_VERSION
from api.analytics.visibility.persistence import (
    VisibilityCoverageMissingError,
    VisibilityPersistenceService,
)
from api.analytics.visibility.serialization import (
    turn_coverage_from_json,
    turn_coverage_to_json,
)
from api.analytics.visibility.types import TurnCoverage
from api.concepts.map_region_coverage import (
    CoverageRleRun,
    HybridCoverage,
    MapRegionOverlayDisk,
    MapRegionOverlayPatch,
)
from api.concepts.visibility_coverage import VisibilityRegionKind
from api.exceptions import DiscardedWorkRefused, ValidationError
from api.models.turn_write import TurnWrite

from tests.storage_failure_helpers import FailingDeleteBackend

GAME_ID = 628580
PERSPECTIVE = 1
OTHER_PERSPECTIVE = 2
TURN = 5

# How long a paused delete waits for a save that a shared lock keeps out.
BLOCKED_WRITE_WAIT_SECONDS = 0.3


def _patch(*, is_first_run_covered: bool) -> MapRegionOverlayPatch:
    return MapRegionOverlayPatch(
        origin_x=-3,
        origin_y=20,
        width=4,
        height=3,
        coverage_rle=(
            CoverageRleRun(length=5, covered=is_first_run_covered),
            CoverageRleRun(length=1, covered=not is_first_run_covered),
            CoverageRleRun(length=6, covered=is_first_run_covered),
        ),
    )


def _coverage(turn: int = TURN) -> TurnCoverage:
    coverages = {kind: HybridCoverage(disks=(), patches=()) for kind in VisibilityRegionKind}
    coverages[VisibilityRegionKind.SHIP_SCAN] = HybridCoverage(
        disks=(MapRegionOverlayDisk(x=100, y=200, radius=62.5),),
        patches=(_patch(is_first_run_covered=True), _patch(is_first_run_covered=False)),
    )
    return TurnCoverage(turn=turn, coverages=coverages)


@pytest.fixture
def backend() -> FailingDeleteBackend:
    return FailingDeleteBackend()


@pytest.fixture
def visibility(backend) -> VisibilityPersistenceService:
    return VisibilityPersistenceService(backend)


def _put(
    visibility: VisibilityPersistenceService, turn: int, *, perspective: int = PERSPECTIVE
) -> None:
    visibility.put_coverage(
        GAME_ID,
        perspective,
        _coverage(turn),
        expected_generation=visibility.invalidation_generation(GAME_ID, perspective),
    )


def _turn_write(turn: int) -> TurnWrite:
    return TurnWrite(game_id=GAME_ID, perspective=PERSPECTIVE, turn_number=turn)


def _losses(visibility: VisibilityPersistenceService) -> int:
    return visibility.evidence_losses.counts(((GAME_ID, PERSPECTIVE),))[0]


def test_coverage_survives_a_save_and_a_read(visibility):
    _put(visibility, TURN)

    assert visibility.has_current_coverage(GAME_ID, PERSPECTIVE, TURN)
    assert visibility.get_coverage(GAME_ID, PERSPECTIVE, TURN) == _coverage()


def test_the_document_holds_every_kind_and_no_style():
    document = turn_coverage_to_json(_coverage())

    assert document["algorithmVersion"] == COVERAGE_ALGORITHM_VERSION
    assert set(document["coverages"]) == {kind.value for kind in VisibilityRegionKind}
    assert "olor" not in str(document)
    assert "pacity" not in str(document)
    assert document["coverages"]["ship-scan"]["patches"][1] == {
        "originX": -3,
        "originY": 20,
        "width": 4,
        "height": 3,
        "isFirstRunCovered": False,
        "runLengths": [5, 1, 6],
    }


def _without_a_kind(document: dict) -> None:
    del document["coverages"]["ship-scan"]


def _with_an_unknown_kind(document: dict) -> None:
    document["coverages"]["unknown"] = {"disks": [], "patches": []}


def _with_another_version(document: dict) -> None:
    document["algorithmVersion"] = COVERAGE_ALGORITHM_VERSION + 1


def _without_a_turn(document: dict) -> None:
    del document["turn"]


def _with_a_text_radius(document: dict) -> None:
    document["coverages"]["ship-scan"]["disks"][0]["radius"] = "62"


def _with_too_few_cells(document: dict) -> None:
    document["coverages"]["ship-scan"]["patches"][0]["runLengths"] = [5, 1]


def _with_an_empty_run(document: dict) -> None:
    document["coverages"]["ship-scan"]["patches"][0]["runLengths"] = [5, 0, 7]


def _without_patches(document: dict) -> None:
    del document["coverages"]["ship-scan"]["patches"]


@pytest.mark.parametrize(
    "damage",
    [
        _without_a_kind,
        _with_an_unknown_kind,
        _with_another_version,
        _without_a_turn,
        _with_a_text_radius,
        _with_too_few_cells,
        _with_an_empty_run,
        _without_patches,
    ],
)
def test_a_malformed_document_is_rejected(damage):
    document = copy.deepcopy(turn_coverage_to_json(_coverage()))
    damage(document)

    with pytest.raises(ValidationError, match="Saved visibility coverage is not valid"):
        turn_coverage_from_json(document)


def test_a_malformed_document_of_the_current_version_fails_on_read(visibility, backend):
    backend.put(
        visibility.coverage_key(GAME_ID, PERSPECTIVE, TURN),
        {"algorithmVersion": COVERAGE_ALGORITHM_VERSION},
    )

    with pytest.raises(ValidationError):
        visibility.get_coverage(GAME_ID, PERSPECTIVE, TURN)


def test_missing_coverage_and_coverage_of_another_version_are_not_current(visibility, backend):
    with pytest.raises(VisibilityCoverageMissingError):
        visibility.get_coverage(GAME_ID, PERSPECTIVE, TURN)

    document = turn_coverage_to_json(_coverage())
    _with_another_version(document)
    backend.put(visibility.coverage_key(GAME_ID, PERSPECTIVE, TURN), document)

    assert not visibility.has_current_coverage(GAME_ID, PERSPECTIVE, TURN)
    with pytest.raises(VisibilityCoverageMissingError):
        visibility.get_coverage(GAME_ID, PERSPECTIVE, TURN)


def test_the_version_check_reads_only_the_version_field(visibility, backend, monkeypatch):
    _put(visibility, TURN)
    read_keys: list[str] = []
    real_get = backend.get

    def recorded_get(key):
        read_keys.append(key)
        return real_get(key)

    monkeypatch.setattr(backend, "get", recorded_get)

    assert visibility.has_current_coverage(GAME_ID, PERSPECTIVE, TURN)
    assert read_keys == [f"{visibility.coverage_key(GAME_ID, PERSPECTIVE, TURN)}/algorithmVersion"]


def test_storing_a_turn_removes_only_that_turns_coverage(visibility):
    for turn in (TURN - 1, TURN, TURN + 1):
        _put(visibility, turn)
    _put(visibility, TURN, perspective=OTHER_PERSPECTIVE)

    visibility.invalidate_from_turn_write(_turn_write(TURN))

    assert not visibility.has_current_coverage(GAME_ID, PERSPECTIVE, TURN)
    assert visibility.has_current_coverage(GAME_ID, PERSPECTIVE, TURN - 1)
    assert visibility.has_current_coverage(GAME_ID, PERSPECTIVE, TURN + 1)
    assert visibility.has_current_coverage(GAME_ID, OTHER_PERSPECTIVE, TURN)


def test_only_a_deleted_document_is_an_evidence_loss(visibility):
    visibility.invalidate_from_turn_write(_turn_write(TURN))
    assert _losses(visibility) == 0

    _put(visibility, TURN)
    visibility.invalidate_from_turn_write(_turn_write(TURN))
    assert _losses(visibility) == 1


@pytest.mark.parametrize("has_saved_document", [True, False])
def test_a_save_from_before_a_turn_write_is_refused(visibility, has_saved_document):
    if has_saved_document:
        _put(visibility, TURN)
    generation = visibility.invalidation_generation(GAME_ID, PERSPECTIVE)
    visibility.invalidate_from_turn_write(_turn_write(TURN))

    with pytest.raises(DiscardedWorkRefused):
        visibility.put_coverage(GAME_ID, PERSPECTIVE, _coverage(), expected_generation=generation)

    assert not visibility.has_current_coverage(GAME_ID, PERSPECTIVE, TURN)


def test_a_failed_delete_still_refuses_work_in_flight(visibility, backend):
    _put(visibility, TURN)
    generation = visibility.invalidation_generation(GAME_ID, PERSPECTIVE)
    backend.failing_key = visibility.coverage_key(GAME_ID, PERSPECTIVE, TURN)

    with pytest.raises(OSError):
        visibility.invalidate_from_turn_write(_turn_write(TURN))

    with pytest.raises(DiscardedWorkRefused):
        visibility.put_coverage(GAME_ID, PERSPECTIVE, _coverage(), expected_generation=generation)


def test_a_save_during_the_delete_does_not_survive_it(visibility, backend, monkeypatch):
    _put(visibility, TURN)
    generation = visibility.invalidation_generation(GAME_ID, PERSPECTIVE)
    deleted = threading.Event()
    save_attempted = threading.Event()
    real_delete = backend.delete

    def delete_then_pause(key):
        real_delete(key)
        deleted.set()
        save_attempted.wait(BLOCKED_WRITE_WAIT_SECONDS)

    monkeypatch.setattr(backend, "delete", delete_then_pause)
    invalidation = threading.Thread(
        target=visibility.invalidate_from_turn_write, args=(_turn_write(TURN),)
    )
    invalidation.start()
    try:
        assert deleted.wait(5)
        with pytest.raises(DiscardedWorkRefused):
            visibility.put_coverage(
                GAME_ID, PERSPECTIVE, _coverage(), expected_generation=generation
            )
    finally:
        save_attempted.set()
        invalidation.join(5)

    assert not visibility.has_current_coverage(GAME_ID, PERSPECTIVE, TURN)
