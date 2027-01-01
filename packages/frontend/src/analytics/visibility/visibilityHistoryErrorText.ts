import { BffHttpError, isGenericServerErrorMessage } from '../../api/bff'
import { errorDetailFromUnknown } from '../../lib/queryRetry'

const FAILURE = 'Cumulative area could not be calculated.'

/** What the player reads when the cumulative area cannot be shown. */
export function visibilityHistoryErrorText(error: unknown): string {
  if (error instanceof BffHttpError && isGenericServerErrorMessage(error.detail)) return FAILURE
  return `${FAILURE} ${errorDetailFromUnknown(error)}`
}
