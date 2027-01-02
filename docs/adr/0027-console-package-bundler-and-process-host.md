# v1 console package is PyInstaller onedir plus a thin process host

Status: accepted

v1 **console package** on macOS Apple Silicon and Windows x64 is produced by one **bundler**: PyInstaller 6.15+, onedir, `--windowed`. The running app is a thin **process host** (regular Mac `.app` + AppKit; Windows GUI subsystem + unowned HWND for a taskbar button) that translates OS Quit/Close into uvicorn `should_exit`. The SPA stays in the default browser. **Single-instance**: a second activation reuses that process (Windows: per-user lock file); two servers must not share one **console data directory**.

Unsigned v1 is acceptable. No Electron/Tauri SPA window. No tray in v1. **Installer wrapper**s and CI are [ADR 0028](0028-console-package-ci-and-installer-wrappers.md). **Listen-then-open** and reopen copy are [ADR 0029](0029-console-package-identity-and-install-over.md); the **process host** must still handle Mac reopen without creating a native window.

**Step after Quit:** a restart into an update is a normal Quit with one action recorded beforehand (`ProcessHostSession.stop_then`). The host asks the native loop for the same Quit that the user gives, stops and joins uvicorn, runs the action while it still holds the single-instance lock, releases the lock, and hard-exits. The action may replace the app's own files, so nothing after it imports a module. If it fails, the host shows the native failure dialog before it releases the lock, because compute threads outlive the server and may still write to the data directory, and then exits. Opening the app by hand during that time fails with "already running"; the dialog is given two minutes, so that one nobody closes does not keep the lock. A Windows message box has no time limit, so it is shown on a daemon thread that the host stops waiting for; it goes away with the process. To ask for the Quit, macOS performs the menu's `terminate:` on the main thread, and Windows posts `WM_CLOSE` to the host window.

## Considered options

- **Nuitka 4.2+ standalone** -- works on both OSes; slower CI compile, AGPL-with-exception, fewer FastAPI/uvicorn collect hooks. Rejected for v1.
- **cx_Freeze 8.5+ onedir** -- no Windows/macOS onefile; `bdist_msi` / `bdist_dmg` mix bundling with installer format. Rejected so the bundler is not the wrapper.
- **Briefcase GUI bundle** -- `.app`+DMG shape, but pip-into-bundle (not a uv-workspace collect) and the GUI path leans at a toolkit window. Rejected.
- **Split bundlers / py2app** -- py2app is macOS-only; py2exe was not verified for Python 3.14. One stack meets the map.
- **Electron or Tauri** -- rejected; Dock/taskbar identity does not need a webview.
- **PyInstaller onefile** -- extra extract on every launch; uvicorn SIGINT double-fire on the onefile parent. Rejected for onedir.
- **Windows second process** -- two uvicorn binds and two writers on the **file backend**. Rejected for **single-instance**.
- **Global named mutex only** -- Microsoft documents pre-create attacks; rejected in favor of a per-user lock file (mutex optional as well).

## Consequences

- Glossary: **bundler**, **process host**, **single-instance** in [CONTEXT.md](../../CONTEXT.md). Do not call the bundler **freeze** (that is **compute diagnostic mode**). Do not call the **process host** bare **host** (VGA Planets rules).
- OS Quit still sets uvicorn `should_exit` and joins that thread (5s graceful cap). The process host then `os._exit`s so CPython does not run `Py_Finalize` GC on a packaged heap. Cocoa `TerminateNow` remains cancelled so that join happens; macOS `exit()` inside the AppKit callback would skip it.
- The Mac **process host** has no window and sits behind the browser, so macOS would nap it and run analytic work at background priority. It registers `NSAppSleepDisabled` before it creates the `NSApplication`. The setting lasts for the process and is not saved to the user's preferences. In a small test app on macOS 27.2.1, registering it later or setting it in `Info.plist` had no effect, and holding a user-initiated `NSProcessInfo` activity only reached priority 20 (46 with the default registered). The opt-out is always on, not tied to running work: that needs no link to the **compute orchestrator**, and the idle app used about 0.1 s of CPU in two minutes.
- First implementation may still need hidden-imports (OR-Tools SAT, uvicorn factory string) and a Windows VC++ redistributable; that is not a second bundler.
- Research notes (not on `main`): `docs/research/console-package-freeze-stack.md`, `docs/research/console-package-process-host.md`.

See also: [Choose v1 freeze and process host](https://github.com/SteveDraper/Planets-Console/issues/428), map [v1 Mac and Windows console package](https://github.com/SteveDraper/Planets-Console/issues/423).
