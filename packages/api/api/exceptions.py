"""Exception hierarchy for the Core API (transport-free).

All package-raised exceptions should inherit from CoreAPIError (or a descendant).
Each exception class may override `http_error` (default 500) to control the
HTTP status returned to the client when handled by the FastAPI layer.

``str(error)`` is the internal message, which may name a perspective, a player
id or a storage path. ``client_error_detail`` decides what the user sees.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime

from api.compute.persistence import PersistDeferredError, PersistDependencyRecovery

INTERNAL_ERROR_DETAIL = "Internal server error"

FLEET_FAILURE_CLIENT_DETAIL = (
    "Fleet could not be worked out for this player. The server log has the details."
)
SCORES_FAILURE_CLIENT_DETAIL = (
    "Scores could not be worked out for this player. The server log has the details."
)
RESULT_FAILURE_CLIENT_DETAIL = (
    "This result could not be worked out. The server log has the details."
)


def turn_not_stored_client_detail(turn_number: int) -> str:
    """What the user sees when a stored turn that a request needs is missing."""
    return f"Turn {turn_number} is not stored."


class PlanetsConsoleError(Exception):
    """Base for all server-side exceptions that map to an HTTP status.

    Subclass this in each package (CoreAPIError, BFFError) so that handlers
    can return the exception's http_error as the response status.

    Set ``client_detail``, on the class or at the raise, when the message is not
    fit to show the user, such as one that names a perspective or player id.
    """

    http_error: int = 500
    client_detail: str | None = None

    def __init__(
        self,
        message: str = "",
        *,
        http_error: int | None = None,
        client_detail: str | None = None,
    ) -> None:
        super().__init__(message)
        if http_error is not None:
            self.http_error = http_error
        if client_detail is not None:
            self.client_detail = client_detail


def client_error_detail(error: BaseException | None, fallback: str) -> str:
    """The text a client is shown for ``error``.

    ``client_detail`` when set, else a package error's own message, else
    ``fallback``: other exceptions, and a failure that recorded none, say nothing
    a user can act on. Pure; the caller logs with ``log_withheld_error``.
    """
    if not isinstance(error, PlanetsConsoleError):
        return fallback
    return error.client_detail or str(error) or fallback


def log_withheld_error(
    logger: logging.Logger,
    error: BaseException,
    shown: str | None,
    *,
    context: str,
    extra: Mapping[str, object] | None = None,
) -> None:
    """Log ``error`` when the client was ``shown`` other text than its message.

    ``shown`` is None when the client was shown no error text at all. Logged with
    the traceback at ERROR, except a ``NotFoundError``, which is often normal control
    flow: one INFO line without it.
    """
    if shown == str(error):
        return
    if isinstance(error, NotFoundError):
        logger.info("%s: %s", context, error, extra=extra)
        return
    logger.error("%s: %s", context, error, exc_info=error, extra=extra)


class CoreAPIError(PlanetsConsoleError):
    """Root exception for the Core REST API package.

    All exceptions raised by the Core API should inherit from this (or a
    descendant). Override the class attribute `http_error` for a fixed status
    per exception type, or pass `http_error=` to the constructor for one-off
    overrides.
    """

    http_error: int = 500


# --- Store / storage layer exceptions (design §6) ---


class NotFoundError(CoreAPIError):
    """Path does not exist (read/update/delete)."""

    http_error: int = 404


class ConflictError(CoreAPIError):
    """Create on existing path, or update would change node type."""

    http_error: int = 409


class ValidationError(CoreAPIError):
    """Invalid payload/path (e.g. reserved @ key, malformed path segment)."""

    http_error: int = 422


class UnhandledFormatError(CoreAPIError):
    """Stored data is outside the layouts this code can open."""

    http_error: int = 422

    def __init__(
        self,
        found: str,
        detail: str,
        *,
        minimum_version: str | None = None,
        maximum_version: str | None = None,
    ) -> None:
        self.found_version = found
        self.minimum_version = minimum_version
        self.maximum_version = maximum_version
        super().__init__(f"Unhandled storage format: {detail}")

    @classmethod
    def below_minimum(cls, found: str, minimum: str) -> UnhandledFormatError:
        return cls(
            found,
            f"found version {found}, minimum supported version {minimum}",
            minimum_version=minimum,
        )

    @classmethod
    def above_maximum(cls, found: str, maximum: str) -> UnhandledFormatError:
        return cls(
            found,
            f"found version {found}, maximum supported version {maximum}",
            maximum_version=maximum,
        )

    @classmethod
    def unreadable_stamp(cls) -> UnhandledFormatError:
        return cls(
            "unreadable",
            "storage version stamp is not an object with an integer version",
        )


class LoginCredentialsRequiredError(CoreAPIError):
    """Stored API key is missing and no password was supplied for refresh."""

    http_error: int = 401


class UpstreamPlanetsError(CoreAPIError):
    """Planets.nu HTTP or transport failure, or an unusable response body."""

    http_error: int = 502


class UpstreamGitHubError(CoreAPIError):
    """GitHub HTTP or transport failure, or an unusable response body."""

    http_error: int = 502


class GitHubDownloadCorruptError(UpstreamGitHubError):
    """A downloaded release asset is not the file that the release describes."""


class GitHubRateLimitedError(UpstreamGitHubError):
    """GitHub asked for a wait; ``retry_at`` is when it ends, or None when not stated."""

    def __init__(self, *, retry_at: datetime | None) -> None:
        super().__init__("GitHub rate limit reached.")
        self.retry_at = retry_at


class PreHostTurnRejectedError(UpstreamPlanetsError):
    """A turn document is the pre-host turn N of a game whose accelerated start has closed.

    The host-processed turn N supersedes it, so it is never stored.
    """


class FleetLedgerInvariantError(CoreAPIError):
    """A fleet ledger about to be persisted violates a semantic invariant.

    The codec accepted its structure, so the ledger was built wrong in memory: a
    broken internal contract, not bad caller input.
    """

    client_detail = FLEET_FAILURE_CLIENT_DETAIL


class InferenceSearchInvariantError(CoreAPIError):
    """A military score inference search met a state its own contract rules out.

    The catalog, a model or a ladder was built wrong in memory: a broken internal
    contract, not bad caller input. The tier step fails and nothing from it is persisted.
    """

    client_detail = SCORES_FAILURE_CLIENT_DETAIL


class FleetMaterializationTimeoutError(CoreAPIError):
    """Coordinated fleet gap-fill did not complete within the waiter timeout."""

    http_error: int = 504


class FleetGapFillEpochInvalidated(CoreAPIError):
    """Fleet gap-fill aborted because invalidation generation bumped mid-chain.

    Callers should treat this as retryable: exit the current leg and re-queue
    (orchestrator epoch discard, stream reschedule, or a later ensure) rather
    than spinning synchronous rematerializations on the same worker.
    """

    client_detail = FLEET_FAILURE_CLIENT_DETAIL
    http_error: int = 409


class DiscardedWorkRefused(CoreAPIError):
    """In-flight work must not persist or stamp the new evidence mark.

    The mark moved, a bump discarded the step before it could stamp, or the
    write would replace a stored result its write intent may not replace. The
    write does not land and the worker does not stamp the new generation.
    """

    client_detail = RESULT_FAILURE_CLIENT_DETAIL
    http_error: int = 409


class ScoresTierOutcomeError(CoreAPIError):
    """A scores tier job finished with a row status that does not close turn evidence.

    Every status the tier ladder, refusal, stop and accelerated builders produce
    is durable, so this is a broken contract, not a wait. The scores node fails;
    a later ``force_fresh`` submit replaces it. The message is shown on the
    stream row and to ensure callers.
    """

    def __init__(self, *, run_id: str, status: str) -> None:
        super().__init__(
            f"Inference finished with a result that cannot be saved (status {status!r})."
        )
        self.run_id = run_id
        self.status = status


class FleetScoresEvidenceOpenError(PersistDeferredError, CoreAPIError):
    """Fleet host-turn persist refused because same-turn scores evidence is open.

    Completing the fleet node would unlock dependents and leave a non-final ledger
    with no automatic rematerialization. Carries a :class:`PersistDependencyRecovery`
    that recreates same-turn scores from ``tier_solve``; the orchestrator handles the base
    :class:`PersistDeferredError` generically (demote to ``waiting_deps`` + dep submit).
    """

    client_detail = FLEET_FAILURE_CLIENT_DETAIL
    http_error: int = 409

    def __init__(self, message: str = "", *, recovery: PersistDependencyRecovery) -> None:
        PersistDeferredError.__init__(self, message, recovery=recovery)
