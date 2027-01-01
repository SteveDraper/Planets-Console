import { describe, expect, it } from 'vitest'
import { BffHttpError } from '../../api/bff'
import { visibilityHistoryErrorText } from './visibilityHistoryErrorText'

const LABEL = 'GET /bff/analytics/visibility-history/map'

// The Core texts are pinned by test_visibility_history.py.
describe('visibilityHistoryErrorText', () => {
  it.each([
    [
      422,
      'cannot plan compute DAG: turn 3 is not stored (sign in to auto-fetch missing turns for the evidence chain)',
      ' Turn 3 is not stored. Sign in to fetch it from Planets.nu.',
    ],
    [
      422,
      'cannot plan compute DAG: turn 12 is not stored (evidence chain requires contiguous turns)',
      ' Turn 12 is not stored.',
    ],
    [
      422,
      'cannot plan compute DAG: could not load turn 3 from Planets.nu (required for the evidence chain; auto-fetched turns 1,2 before failure)',
      ' Turn 3 could not be loaded from Planets.nu.',
    ],
    [422, 'cannot plan compute DAG: turn unavailable (turn_not_stored)', ''],
    [500, 'Internal server error', ''],
    [500, 'This result could not be worked out.', ' This result could not be worked out.'],
  ])('%s %s', (status, detail, reason) => {
    expect(visibilityHistoryErrorText(new BffHttpError(status, detail, LABEL))).toBe(
      `Cumulative area could not be calculated.${reason}`
    )
  })
})
