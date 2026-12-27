import type { ScoresInferenceSolutionAction } from '../../api/bff'
import { counterpartyTransfer } from './inferenceActionFamily'

/**
 * An action as the user reads it. An action that names another player is worded from its id and
 * `counterpartyPlayerId`, because a stored label can hold the other player's number.
 */
export function solutionActionLabel(
  action: ScoresInferenceSolutionAction,
  playerName: (playerId: number) => string
): string {
  const transfer = counterpartyTransfer(action.actionId)
  if (action.counterpartyPlayerId == null || transfer == null) {
    return action.label
  }
  const otherPlayer = playerName(action.counterpartyPlayerId)
  switch (transfer.kind) {
    case 'same_class_swap':
      return `Possible ${transfer.shipClass} swap with ${otherPlayer}`
    case 'trade':
      return `Trade ${transfer.shipClass} with ${otherPlayer}`
    case 'acquired':
      return `Acquired ${transfer.shipClass} from ${otherPlayer}`
  }
}
