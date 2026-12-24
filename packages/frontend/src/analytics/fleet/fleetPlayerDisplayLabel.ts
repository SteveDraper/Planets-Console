import type { PlayerIdentity } from '../../lib/gameInfoShell'
import { formatPlayerName } from '../../lib/playerNames'
import type { FleetPlayerStreamSlice } from './fleetTablePlayerStreamState'
import { fleetPlayerFromStreamSlice } from './fleetTablePlayerStreamState'

export function fleetPlayerDisplayLabel(
  player: PlayerIdentity,
  racePlayerLabels: Map<number, string>,
  streamSlice: FleetPlayerStreamSlice | undefined
): string {
  const fromScores = racePlayerLabels.get(player.playerId)
  if (fromScores != null) {
    return fromScores
  }
  const merged = fleetPlayerFromStreamSlice(streamSlice, player.username ?? '')
  return formatPlayerName({ ...player, username: merged.playerName || null }, 'full')
}
