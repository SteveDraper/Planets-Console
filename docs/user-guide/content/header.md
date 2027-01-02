# Header and menu

| Control | What it does |
|---|---|
| **Login** | Shows the planets.nu name in use. The round arrow opens the login window. |
| **Game** | Shows the current game. Select it to change game or add one. |
| **Turn** | Type a turn number, or use the arrows. |
| **Viewpoint** | The player whose information you are looking at. |
| **Tabular / Map** | Switches the main area between tables and the starmap. |
| **Scale** | Zooms the map. Off in Tabular view. |

## Turn

Press ++i++ to go back one turn and ++o++ to go forward, in either view.

You can go past the newest turn. The number is then marked **(future)**. The console does not simulate the game: it shows the newest turn it has. Only ion storms are moved ahead, along their current heading, and Fleet heading trails are hidden.

## Viewpoint

Everything the console shows is limited to what the chosen player could see.

- In a game that is still running, you can only use your own viewpoint.
- In a finished game, you can look through any player's eyes.

Names you cannot choose are greyed out.

## Menu

![The three-dot menu, open](images/menu.webp)

- **About**: the version you are running, and credits.
- **Check for updates...**: asks GitHub whether a newer version is out, and shows its version, release date and download size. See [Updating](#updating). Only the installed app has this item, so it is not in the picture.
- **Diagnostics**: technical detail for reporting a problem.
- **Load all turns**: downloads every turn of the current game.
- **Settings...**: see [Settings](settings.md).

## Updating

The console can install a newer version itself:

1. Choose **Check for updates...** in the menu, then **Download and install**. You can close the window while it downloads, or press **Cancel** to stop.
2. When the new version is ready, choose **Restart now**. To go on working first, choose **Later**; the menu item then reads **Restart to update...**. If you quit without restarting from there, the update is not installed.
3. The new version opens in a new browser tab. You can close the old one. Your games and saved logins are kept.

On Windows, a small setup window shows the progress after the restart.

If an update does not work, the version you had stays installed:

- **On Windows, the setup program did not finish**: the update window opens by itself and says so. Close every copy of Planets Console, then choose **Try again**.
- **On Windows, this copy was not installed by its setup program**: [download the new version and install it](https://github.com/SteveDraper/Planets-Console#update).
- **The app is on a disk image**: move Planets Console to your Applications folder and open it from there.
- **macOS does not allow the change**: turn on Planets Console under **System Settings > Privacy & Security > App Management**, then update again.

If a new version is installed but does not start, [download it and install it by hand](https://github.com/SteveDraper/Planets-Console#update).
