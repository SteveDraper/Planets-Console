import { describe, expect, it } from 'vitest'
import { BffHttpError } from '../../api/bff'
import { visibilityHistoryErrorText } from './visibilityHistoryErrorText'

const LABEL = 'GET /bff/analytics/visibility-history/map'

describe('visibilityHistoryErrorText', () => {
  it('shows the server text after the failure', () => {
    const detail = 'Turn 3 is not stored. Log in to Planets.nu to load it.'

    expect(visibilityHistoryErrorText(new BffHttpError(422, detail, LABEL))).toBe(
      `Cumulative area could not be calculated. ${detail}`
    )
  })

  it.each(['Internal server error', ''])('leaves out the generic server text %j', (detail) => {
    expect(visibilityHistoryErrorText(new BffHttpError(500, detail, LABEL))).toBe(
      'Cumulative area could not be calculated.'
    )
  })
})
