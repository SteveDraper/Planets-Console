import type { DepartureReceiver } from '../../api/inferenceStreamEventSchema'
import type { PlayerNames } from '../../lib/playerNames'

function receiverLabel(receiver: DepartureReceiver, playerNames: PlayerNames): string {
  const label = `${playerNames.short(receiver.playerId)} (≤${receiver.maxCount})`
  return receiver.sharedTotal == null
    ? label
    : `${label} (≤${receiver.sharedTotal} across both classes)`
}

/**
 * Where a departure of ``shipClass`` may have gone, to append to its label.
 *
 * Empty for a line that is no departure (``null``), and when no receiver is known: the
 * receiver list is not exhaustive, so its absence does not mean the ship was lost.
 */
export function departureOutcomeSuffix(
  shipClass: DepartureReceiver['shipClass'] | null,
  receivers: DepartureReceiver[] | undefined,
  playerNames: PlayerNames
): string {
  const labels = (receivers ?? [])
    .filter((receiver) => receiver.shipClass === shipClass)
    .map((receiver) => receiverLabel(receiver, playerNames))
  return labels.length > 0 ? `: lost, or to ${labels.join(' / ')}` : ''
}
