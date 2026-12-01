"""Console-package occupancy probe: frozen vs ``uv`` GIL overlap and file I/O."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from concurrent.futures import InterpreterPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from api.analytics.fleet.observation_persist_jobs import time_observation_persist_jobs
from api.analytics.scores.tier_solve_jobs import time_scores_tier_solve_jobs
from api.compute.backend_runtime import process_is_frozen
from api.compute.runtime import peek_compute_orchestrator
from api.compute.sat_gil_overlap import SatGilOverlap, measure_sat_gil_overlap
from api.config import get_config
from api.services.in_flight_orchestrator import ResolvingScopeNodeViews
from api.storage.document_lru import DocumentCacheCaps
from api.storage.file_json_jobs import (
    LargeDocumentJobTiming,
    open_probe_file_backend,
    time_file_json_jobs,
    time_large_document_jobs,
)
from api.storage_factory import document_cache_caps_from_config, open_file_storage

PROBE_FLAG = "--console-package-probe"
OUTPUT_FLAG = "--output"
SCORES_SOLVE_TREE_FLAG = "--scores-solve-tree"


def run_packaged_runtime_probe(
    *,
    storage_root: Path,
    scores_solve_tree: Path | None = None,
    checkpoint: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Run Solve GIL overlap, tmp-tree file+JSON jobs, large-document jobs, import try.

    ``storage_root`` must be a temporary directory, not the console data directory.
    Large-document jobs time ``json.loads`` / ``deep_copy_value`` / get / put of a
    synthetic ~775 KB / ~38k-node fleet-shaped blob (1-thread and 8-thread).
    Frozen macOS also times GIL + large-document while ``NSApplication.run`` is
    on the main thread (no SPA). ``observationPersist`` times observation_leg
    plus ``FleetPersistencePolicy.persist`` of that document.
    ``scoresSolve`` times one real ``run_scores_tier_solve`` ``Solve()`` when
    ``scores_solve_tree`` points at an existing game tree (not copied into the
    repo). ``checkpoint`` is invoked after CLI measurements and before AppKit-on
    so a later ``NSApplication.run`` abort still leaves a JSON file.
    """
    gil = measure_sat_gil_overlap()
    cache_caps = _probe_document_cache_caps()
    file_json = time_file_json_jobs(storage_root, cache_caps=cache_caps)
    large_document = time_large_document_jobs(
        storage_root / "large-document",
        cache_caps=cache_caps,
    )
    observation_persist = time_observation_persist_jobs(
        open_probe_file_backend(storage_root / "observation-persist", cache_caps),
        scope_views=ResolvingScopeNodeViews(peek_compute_orchestrator),
    )
    scores_solve = _scores_solve_json(scores_solve_tree)
    payload: dict[str, Any] = {
        "pythonProgressedDuringSolve": gil.python_progressed_during_solve,
        "frozen": process_is_frozen(),
        "sysExecutable": sys.executable,
        "fileJson": {
            "jobCount": file_json.job_count,
            "wallSeconds": file_json.wall_seconds,
            "protocolCounts": file_json.protocol_counts,
        },
        "largeDocument": large_document.to_probe_json(),
        "observationPersist": observation_persist.to_probe_json(),
        "scoresSolve": scores_solve,
        "appKitOn": {
            "ran": False,
            "pythonProgressedDuringSolve": None,
            "gil": None,
            "largeDocument": None,
            "scoresSolve": None,
        },
        "interpreterPoolImportError": _interpreter_pool_import_error(),
        "gil": _gil_probe_json(gil),
    }
    if checkpoint is not None:
        checkpoint(payload)
    if _should_run_appkit_on():
        payload["appKitOn"] = _app_kit_on_measurements(
            storage_root / "appkit-on",
            scores_solve_tree=scores_solve_tree,
        )
    return payload


