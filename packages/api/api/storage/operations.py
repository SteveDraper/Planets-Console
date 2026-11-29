"""Operations over any ``StorageBackend`` that treat an absent key as empty."""

from __future__ import annotations

from api.errors import NotFoundError
from api.storage.base import StorageBackend


def list_segments(storage: StorageBackend, prefix: str) -> list[str]:
    """Child segments under ``prefix``, in listing order; empty when it is absent."""
    try:
        return storage.list(prefix)
    except NotFoundError:
        return []


def list_int_segments(storage: StorageBackend, prefix: str) -> list[int]:
    """The integer child segments under ``prefix``, ascending; empty when it is absent."""
    return sorted(int(segment) for segment in list_segments(storage, prefix) if segment.isdigit())


def delete_if_present(storage: StorageBackend, key: str) -> bool:
    """Delete ``key``. Return whether a document was present."""
    try:
        storage.delete(key)
    except NotFoundError:
        return False
    return True
