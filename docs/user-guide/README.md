# User guide source

The guide players read at <https://stevedraper.github.io/Planets-Console/>.

| Path | Contents |
|---|---|
| `content/` | The pages, in Markdown |
| `content/images/` | Screenshots. Generated, but committed, because CI has no planets.nu login to recreate them |
| `shots.yml` | How each screenshot is made: turn, analytics, options, zoom and crop |
| `mkdocs.yml` | Site settings and menu |

## Commands

| Command | Result |
|---|---|
| `make user_guide_serve` | Live preview at <http://127.0.0.1:8010/Planets-Console/> |
| `make user_guide` | Builds the site into `build/user-guide` |
| `make check_user_guide` | Fails on broken links, analytics without a page, or images out of step with `shots.yml`. Runs in CI |
| `make user_guide_images PLANETS_GUIDE_LOGIN=<name>` | Recaptures every image. Add `SHOT="fleet-map fleet-table"` for some of them |
| `make publish_user_guide` | Checks, builds, and pushes the site to the `gh-pages` branch. Never recaptures |

## Capturing images

Start Planets Console with a saved planets.nu login that can open the game in `shots.yml`, and have Google Chrome installed. The capture uses its own empty browser profile, and never handles a password.

It changes the game's **Backfill earlier turns** setting where a shot needs it, and puts it back afterwards. Shots with `backfill: false` show results with earlier turns missing, so clear the game's Fleet and Scores results first (`scripts/clear_analytic_persistence.py`, with the app closed) and capture those shots before the others.

## Publishing

The site is served by GitHub Pages from the `gh-pages` branch. A repository admin turns this on once, after the first `make publish_user_guide`: **Settings > Pages > Deploy from a branch > `gh-pages`, `/ (root)`**.
