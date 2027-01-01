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
