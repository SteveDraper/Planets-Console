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
from api.analytics.visibility.types import (
    CUMULATIVE_COVERAGE,
    SINGLE_TURN_COVERAGE,
    SavedCoverageType,
    TurnCoverage,
)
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

COVERAGE_TYPES = [
    pytest.param(SINGLE_TURN_COVERAGE, id="single-turn"),
    pytest.param(CUMULATIVE_COVERAGE, id="cumulative"),
]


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


def _coverage(
    turn: int = TURN, coverage_type: SavedCoverageType = SINGLE_TURN_COVERAGE
) -> TurnCoverage:
    """Empty coverage, except of ship scan where the type has it and wormhole scan otherwise."""
    coverages = {kind: HybridCoverage(disks=(), patches=()) for kind in coverage_type.region_kinds}
    covered_kind = (
        VisibilityRegionKind.SHIP_SCAN
        if VisibilityRegionKind.SHIP_SCAN in coverages
        else VisibilityRegionKind.WORMHOLE_SCAN
    )
    coverages[covered_kind] = HybridCoverage(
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
    visibility: VisibilityPersistenceService,
    turn: int,
    *,
    perspective: int = PERSPECTIVE,
    coverage_type: SavedCoverageType = SINGLE_TURN_COVERAGE,
) -> None:
    visibility.put_coverage(
        coverage_type,
        GAME_ID,
        perspective,
        _coverage(turn, coverage_type),
        expected_generation=visibility.invalidation_generation(GAME_ID, perspective),
    )


def _saved_turns(
    visibility: VisibilityPersistenceService,
    coverage_type: SavedCoverageType,
    *,
    perspective: int = PERSPECTIVE,
) -> list[int]:
    return [
        turn
        for turn in range(1, 2 * TURN)
        if visibility.has_current_coverage(coverage_type, GAME_ID, perspective, turn)
    ]


def _turn_write(turn: int) -> TurnWrite:
    return TurnWrite(game_id=GAME_ID, perspective=PERSPECTIVE, turn_number=turn)


def _losses(visibility: VisibilityPersistenceService) -> int:
    return visibility.evidence_losses.counts(((GAME_ID, PERSPECTIVE),))[0]


@pytest.mark.parametrize("coverage_type", COVERAGE_TYPES)
def test_coverage_survives_a_save_and_a_read(visibility, coverage_type):
    _put(visibility, TURN, coverage_type=coverage_type)

    assert _saved_turns(visibility, coverage_type) == [TURN]
    saved = visibility.get_coverage(coverage_type, GAME_ID, PERSPECTIVE, TURN)
    assert saved == _coverage(TURN, coverage_type)


def test_the_two_types_are_separate_documents_with_their_own_kinds(visibility):
    _put(visibility, TURN, coverage_type=CUMULATIVE_COVERAGE)

    assert _saved_turns(visibility, SINGLE_TURN_COVERAGE) == []
    assert set(CUMULATIVE_COVERAGE.region_kinds) == {"wormhole-scan", "planet-scan"}
    with pytest.raises(ValidationError, match="exactly the region kinds of visibility-history"):
        turn_coverage_from_json(CUMULATIVE_COVERAGE, turn_coverage_to_json(_coverage()))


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
        turn_coverage_from_json(SINGLE_TURN_COVERAGE, document)


def test_a_malformed_document_of_the_current_version_fails_on_read(visibility, backend):
    backend.put(
        visibility.coverage_key(SINGLE_TURN_COVERAGE, GAME_ID, PERSPECTIVE, TURN),
        {"algorithmVersion": COVERAGE_ALGORITHM_VERSION},
    )

    with pytest.raises(ValidationError):
        visibility.get_coverage(SINGLE_TURN_COVERAGE, GAME_ID, PERSPECTIVE, TURN)


def test_missing_coverage_and_coverage_of_another_version_are_not_current(visibility, backend):
    with pytest.raises(VisibilityCoverageMissingError):
        visibility.get_coverage(SINGLE_TURN_COVERAGE, GAME_ID, PERSPECTIVE, TURN)

    document = turn_coverage_to_json(_coverage())
    _with_another_version(document)
    backend.put(visibility.coverage_key(SINGLE_TURN_COVERAGE, GAME_ID, PERSPECTIVE, TURN), document)

    assert not visibility.has_current_coverage(SINGLE_TURN_COVERAGE, GAME_ID, PERSPECTIVE, TURN)
    with pytest.raises(VisibilityCoverageMissingError):
        visibility.get_coverage(SINGLE_TURN_COVERAGE, GAME_ID, PERSPECTIVE, TURN)


def test_the_version_check_reads_only_the_version_field(visibility, backend, monkeypatch):
    _put(visibility, TURN)
    read_keys: list[str] = []
    real_get = backend.get

    def recorded_get(key):
        read_keys.append(key)
        return real_get(key)

    monkeypatch.setattr(backend, "get", recorded_get)

    assert visibility.has_current_coverage(SINGLE_TURN_COVERAGE, GAME_ID, PERSPECTIVE, TURN)
    document_key = visibility.coverage_key(SINGLE_TURN_COVERAGE, GAME_ID, PERSPECTIVE, TURN)
    assert read_keys == [f"{document_key}/algorithmVersion"]


