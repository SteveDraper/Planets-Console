"""A GitHub Release as GitHub publishes it. Field names match GitHub's."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class GitHubReleaseAsset:
    name: str
    size: int
    """Size in bytes."""
    digest: str | None = None
    """Hash algorithm and value, such as ``sha256:9a5e...``, when GitHub gives one."""


@dataclass(frozen=True)
class GitHubRelease:
    tag_name: str
    published_at: datetime
    assets: list[GitHubReleaseAsset]
