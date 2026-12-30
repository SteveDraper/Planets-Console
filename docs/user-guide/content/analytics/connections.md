# Connections

**Map only.** Draws a line between every pair of planets that a ship can travel between in one turn at the chosen warp speed. Warp wells are taken into account, so a planet counts as reached if the ship ends its move inside the well.

![Connections at warp 9 across the whole map](../images/connections-map.webp)

- **Grey line**: reachable with a normal move.
- **Dashed yellow line**: reachable only by using a flare.

A flare is a waypoint set so that the way movement is rounded carries the ship slightly further than its normal range.

![A dashed yellow flare connection joining two groups of planets](../images/connections-flare.webp)

## Options

| Option | Effect |
|---|---|
| **Flares** | Show flare connections, hide them, or show only them. |
| **Depth** | How many moves a flare route may take, from 1 to 3. At least one of them is a flare. |
| **Warp** | Ship speed, 1 to 9. |
| **Gravitonic movement** | Doubles the range, for ships with gravitonic accelerators. |

With **Depth** at 2 or 3, a yellow line can take that many turns. Set it to 1 to see only what a single flare can reach. **Depth** has no effect on the grey lines.

The console remembers your **Flares** choice. The other options go back to their defaults when you reload the page.

## Limits

Connections looks at distance only. It does not consider fuel, minefields, ion storms or other hazards. Turn on [Stellar Cartography](stellar-cartography.md) and [Minefields](minefields.md) to see those on the same map.
