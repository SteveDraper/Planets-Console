"""SPA shell bootstrap: config surfaced for first paint without hard-coding in the frontend."""

from api.services.compute_diagnostics_service import compute_diagnostics_enabled
from api.services.console_update_service import can_check_for_console_update
from fastapi import APIRouter
from pydantic import ConfigDict, Field

from bff.config import get_config
from bff.diagnostics_dep import (
    IncludeDiagnostics,
    finish_response,
    optional_request_root,
    with_timed_child,
)
from bff.transport.optional_diagnostics_responses import OmitNullDiagnosticsBase

router = APIRouter()


class ShellBootstrapResponse(OmitNullDiagnosticsBase):
    model_config = ConfigDict(populate_by_name=True)

    show_initial_game: str | None = Field(
        default=None,
        serialization_alias="showInitialGame",
        description="Stored game id to load automatically without login, or null when disabled.",
    )
    compute_diagnostics_enabled: bool = Field(
        default=False,
        serialization_alias="computeDiagnosticsEnabled",
        description="When true, the diagnostics modal exposes compute orchestrator controls.",
    )
    can_check_for_updates: bool = Field(
        serialization_alias="canCheckForUpdates",
        description="When true, this is an installed app and GET /console-update/check works.",
    )


@router.get("/bootstrap", response_model=ShellBootstrapResponse)
def get_shell_bootstrap(include: IncludeDiagnostics = False) -> object:
    """Return shell-oriented server config for the SPA (e.g. optional default game id)."""
    raw = get_config().show_initial_game
    if raw is None:
        show: str | None = None
    else:
        trimmed = raw.strip()
        show = trimmed if trimmed else None
    root = optional_request_root(include, "GET", "/shell/bootstrap", handler="get_shell_bootstrap")

    def work() -> ShellBootstrapResponse:
        return ShellBootstrapResponse(
            show_initial_game=show,
            compute_diagnostics_enabled=compute_diagnostics_enabled(),
            can_check_for_updates=can_check_for_console_update(),
        )

    result = with_timed_child(root, "get_shell_bootstrap", "total", work)
    return finish_response(result, root)
