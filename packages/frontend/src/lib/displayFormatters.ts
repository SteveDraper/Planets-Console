import type { PlayerListLabelMode, SectorListLabelMode } from '../stores/displayPreferences'
import { SPECTATOR_VIEWPOINT_NAME, type PlayerIdentity } from './gameInfoShell'
import { formatPlayerName } from './playerNames'

/** Label of one player in a player list; a null player is the spectator. */
export function formatViewpointRowLabel(
  mode: PlayerListLabelMode,
  player: PlayerIdentity | null
): string {
  if (player == null) {
    return SPECTATOR_VIEWPOINT_NAME
  }
  switch (mode) {
    case 'player_names_only':
      return formatPlayerName(player, 'short')
    case 'race_names_only':
      return player.raceName ?? '—'
    case 'player_and_race_names':
      return formatPlayerName(player, 'full')
    default: {
      const _exhaustive: never = mode
      return _exhaustive
    }
  }
}

export function formatStoredGameRowLabel(
  mode: SectorListLabelMode,
  gameId: string,
  sectorName: string | null | undefined
): string {
  const name = sectorName?.trim() || null
  switch (mode) {
    case 'sector_ids_only':
      return gameId
    case 'sector_names_only':
      return name ?? gameId
    case 'both_ids_and_names':
      return name ? `${name} (${gameId})` : gameId
    default: {
      const _exhaustive: never = mode
      return _exhaustive
    }
  }
}

export function formatMegabytes(bytes: number): string {
  return (bytes / 1_000_000).toLocaleString(undefined, {
    style: 'unit',
    unit: 'megabyte',
    maximumFractionDigits: 0,
  })
}
