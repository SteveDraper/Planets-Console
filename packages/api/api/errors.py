"""FastAPI HTTP exception handling for the Core API."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Type

from fastapi import Request
from fastapi.responses import JSONResponse

from api.exceptions import (
    INTERNAL_ERROR_DETAIL,
    ConflictError,
    CoreAPIError,
    DiscardedWorkRefused,
    FleetGapFillEpochInvalidated,
    FleetMaterializationTimeoutError,
    FleetScoresEvidenceOpenError,
    LoginCredentialsRequiredError,
    NotFoundError,
    PlanetsConsoleError,
    PreHostTurnRejectedError,
    UnhandledFormatError,
    UpstreamPlanetsError,
    ValidationError,
    client_error_detail,
    log_withheld_error,
)

__all__ = [
    "INTERNAL_ERROR_DETAIL",
    "ConflictError",
    "CoreAPIError",
    "DiscardedWorkRefused",
    "FleetGapFillEpochInvalidated",
    "FleetMaterializationTimeoutError",
    "FleetScoresEvidenceOpenError",
    "LoginCredentialsRequiredError",
    "NotFoundError",
    "PlanetsConsoleError",
    "PreHostTurnRejectedError",
    "UnhandledFormatError",
    "UpstreamPlanetsError",
    "ValidationError",
    "client_error_detail",
    "log_withheld_error",
    "make_http_exception_handler",
]

logger = logging.getLogger(__name__)


def make_http_exception_handler(
    root_exception_cls: Type[PlanetsConsoleError],
) -> Callable[[Request, Exception], Awaitable[JSONResponse]]:
    """Return a FastAPI/Starlette exception handler for the given root exception class.

    Use with app.add_exception_handler(Exception, make_http_exception_handler(YourRootError)).

    - Exceptions that are instances of root_exception_cls (or subclasses) are
      returned with status_code = exc.http_error and body
      {"detail": client_error_detail(exc)}. One whose own message is withheld is
      logged with request details.
    - All other exceptions are logged at ERROR with stack trace and request
      details, and a 500 response is returned.
    """

    async def handler(request: Request, exc: Exception) -> JSONResponse:
        request_details = {
            "url": str(request.url),
            "method": request.method,
            "path": request.url.path,
            "query": str(request.query_params),
        }
        if isinstance(exc, root_exception_cls):
            detail = client_error_detail(exc, INTERNAL_ERROR_DETAIL)
            log_withheld_error(logger, exc, detail, context="Request failed", extra=request_details)
            return JSONResponse(status_code=exc.http_error, content={"detail": detail})
        logger.error("Unexpected exception: %s", exc, exc_info=True, extra=request_details)
        return JSONResponse(status_code=500, content={"detail": INTERNAL_ERROR_DETAIL})

    return handler
