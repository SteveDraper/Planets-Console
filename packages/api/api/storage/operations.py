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


def read_json_fields(
    storage: StorageBackend,
    key: str,
    names: tuple[str, ...],
) -> dict[str, object] | None:
    """The named fields of the JSON object at ``key``, or ``None`` when any is absent.

    Only the named fields are copied out of the stored document. Each field is a
    storage read of its own, so a caller that needs them from one write must
    keep writers out for the call.
    """
    fields: dict[str, object] = {}
    for name in names:
        try:
            fields[name] = storage.get(f"{key}/{name}")
        except NotFoundError:
            return None
    return fields
