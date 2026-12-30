# Scores

**Table only.** The scoreboard for the turn, with the change since the turn before. If you ask for it, the console also works out what each player probably did to cause that change.

![The Scores table on turn 8, with build inference for each player](../images/scores-table.webp)

The numbers in brackets are the change since the previous turn.

## Build inference

Open the options and tick **Include build inference**. For each opponent, the console looks for combinations of ship builds, torpedoes, fighters, defense posts and similar actions that add up to the change in their military score and ship counts.

!!! warning "These are candidates, not answers"
    Many different combinations can give the same score. The top of the list is the most plausible one, not a confirmed one. As a check, we compared turn 8 of the example game with what opponents really built. The right hull was first in the list for 3 of the 6 new warships, and somewhere in the list for all 6.

### Reading the column

| Symbol | Meaning |
|---|---|
| Green number | How many exact explanations were found. The most that are kept is 20. |
| Blue number | How many probable builds were found. They leave part of the score change unexplained, which often points to minefields. |
| Dashed border with a moving dot | Still searching. More may be found. |
| Violet hexagon and number | No build found. The number is the score change left over, which looks like minefields. |
| Amber circle and number | Some of the change is left over with no clear cause. |
| Teal diamond | Ships left or arrived and the console cannot tell which, so it does not list builds. |
| Red cross | No explanation found. |
| Grey octagon | The search was stopped. |
| Dash | Not worked out. This is the row for your own viewpoint, or for a dead player. |

Select a symbol to see the detail.

![Two explanations of the Crystalline score change, each with a Diamond Flame Class Battleship](../images/scores-detail.webp)

Each solution lists the actions, what each adds to the military score, and the total compared with the real change. The two can differ by a point.

**Plausibility** ranks the solutions. Higher is better. It is not a percentage. Look for what the solutions have in common: here both agree on the hull, and differ only on defense posts and torpedoes.

On turn 7 one player could not be explained at all:

![The Scores table on turn 7, with a red cross for the Crystalline player](../images/scores-no-exact.webp)

### Later in the game

Once players fight, trade ships and lay mines, a score change has many more possible causes. Expect fewer green numbers.

![The Scores table on turn 24, with exact, probable, leftover and unknown results](../images/scores-late.webp)

### Partial results

**Partial** means the turn before was missing or not final when the row was worked out. This is turn 24 again, before its earlier turns had been filled in:

![The Scores table on turn 24 with every inferred row marked Partial](../images/scores-partial.webp)

Turn on [Backfill earlier turns](../settings.md#backfill-earlier-turns) to fill them in. Two other labels can appear for a while: **Turn load** while the turn is being loaded, and **Provisional** while earlier work is still running.

### Controls

- **Pause** (in the column heading) stops all searches on this turn. Select it again to continue.
- **Recompute** (the round arrow) discards the results for this turn and starts again.
- **Buildable hull catalog** (the filter button on each row) sets which hulls that player can build.

![The Buildable hull catalog for the Crystalline player](../images/scores-hull-catalog.webp)

Tick or clear hulls to match what you know, for example campaign hulls a player does or does not have. A hull shown in amber differs from the default. **Save** applies the change, and **Reset to defaults** undoes it.

## Limits

- In a Stealth Mode game military scores are hidden, so build inference is not available.
- Your own row is never worked out, because you already know what you built.
