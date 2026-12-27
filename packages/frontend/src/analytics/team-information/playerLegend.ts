import type { TeamInformationPlayer } from './wireSchema'
import { playerTerritoryFillColor } from './playerTerritoryColor'
import type { PlayerColorPaintSnapshot } from '../../lib/playerColor'
import type { PlayerNames } from '../../lib/playerNames'

export type PlayerTerritoryLegendRow = {
  playerId: number
  fillColor: string
  name: string
}

/**
 * One row per player who owns at least one planet.
 * Swatch color is the per-player palette, applied here so a settings change
 * updates the legend without a refetch.
 */
export function playerTerritoryLegendRows(
  players: readonly TeamInformationPlayer[],
  playerNames: PlayerNames,
  snapshot: PlayerColorPaintSnapshot
): PlayerTerritoryLegendRow[] {
  return players.map(({ playerId }) => ({
    playerId,
    fillColor: playerTerritoryFillColor(playerId, snapshot),
    name: playerNames.short(playerId),
  }))
}
