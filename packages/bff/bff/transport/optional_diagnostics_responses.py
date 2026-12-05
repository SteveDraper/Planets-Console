"""Base for BFF responses that carry optional request diagnostics."""

from typing import Any

from pydantic import BaseModel, Field


class OmitNullDiagnosticsBase(BaseModel):
    """Optional BFF request diagnostics; omitted from JSON when null."""

    diagnostics: dict[str, Any] | None = Field(
        default=None,
        description="Request timing tree; present when includeDiagnostics=true.",
        exclude_if=lambda diagnostics: diagnostics is None,
    )
