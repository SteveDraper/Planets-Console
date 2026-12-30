# Settings

Open **Settings...** from the three-dot menu. Select a heading to open that section.

![Settings with Display Options and Inference open](images/settings.webp)

## Display Options

- **Display players as**: player names, race names, or both.
- **Display sectors as**: game ids, sector names, or both. This changes how games are named in the header and the game list.

## Inference

These two settings belong to the game. They apply to every viewpoint of that game.

### Backfill earlier turns

Off by default.

Scores and Fleet build on the turn before. To explain turn 8 well, the console needs to know what each player had on turn 7, and so on back to the start.

- **Off**: the console may work without some of the earlier results. Rows affected are marked **Partial**.
- **On**: the console goes back and works out every earlier turn first. The first time can take several minutes in a long game. After that the results are saved.

Turn it on if you want to rely on [Scores](analytics/scores.md) or [Fleet](analytics/fleet.md).

### Search effort

How long the console keeps looking for ways to explain a player's score: **Fast**, **Balanced** (the default) or **Thorough**.

A higher level explains more rows. It does not make the first explanation in the list more likely to be right.

After you raise it, rows whose search was cut short are searched again. Lowering it keeps the results you have.

## Player Colors

![Settings with Player Colors open, showing one color for each player](images/settings-player-colors.webp)

**Color by** has two choices:

- **Per player**: each player has their own color. Select a swatch to change it, or **Reset** to go back.
- **Diplomacy family**: one color family for players on good terms with you, another for everyone else. **Minimum inbound status** sets how friendly a player must be towards you to count.

[Territory](analytics/territory.md) by player and [Minefields](analytics/minefields.md) by owner always use the per-player colors.
