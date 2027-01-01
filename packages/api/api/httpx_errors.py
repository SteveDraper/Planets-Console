"""Log-safe descriptions of httpx failures."""

from __future__ import annotations

import httpx


def safe_httpx_error_summary(exc: httpx.HTTPError) -> str:
    """Describe an httpx error without str(exc); httpx often embeds full URLs with query params."""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"{exc.request.method} {exc.request.url.path} -> HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.RequestError):
        return f"{exc.request.method} {exc.request.url.path}: {type(exc).__name__}"
    return type(exc).__name__
