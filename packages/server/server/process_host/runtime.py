"""Process host runtime: packaged config, uvicorn worker, OS event loop."""

from __future__ import annotations

import faulthandler
import logging
import os
import signal
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

import uvicorn
from api import config as api_config
from api.console_installer import ConsoleInstaller
from api.console_release import ConsolePlatform, SemVer, parse_semver
from api.services.console_update_service import install_console_updater
from api.services.console_updater import ConsoleUpdater
from bff import config as bff_config

from server.app import create_app
from server.cli import GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS
from server.config import load_packaged_config
from server.console_data_directory import console_data_directory
from server.package_identity import CONSOLE_PACKAGE_DISPLAY_NAME, console_package_version
from server.process_host.bundled_paths import (
    apply_frontend_dist_env,
    is_frozen,
    running_macos_app,
)
from server.process_host.loopback import (
    LOOPBACK_HOST,
    PREFERRED_PORT,
    HealthWaitError,
    LoopbackBindError,
    next_free_loopback_port,
    open_spa,
    wait_for_health,
)
from server.process_host.single_instance import (
    LOCK_FILE_NAME,
    SingleInstanceLock,
    SingleInstancePortError,
    read_published_port,
)
from server.process_host.support import HostFailure, configure_support_logging, show_failure_dialog

_LOGGER = logging.getLogger("server.process_host")

# Measurement launches pass this so the SPA does not open a second table stream.
NO_BROWSER_FLAG = "--no-browser"
# When set to a file path, SIGUSR1 appends an all-thread Python traceback there.
TRACE_DUMP_ENV = "PLANETS_CONSOLE_TRACE_DUMP"
# ``sys.platform`` to the package built for it.
_CONSOLE_PLATFORMS = {
    "darwin": ConsolePlatform.MACOS_ARM64,
    "win32": ConsolePlatform.WINDOWS_X64,
}
# faulthandler writes this fd from the signal handler, so it stays open for the process.
_trace_dump_file: TextIO | None = None


def browser_open_requested(argv: list[str] | None = None) -> bool:
    """Return whether this launch should open the SPA in the default browser."""
    args = sys.argv if argv is None else argv
    return NO_BROWSER_FLAG not in args


def exit_without_interpreter_teardown(code: int = 0) -> None:
    """End the process without CPython ``Py_Finalize`` module GC.

    Packaged heaps can be many gigabytes after a long session. Interpreter
    shutdown then holds the GIL in ``gc_collect_main`` for minutes after OS
    Quit has already stopped uvicorn. ``os._exit`` skips that sweep.
    """
    for handler in logging.root.handlers:
        try:
            handler.flush()
        except OSError:
            pass
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        try:
            stream.flush()
        except OSError:
            pass
    os._exit(code)


