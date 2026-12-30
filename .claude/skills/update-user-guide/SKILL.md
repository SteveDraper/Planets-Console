---
name: update-user-guide
description: >-
  Update the player-facing user guide in docs/user-guide (pages and screenshots) after the console
  changes. Apply when asked to update, refresh, or extend the user guide, document a feature for
  players, or recapture guide images.
argument-hint: "[feature or change to document]"
---

# Update the user guide

Update the user guide in `docs/user-guide/` for: $ARGUMENTS

If that is blank, find user-visible changes since the last commit that touched `docs/user-guide/`.

`docs/user-guide/README.md` describes the layout, commands, and how to capture images.

1. **Find what is affected.** Compare the analytic catalog, sidebar options, header, and settings with the guide. List the pages and images that need work, then stop for confirmation.
2. **Edit only those pages.** Write for planets.nu players: what it shows, how to read it, its options, and its limits. Leave out implementation detail. Check every statement against the current code or the running app, not against the old text.
3. **Check the running app.** Its version (menu > About) must include the change. If it does not, stop and say so.
4. **Recapture only the affected images.** Update `shots.yml`, then run `make user_guide_images` with `SHOT` set. Use game 683364 and the turns already in `shots.yml`. Ask before using another game or adding a turn. Before clearing stored results, back up the game's data folder, and keep the homeworld locator's data because it holds the user's own assertions.
5. **Look at every new image.** It must have finished loading, match its caption, show no errors, and hold nothing private.
6. **Check and preview.** Run `make check_user_guide`, then `make user_guide_serve` and give the address. Do not commit or publish until told to.