def test_storing_a_turn_removes_its_coverage_and_the_history_from_it_on(visibility):
    for coverage_type in (SINGLE_TURN_COVERAGE, CUMULATIVE_COVERAGE):
        for turn in range(TURN - 1, TURN + 3):
            _put(visibility, turn, coverage_type=coverage_type)
        _put(visibility, TURN, perspective=OTHER_PERSPECTIVE, coverage_type=coverage_type)

    visibility.invalidate_from_turn_write(_turn_write(TURN))

    assert _saved_turns(visibility, SINGLE_TURN_COVERAGE) == [TURN - 1, TURN + 1, TURN + 2]
    assert _saved_turns(visibility, CUMULATIVE_COVERAGE) == [TURN - 1]
    for coverage_type in (SINGLE_TURN_COVERAGE, CUMULATIVE_COVERAGE):
        assert _saved_turns(visibility, coverage_type, perspective=OTHER_PERSPECTIVE) == [TURN]


def test_each_deleted_document_is_an_evidence_loss(visibility):
    visibility.invalidate_from_turn_write(_turn_write(TURN))
    assert _losses(visibility) == 0

    _put(visibility, TURN)
    _put(visibility, TURN + 1, coverage_type=CUMULATIVE_COVERAGE)
    visibility.invalidate_from_turn_write(_turn_write(TURN))
    assert _losses(visibility) == 2


@pytest.mark.parametrize("coverage_type", COVERAGE_TYPES)
@pytest.mark.parametrize("has_saved_document", [True, False])
def test_a_save_from_before_a_turn_write_is_refused(visibility, has_saved_document, coverage_type):
    if has_saved_document:
        _put(visibility, TURN, coverage_type=coverage_type)
    generation = visibility.invalidation_generation(GAME_ID, PERSPECTIVE)
    visibility.invalidate_from_turn_write(_turn_write(TURN))

    with pytest.raises(DiscardedWorkRefused):
        visibility.put_coverage(
            coverage_type,
            GAME_ID,
            PERSPECTIVE,
            _coverage(TURN, coverage_type),
            expected_generation=generation,
        )

    assert _saved_turns(visibility, coverage_type) == []


@pytest.mark.parametrize("coverage_type", COVERAGE_TYPES)
def test_a_failed_delete_still_refuses_work_in_flight(visibility, backend, coverage_type):
    _put(visibility, TURN, coverage_type=coverage_type)
    generation = visibility.invalidation_generation(GAME_ID, PERSPECTIVE)
    backend.failing_key = visibility.coverage_key(coverage_type, GAME_ID, PERSPECTIVE, TURN)

    with pytest.raises(OSError):
        visibility.invalidate_from_turn_write(_turn_write(TURN))

    with pytest.raises(DiscardedWorkRefused):
        visibility.put_coverage(
            coverage_type,
            GAME_ID,
            PERSPECTIVE,
            _coverage(TURN, coverage_type),
            expected_generation=generation,
        )


@pytest.mark.parametrize("coverage_type", COVERAGE_TYPES)
def test_a_save_during_the_delete_does_not_survive_it(
    visibility, backend, monkeypatch, coverage_type
):
    _put(visibility, TURN, coverage_type=coverage_type)
    generation = visibility.invalidation_generation(GAME_ID, PERSPECTIVE)
    document_key = visibility.coverage_key(coverage_type, GAME_ID, PERSPECTIVE, TURN)
    deleted = threading.Event()
    save_attempted = threading.Event()
    real_delete = backend.delete

    def delete_then_pause(key):
        real_delete(key)
        if key == document_key:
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
                coverage_type,
                GAME_ID,
                PERSPECTIVE,
                _coverage(TURN, coverage_type),
                expected_generation=generation,
            )
    finally:
        save_attempted.set()
        invalidation.join(5)

    assert _saved_turns(visibility, coverage_type) == []


@pytest.mark.parametrize("coverage_type", COVERAGE_TYPES)
def test_a_turn_write_during_a_save_deletes_what_the_save_wrote(
    visibility, backend, monkeypatch, coverage_type
):
    save_started = threading.Event()
    turn_written = threading.Event()
    real_put = backend.put

    def pause_then_put(key, value):
        save_started.set()
        turn_written.wait(BLOCKED_WRITE_WAIT_SECONDS)
        real_put(key, value)

    monkeypatch.setattr(backend, "put", pause_then_put)
    save = threading.Thread(
        target=_put, args=(visibility, TURN), kwargs={"coverage_type": coverage_type}
    )
    save.start()
    try:
        assert save_started.wait(5)
        visibility.invalidate_from_turn_write(_turn_write(TURN))
    finally:
        turn_written.set()
        save.join(5)

    assert _saved_turns(visibility, coverage_type) == []


def test_no_reader_gets_the_new_generation_before_the_stale_documents_are_gone(
    visibility, backend, monkeypatch
):
    """Otherwise a history built on a stale document would pass the save's check."""
    _put(visibility, TURN, coverage_type=CUMULATIVE_COVERAGE)
    delete_started = threading.Event()
    generation_read = threading.Event()
    real_delete = backend.delete

    def pause_then_delete(key):
        delete_started.set()
        generation_read.wait(BLOCKED_WRITE_WAIT_SECONDS)
        real_delete(key)

    monkeypatch.setattr(backend, "delete", pause_then_delete)
    invalidation = threading.Thread(
        target=visibility.invalidate_from_turn_write, args=(_turn_write(TURN),)
    )
    invalidation.start()
    try:
        assert delete_started.wait(5)
        visibility.invalidation_generation(GAME_ID, PERSPECTIVE)
        saved_turns = _saved_turns(visibility, CUMULATIVE_COVERAGE)
    finally:
        generation_read.set()
        invalidation.join(5)

    assert saved_turns == []