def run_console_package_probe_if_requested(argv: list[str] | None = None) -> int | None:
    """Run the occupancy probe when ``--console-package-probe`` is on argv.

    Returns an exit code when the flag is present, otherwise ``None`` so the
    process host can continue into the normal SPA launch. Uses a tmp tree, not
    the console data directory. Optional ``--scores-solve-tree`` reads an
    existing game tree in place (no dump copy, no SPA).
    """
    args = list(sys.argv if argv is None else argv)
    if PROBE_FLAG not in args:
        return None
    output_path = _path_flag_from_argv(args, OUTPUT_FLAG)
    scores_solve_tree = _path_flag_from_argv(args, SCORES_SOLVE_TREE_FLAG)

    def write_payload(payload: dict[str, Any]) -> None:
        text = json.dumps(payload, indent=2) + "\n"
        if output_path is not None:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(text, encoding="utf-8")

    with TemporaryDirectory(prefix="console-package-probe-") as tmp:
        payload = run_packaged_runtime_probe(
            storage_root=Path(tmp),
            scores_solve_tree=scores_solve_tree,
            checkpoint=write_payload if output_path is not None else None,
        )
    text = json.dumps(payload, indent=2) + "\n"
    write_payload(payload)
    sys.stdout.write(text)
    return 0


def _gil_probe_json(gil: SatGilOverlap) -> dict[str, object]:
    return {
        "overlapFraction": gil.overlap_fraction,
        "solveWallSeconds": gil.solve_wall_seconds,
        "solveStatus": gil.solve_status_name,
        "spinIncrements": gil.spin_increments,
    }


def _probe_document_cache_caps() -> DocumentCacheCaps:
    return document_cache_caps_from_config(get_config())


def _scores_solve_json(scores_solve_tree: Path | None) -> dict[str, object] | None:
    """Time one scores ``tier_solve`` on an existing data directory.

    The directory is opened the way the process opens its own data directory.
    """
    if scores_solve_tree is None:
        return None
    if not scores_solve_tree.is_dir():
        raise FileNotFoundError(f"scores solve tree is not a directory: {scores_solve_tree!s}")
    timing = time_scores_tier_solve_jobs(
        open_file_storage(scores_solve_tree, cache_caps=_probe_document_cache_caps())
    )
    return timing.to_probe_json()


def _should_run_appkit_on() -> bool:
    """Frozen macOS process host only. ``uv`` stays off AppKit (issue 468)."""
    return process_is_frozen() and sys.platform == "darwin"


def _app_kit_on_measurements(
    storage_root: Path,
    *,
    scores_solve_tree: Path | None = None,
) -> dict[str, object]:
    """GIL + large-document while AppKit runs, or a structured skip."""
    skipped: dict[str, object] = {
        "ran": False,
        "pythonProgressedDuringSolve": None,
        "gil": None,
        "largeDocument": None,
        "scoresSolve": None,
    }
    if not _should_run_appkit_on():
        return skipped

    from server.process_host.native_macos import run_work_while_appkit_runs

    def measure() -> tuple[SatGilOverlap, LargeDocumentJobTiming, dict[str, object] | None]:
        return (
            measure_sat_gil_overlap(),
            time_large_document_jobs(
                storage_root / "large-document",
                cache_caps=_probe_document_cache_caps(),
            ),
            _scores_solve_json(scores_solve_tree),
        )

    gil, large_document, scores_solve = run_work_while_appkit_runs(measure)
    return {
        "ran": True,
        "pythonProgressedDuringSolve": gil.python_progressed_during_solve,
        "gil": _gil_probe_json(gil),
        "largeDocument": large_document.to_probe_json(),
        "scoresSolve": scores_solve,
    }


def _path_flag_from_argv(argv: list[str], flag: str) -> Path | None:
    for index, arg in enumerate(argv):
        if arg == flag:
            if index + 1 >= len(argv):
                raise ValueError(f"{flag} requires a path")
            return Path(argv[index + 1])
        prefix = f"{flag}="
        if arg.startswith(prefix):
            value = arg[len(prefix) :]
            if not value:
                raise ValueError(f"{flag} requires a path")
            return Path(value)
    return None


def _interpreter_pool_import_error() -> str | None:
    """Try ``InterpreterPoolExecutor`` + ``import api``; return the exception text."""

    def import_api() -> None:
        import importlib

        importlib.import_module("api")

    try:
        with InterpreterPoolExecutor(max_workers=1, initializer=import_api) as pool:
            pool.submit(bool).result(timeout=30)
    except BaseException as exc:
        return f"{type(exc).__name__}: {exc}"
    return None
