import { BffHttpError, isGenericServerErrorMessage } from '../../api/bff'
import { errorDetailFromUnknown } from '../../lib/queryRetry'

const FAILURE = 'Cumulative area could not be calculated.'

/** Core's prefix for a chain of turns it cannot complete. The rest is not for players. */
const INCOMPLETE_CHAIN_PREFIX = 'cannot plan compute DAG: '

const MISSING_TURN_TEXTS: readonly { pattern: RegExp; text: (turn: string) => string }[] = [
  {
    pattern: /^turn (\d+) is not stored \(sign in/,
    text: (turn) => `Turn ${turn} is not stored. Sign in to fetch it from Planets.nu.`,
  },
  {
    pattern: /^turn (\d+) is not stored/,
    text: (turn) => `Turn ${turn} is not stored.`,
  },
  {
    pattern: /^could not load turn (\d+) from Planets\.nu/,
    text: (turn) => `Turn ${turn} could not be loaded from Planets.nu.`,
  },
]

function failureReason(error: unknown): string | null {
  if (error instanceof BffHttpError && isGenericServerErrorMessage(error.detail)) return null
  const detail = errorDetailFromUnknown(error)
  if (!detail.startsWith(INCOMPLETE_CHAIN_PREFIX)) return detail
  const chainDetail = detail.slice(INCOMPLETE_CHAIN_PREFIX.length)
  for (const { pattern, text } of MISSING_TURN_TEXTS) {
    const turn = pattern.exec(chainDetail)?.[1]
    if (turn != null) return text(turn)
  }
  return null
}

/** What the player reads when the cumulative area cannot be shown. */
export function visibilityHistoryErrorText(error: unknown): string {
  const reason = failureReason(error)
  return reason == null ? FAILURE : `${FAILURE} ${reason}`
}