@dataclass
class ProcessHostSession:
    """Callbacks that stop uvicorn or reopen the SPA, for the native event loop and updates."""

    port: int
    server: uvicorn.Server
    after_stop: Callable[[], None] | None = field(default=None, init=False)
    """What to run between the server's stop and the exit. Final once a stop has begun."""
    _is_stopping: bool = field(default=False, init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    """Guards ``after_stop`` and ``_is_stopping``."""

    def request_stop(self) -> None:
        with self._lock:
            self._is_stopping = True
        self.server.should_exit = True

    def stop_then(self, action: Callable[[], None]) -> None:
        """Quit as the user would, and run ``action`` after the server has stopped.

        Returning means that ``action`` will run. Raises, with nothing recorded, when a stop has
        already begun or the quit cannot be requested.
        """
        with self._lock:
            if self._is_stopping or self.after_stop is not None:
                raise RuntimeError("The process host is already stopping")
            self.after_stop = action
        try:
            _request_native_quit()
        except Exception:
            with self._lock:
                # The user can quit meanwhile. That stop runs the action, as asked.
                if self._is_stopping:
                    _LOGGER.exception("Quit request failed, but the host is stopping")
                    return
                self.after_stop = None
            raise

    def reopen_browser(self) -> None:
        if not browser_open_requested():
            _LOGGER.info("Skipping browser reopen (%s)", NO_BROWSER_FLAG)
            return
        open_spa(self.port)


def main() -> int:
    """Entry for the packaged process host. Returns a process exit code."""
    # Literal matches packaged_runtime_probe.PROBE_FLAG; keep this check lazy so
    # a normal launch does not import the occupancy probe (OR-Tools + SAT).
    if "--console-package-probe" in sys.argv:
        from server.process_host.packaged_runtime_probe import (
            run_console_package_probe_if_requested,
        )

        exit_code = run_console_package_probe_if_requested(sys.argv)
        if exit_code is None:
            raise RuntimeError("console-package probe flag was set but the probe declined")
        return exit_code
    try:
        return _run()
    except HostFailure as exc:
        show_failure_dialog(str(exc))
        return 1
    except Exception as exc:
        _LOGGER.exception("Process host crashed")
        show_failure_dialog(
            f"{CONSOLE_PACKAGE_DISPLAY_NAME} could not start.\n\n{exc}\n\n"
            "See logs in the Planets Console data folder."
        )
        return 1


def _run() -> int:
    data_dir = console_data_directory()
    data_dir.mkdir(parents=True, exist_ok=True)
    log_path = configure_support_logging(data_dir)
    _LOGGER.info(
        "Starting %s %s",
        CONSOLE_PACKAGE_DISPLAY_NAME,
        console_package_version(),
    )
    lock = SingleInstanceLock(data_dir / LOCK_FILE_NAME)
    if not lock.try_acquire():
        return _reopen_existing_instance(lock.port_path)

    try:
        return _run_as_primary(lock, log_path)
    finally:
        lock.release()


def _reopen_existing_instance(port_path: Path) -> int:
    try:
        port = read_published_port(port_path)
        wait_for_health(port, timeout_seconds=30.0)
        if browser_open_requested():
            open_spa(port)
        else:
            _LOGGER.info("Skipping browser reopen of existing instance (%s)", NO_BROWSER_FLAG)
        return 0
    except (SingleInstancePortError, HealthWaitError) as exc:
        raise HostFailure(
            f"{CONSOLE_PACKAGE_DISPLAY_NAME} is already running but could not "
            f"reopen the browser.\n\n{exc}"
        ) from exc


def _run_as_primary(lock: SingleInstanceLock, log_path: Path) -> int:
    dist = apply_frontend_dist_env()
    if not dist.is_dir():
        raise HostFailure(f"{CONSOLE_PACKAGE_DISPLAY_NAME} is missing the web UI files at {dist}.")
    try:
        port = next_free_loopback_port(PREFERRED_PORT)
    except LoopbackBindError as exc:
        raise HostFailure(str(exc)) from exc
    lock.write_bound_port(port)
    _configure_packaged_server(port)
    server = _build_uvicorn_server(port)
    session = ProcessHostSession(port=port, server=server)
    version = parse_semver(console_package_version())
    installer = _console_installer(session, version, log_path)
    _install_console_updater_when_frozen(version, installer)
    # Listed before the server can start an update, whose workspace must not be deleted.
    leftover_workspaces = _leftover_workspaces(installer)
    thread = threading.Thread(target=server.run, name="uvicorn-process-host", daemon=True)
    thread.start()
    try:
        wait_for_health(port)
    except HealthWaitError as exc:
        session.request_stop()
        thread.join(timeout=GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS)
        raise HostFailure(
            f"{CONSOLE_PACKAGE_DISPLAY_NAME} did not become ready.\n\n{exc}\n\nLog file: {log_path}"
        ) from exc
    if leftover_workspaces:
        threading.Thread(
            target=_discard_workspaces,
            args=(installer, leftover_workspaces),
            name="console-update-cleanup",
            daemon=True,
        ).start()
    if browser_open_requested():
        open_spa(port)
    else:
        _LOGGER.info("Skipping browser open (%s)", NO_BROWSER_FLAG)
    _arm_sigusr1_trace_dump()
    _run_native_loop(session)
    session.request_stop()
    thread.join(timeout=GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS + 1.0)
    try:
        # Under the lock, so that no other process host starts from a half-finished change.
        # It may replace this app's files, so nothing after it may import a module.
        failure = _run_after_stop(session.after_stop) if session.after_stop else None
        # ``os._exit`` skips ``_run``'s ``finally``, so drop the lock first.
        lock.release()
        if failure is not None:
            show_failure_dialog(failure)
        _LOGGER.info("Stopped server; exiting without interpreter teardown")
    finally:
        exit_without_interpreter_teardown(0)
    return 0


def _run_after_stop(action: Callable[[], None]) -> str | None:
    """Run ``action``. Return the text that tells the user how it failed, or None."""
    try:
        action()
    except HostFailure as exc:
        _LOGGER.exception("The step after the server stopped failed")
        return str(exc)
    except Exception as exc:
        _LOGGER.exception("The step after the server stopped failed unexpectedly")
        return (
            f"{CONSOLE_PACKAGE_DISPLAY_NAME} could not finish restarting.\n\n{exc}\n\n"
            "See logs in the Planets Console data folder."
        )
    return None


def _configure_packaged_server(port: int) -> None:
    root = load_packaged_config(
        override_specs=[
            f"server.host={LOOPBACK_HOST}",
            f"server.port={port}",
        ]
    )
    api_config.set_config(root.api)
    bff_config.set_config(root.bff)


def _console_installer(
    session: ProcessHostSession, version: SemVer, log_path: Path
) -> ConsoleInstaller | None:
    """The installer for this platform's package, or None when updates cannot be installed."""
    if not is_frozen() or sys.platform != "darwin":
        return None
    from server.process_host.macos_installer import MacosConsoleInstaller, load_folder_exchange

    return MacosConsoleInstaller(
        installed_app=running_macos_app(),
        installed_version=version,
        stop_then=session.stop_then,
        exchange_folders=load_folder_exchange(),
        support_log=log_path,
    )


def _leftover_workspaces(installer: ConsoleInstaller | None) -> list[Path]:
    """What earlier updates left on disk. A failure only puts the cleanup off."""
    if installer is None:
        return []
    try:
        return installer.leftover_workspaces()
    except Exception:
        _LOGGER.exception("Files of earlier updates could not be listed")
        return []


def _discard_workspaces(installer: ConsoleInstaller, workspaces: list[Path]) -> None:
    for workspace in workspaces:
        try:
            installer.discard_workspace(workspace)
        except Exception:
            _LOGGER.exception("Files of an earlier update could not be removed: %s", workspace)


def _install_console_updater_when_frozen(
    version: SemVer, installer: ConsoleInstaller | None
) -> None:
    if not is_frozen():
        return
    install_console_updater(
        ConsoleUpdater(
            version=version,
            platform=_CONSOLE_PLATFORMS[sys.platform],
            installer=installer,
        )
    )


def _build_uvicorn_server(port: int) -> uvicorn.Server:
    config = uvicorn.Config(
        create_app,
        host=LOOPBACK_HOST,
        port=port,
        factory=True,
        reload=False,
        log_config=None,
        access_log=True,
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS,
    )
    return uvicorn.Server(config)


def _arm_sigusr1_trace_dump() -> None:
    """Arm an all-thread traceback dump on SIGUSR1 when ``TRACE_DUMP_ENV`` is a path.

    Unset leaves the process host unchanged. The file stays open so the signal
    handler can write it without taking the GIL.
    """
    global _trace_dump_file
    path = os.environ.get(TRACE_DUMP_ENV)
    if not path:
        return
    if not hasattr(signal, "SIGUSR1"):
        _LOGGER.warning("%s is set but SIGUSR1 is unavailable on this platform", TRACE_DUMP_ENV)
        return
    _trace_dump_file = open(path, "a", encoding="utf-8")
    faulthandler.register(signal.SIGUSR1, file=_trace_dump_file, all_threads=True)
    _LOGGER.info("SIGUSR1 traceback dump armed at %s", path)


def _run_native_loop(session: ProcessHostSession) -> None:
    system = sys.platform
    if system == "darwin":
        from server.process_host.native_macos import run_appkit_loop

        run_appkit_loop(session)
        return
    if system == "win32":
        from server.process_host.native_windows import run_win32_loop

        run_win32_loop(session)
        return
    raise HostFailure(
        f"{CONSOLE_PACKAGE_DISPLAY_NAME} packaged launch is not supported on {system!r}."
    )


def _request_native_quit() -> None:
    """Ask the native loop for the Quit that a user gives. Returns without waiting."""
    if sys.platform == "darwin":
        from server.process_host.native_macos import request_native_quit

        request_native_quit()
        return
    raise RuntimeError(f"The process host cannot ask for a quit on {sys.platform!r}")
