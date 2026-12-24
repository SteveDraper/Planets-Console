"""Cycle detection for analytic export resolution."""

from api.exceptions import RESULT_FAILURE_CLIENT_DETAIL, CoreAPIError


class ExportCycleDetectedError(CoreAPIError):
    """Same export resolution key was re-entered during one query."""

    client_detail = RESULT_FAILURE_CLIENT_DETAIL
    http_error = 422
