"""Read JSON documents under fleet storage keys."""

from __future__ import annotations

from api.exceptions import FLEET_FAILURE_CLIENT_DETAIL, NotFoundError, ValidationError
from api.storage.base import StorageBackend


def read_json_object(storage: StorageBackend, key: str) -> dict[str, object] | None:
    """The stored JSON object at ``key``, or ``None`` when nothing is stored."""
    try:
        data = storage.get(key)
    except NotFoundError:
        return None
    if data is None:
        return None
    if not isinstance(data, dict):
        raise ValidationError(
            f"stored fleet document at {key} must be a JSON object",
            client_detail=FLEET_FAILURE_CLIENT_DETAIL,
        )
    return data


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
