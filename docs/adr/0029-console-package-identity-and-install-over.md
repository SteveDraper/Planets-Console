# v1 console package identity, install-over, and listen-then-open

Status: accepted

v1 **console package** identity is display name **Planets Console**, `CFBundleIdentifier` `com.github.stevedraper.planets-console`, `AppUserModelID` `SteveDraper.PlanetsConsole`, and Inno `AppId` `{933C1FA0-3D30-4611-AE34-2F7C14C5253B}`. Version is root `pyproject.toml`; Git tags `v*.*.*` must match (`v` + version). Release assets are `Planets-Console-<version>-macos-arm64.dmg` and `Planets-Console-<version>-windows-x64-setup.exe`. `packages/api/api/console_release.py` is the one definition of the tag rule and the asset names. The **console data directory** is `~/Library/Application Support/Planets Console/` and `%LOCALAPPDATA%\Planets Console\`.

**Install-over** replaces the **console package** without touching that directory. **Listen-then-open** waits for `GET /health` on `127.0.0.1` (never `localhost`) then opens the default browser. A second activation reuses the **process host** and opens that URL again. Unsigned Gatekeeper / SmartScreen bypass is the v1 README path; Windows 11 Smart App Control with no **Run anyway** is unsupported. User-facing steps live on [User-facing v1 install and upgrade procedure](https://github.com/SteveDraper/Planets-Console/issues/430).

## In-app update (macOS)

The **console updater** can install a release without a visit to the download page. It downloads the published installer, checks its size and SHA-256 against the GitHub release, and hands it to a platform installer. On macOS:

1. **Workspace:** a hidden `.planets-console-update-*` folder beside the installed app, and so on the same volume. It is refused before the download when the app is on a read-only volume (the disk image, or a copy that macOS runs from a translocated path), when this user cannot replace the app, or when less than twice the app's size is free.
2. **Staging, while the app still runs:** mount the disk image, copy the app into the workspace, unmount, then check the signature, bundle identifier and version. All slow or doubtful work ends here.
3. **Restart:** the installed path must still hold this app, with the bundle identifier and the version that is running; if the app was moved or replaced meanwhile, the restart is refused and the console keeps running. A small waiting process starts, and then the normal Quit ([ADR 0027](0027-console-package-bundler-and-process-host.md)). After the server stops, the host exchanges the staged and installed apps with one `renamex_np(..., RENAME_SWAP)` call and exits. The waiting process sees its pipe close when the host exits, and opens the app at the installed path.
4. **Cleanup:** the old app stays in the workspace. The next launch lists this user's workspaces before it serves, and deletes them once `/health` passes.

The exchange is atomic: there is never a moment without an installed app, and a failed one changes nothing, so there is no roll-back code. The failure dialog then points to the download page, and the old version opens again. A new version that installs but does not start is not rolled back; the user installs by hand.

A throwaway, ad-hoc signed app proved this sequence on 2027-01-01 (macOS 27.3.1, admin account, downloaded with Chrome, installed in `/Applications`). No step of the update waited for a permission prompt, the new copy had no quarantine mark, and the Dock and LaunchServices followed the installed path. It did not show a refused **App Management** permission, a translocated copy or a non-admin account. A refusal can therefore not be detected early, so the failure dialog names that permission.

## In-app update (Windows)

The same updater, with a different installer. Setup, not the host, puts the new version in place, because Windows does not let a running program's `.exe` be replaced.

1. **Workspace:** `updates\update-*` in the console data directory. It is refused before the download when the app does not run from the folder that setup registered for this user, or when less than twice the app's size is free.
2. **Ready:** the checked download is the setup program itself. It is unpacked only after the restart has begun, when it cannot change the installed version until all files are copied ([ADR 0028](0028-console-package-ci-and-installer-wrappers.md)).
3. **Restart:** the normal Quit. After the server stops, the host writes a marker with the new version into the workspace, starts setup and exits. Setup gets no PyInstaller variables, `PATH` entries or DLL folder of the old app. It shows its progress without questions, waits up to 60 seconds for the `.exe` to be free, replaces it, and opens the app whether or not that worked.
4. **Report and cleanup:** the next launch compares the marker with its own version. A newer marker means that the install did not take effect, which also covers a setup that was blocked or killed. The console shows that failure first. The workspace is deleted once `/health` passes, the marker before the rest.

The host itself reports a setup that cannot be started, in its native failure dialog. Starting setup before the Quit was rejected: if the Quit then failed, setup would have to be stopped again.

## Considered options

- **Reverse-DNS of a domain we own** -- this repo has no product homepage domain; GitHub Releases is the v1 download site. Rejected `com.github.stevedraper.planets-console` only if a real domain appears later (do not change after first ship).
- **`http://localhost:<port>/`** -- can resolve to `::1` and miss the IPv4 bind. Rejected.
- **Uninstall then install** -- unnecessary with a stable Inno `AppId` / Finder replace; scares people about data. Rejected.
- **Tell users to disable Smart App Control** -- worse than calling that PC unsupported for unsigned v1. Rejected.
- **Rename the installed app aside, rename the new one in, and restore on failure** -- leaves a moment with no app installed, and needs roll-back code. Rejected.
- **Swap in a helper script after the app exits (macOS)** -- a failure would be invisible. Rejected. On Windows setup works after the exit, and the marker makes a failure visible.
- **Run from the DMG / Desktop shortcut** -- ejecting the image "loses" the app; 429 specified Start Menu, not Desktop. Rejected.

## Consequences

- Glossary: **console package** is the installed app, not the download; **install-over** and **listen-then-open** in [CONTEXT.md](../../CONTEXT.md). Do not rename bundle id, `AppUserModelID`, or Inno `AppId` after v1 ships.
- About dialog **Planets Analytic Console** and version `0.1` become **Planets Console** / pyproject (`0.1.0`).
- The app icon is the ringed planet in `assets/app-icon`. Mac, Windows and the browser tab all use it. The icon files are committed, so a release build needs no drawing tools.

See also: [ADR 0027](0027-console-package-bundler-and-process-host.md), [ADR 0028](0028-console-package-ci-and-installer-wrappers.md), map [v1 Mac and Windows console package](https://github.com/SteveDraper/Planets-Console/issues/423).
