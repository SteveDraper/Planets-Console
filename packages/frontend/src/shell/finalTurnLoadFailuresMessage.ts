import {
  playerIdForPerspectiveOrdinal,
  PSEUDO_VIEWPOINT_PERSPECTIVE,
  SPECTATOR_VIEWPOINT_NAME,
  type PerspectiveRow,
} from '../lib/gameInfoShell'
import { playerNamesFrom, type PlayerNames } from '../lib/playerNames'

function formatPerspectiveFailureLabel(
  ordinal: number,
  perspectives: PerspectiveRow[],
  playerNames: PlayerNames
): string {
  if (ordinal === PSEUDO_VIEWPOINT_PERSPECTIVE) {
    return SPECTATOR_VIEWPOINT_NAME
  }
  const playerId = playerIdForPerspectiveOrdinal(perspectives, ordinal)
  return playerId == null ? `perspective ${ordinal}` : playerNames.full(playerId)
}

function joinLabels(labels: string[]): string {
  if (labels.length === 1) {
    return labels[0]
  }
  if (labels.length === 2) {
    return `${labels[0]} and ${labels[1]}`
  }
  return `${labels.slice(0, -1).join(', ')}, and ${labels[labels.length - 1]}`
}

/** User-visible shell message when load-all completes with final turn fetch gaps. */
export function formatFinalTurnLoadFailuresMessage(
  failures: number[],
  perspectives: PerspectiveRow[]
): string {
  const playerNames = playerNamesFrom(perspectives, null, null)
  const labels = failures.map((ordinal) =>
    formatPerspectiveFailureLabel(ordinal, perspectives, playerNames)
  )
  const joined = joinLabels(labels)
  return (
    `Load-all finished but the final turn could not be fetched for ${joined}. ` +
    'Retry Load all turns or change turn to load the latest turn manually.'
  )
}
