"""Process composition: production migrations, the configured backend and the process stack.

This composition module sits above ``api.storage``, ``api.analytics`` and
``api.services``. It binds analytic migration steps, instantiates the
configured backend and builds the one service stack every entry point (Core
requests, the BFF, MCP and the orchestrator nodes they submit) shares.
``api.storage`` and ``api.services.stack`` must not import this module.

The backend and the stack share one lifetime, so ``_process_lock`` guards both.
Accessors read lock-free and build under the lock; the stack build opens the
backend in the same hold. The lock is a leaf: nothing calls these accessors
while holding another lock.
"""

import json
import threading
from dataclasses import replace
from pathlib import Path

from api.analytics.fleet.fleet_table_stream_registry import (
    reset_fleet_table_stream_registry_for_tests,
)
from api.analytics.fleet.fleet_table_stream_scheduler import (
    reset_fleet_table_stream_scheduler_for_tests,
)
from api.analytics.fleet.storage_migration import fleet_storage_migration
from api.analytics.military_score_inference.inference_scheduler import (
    reset_inference_row_scheduler_for_tests,
)
from api.analytics.military_score_inference.inference_table_stream_registry import (
    reset_inference_table_stream_registry_for_tests,
)
from api.analytics.scores.hull_mask_overrides import clear_hull_mask_overrides
from api.analytics.scores.storage_migration import scores_inference_row_storage_migration
from api.config import ApiConfig, get_config
from api.services.stack import ServiceStack, build_service_stack
from api.storage.base import StorageBackend
from api.storage.document_lru import DocumentCacheCaps
from api.storage.file import FileStorageBackend
from api.storage.memory_asset import MemoryAssetBackend
from api.storage.migrations import (
    DEFAULT_STORAGE_FORMAT,
    StorageFormat,
    StorageMigration,
)

_process_lock = threading.Lock()
_backend_cache: StorageBackend | None = None
_process_stack: ServiceStack | None = None


def production_migrations() -> tuple[StorageMigration, ...]:
    """Return the steps a process or maintenance script binds when opening a data directory."""
    return (
        fleet_storage_migration(),
        scores_inference_row_storage_migration(),
    )


def production_storage_format() -> StorageFormat:
    """Return the format a process or maintenance script uses to open a data directory.

    This is the only place analytic steps are bound. ``StorageFormat`` rejects
    a step list that is not versions ``1..N`` in order.
    """
    return replace(DEFAULT_STORAGE_FORMAT, migrations=production_migrations())


def _load_asset(path: Path | None) -> dict:
    """Load a current-layout logical JSON tree.

    ``None`` returns an empty tree. A path that is not a file raises.
    ``MemoryAssetBackend`` partitions the tree and rejects the ``meta``
    namespace.
    """
    if path is None:
        return {}
    if not path.is_file():
        raise FileNotFoundError(f"Storage asset path is not a file: {path!s}")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def document_cache_caps_from_config(cfg: ApiConfig) -> DocumentCacheCaps:
    """Return the file-backend document cache caps declared on ``cfg``."""
    return DocumentCacheCaps(
        small_document_maxsize=cfg.storage_small_document_lru_maxsize,
        large_document_maxsize=cfg.storage_large_document_lru_maxsize,
    )


def open_file_storage(storage_root: Path, *, cache_caps: DocumentCacheCaps) -> StorageBackend:
    """Open a data directory on disk at ``production_storage_format()``.

    An older supported directory runs its due migrations on open, as it does
    when the process starts.
    """
    return FileStorageBackend(
        storage_root,
        cache_caps=cache_caps,
        storage_format=production_storage_format(),
    )


def _backend_locked() -> StorageBackend:
    """Return the process backend, opening the configured one when none is open.

    The caller holds ``_process_lock``.
    """
    global _backend_cache
    if _backend_cache is not None:
        return _backend_cache
    cfg = get_config()
    if cfg.storage_backend == "ephemeral":
        asset_path = Path(cfg.storage_asset_path) if cfg.storage_asset_path else None
        initial = _load_asset(asset_path)
        _backend_cache = MemoryAssetBackend(
            initial=initial, storage_format=production_storage_format()
        )
    elif cfg.storage_backend == "file":
        _backend_cache = open_file_storage(
            Path(cfg.storage_root),
            cache_caps=document_cache_caps_from_config(cfg),
        )
    else:
        raise ValueError(f"Unknown storage_backend: {cfg.storage_backend!r}")
    return _backend_cache


def get_storage() -> StorageBackend:
    """Return the configured storage backend, opened once per process."""
    backend = _backend_cache
    if backend is not None:
        return backend
    with _process_lock:
        return _backend_locked()


def get_process_service_stack() -> ServiceStack:
    """Return the process service stack, built once over the process backend.

    Core request dependencies, the BFF facade and the MCP mount all resolve
    services here, so generations, caches and the scores scheduler held on the
    stack are shared by every entry point and by the orchestrator nodes they
    submit.
    """
    global _process_stack
    stack = _process_stack
    if stack is not None:
        return stack
    with _process_lock:
        if _process_stack is None:
            _process_stack = build_service_stack(_backend_locked())
        return _process_stack


def clear_backend_cache() -> None:
    """Drop the backend and the service stack together, then reset analytic singletons.

    Tests call this after a config change, and separate processes call it
    before opening their own data directory. Both references are swapped in
    one lock hold, so a concurrent first use never binds a new stack to the
    old backend. The old stack's background workers are shut down, and the
    process-wide stream, scheduler and hull mask singletons are reset, with
    the lock released.
    """
    global _backend_cache, _process_stack
    with _process_lock:
        stack = _process_stack
        _backend_cache = None
        _process_stack = None
    if stack is not None:
        stack.analytics.shutdown_background_workers()
    clear_hull_mask_overrides()
    reset_inference_row_scheduler_for_tests()
    reset_inference_table_stream_registry_for_tests()
    reset_fleet_table_stream_scheduler_for_tests()
    reset_fleet_table_stream_registry_for_tests()
