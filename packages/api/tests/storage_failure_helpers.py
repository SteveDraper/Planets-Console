"""Storage backends that fail on demand."""

from __future__ import annotations

from api.storage.memory_asset import MemoryAssetBackend


class FailingDeleteBackend(MemoryAssetBackend):
    """Memory backend whose delete of one key raises."""

    def __init__(self) -> None:
        super().__init__(initial={})
        self.failing_key: str | None = None

    def delete(self, key: str) -> None:
        if key == self.failing_key:
            raise OSError("disk failure")
        super().delete(key)
