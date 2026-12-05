import { describe, expect, it } from 'vitest'
import { foldAvailableEnabledAnalyticIds } from '../shellAnalyticRegistry'
import { MINEFIELDS_ANALYTIC_ID } from '../mapAnalyticIds'
import {
  INACTIVE_REASON_NO_MINEFIELDS,
  MINEFIELDS_INACTIVE_HINT,
  minefieldsInactiveHint,
  minefieldsInactiveReasonFromGameSettings,
} from './minefieldsAvailability'
import { gameSettingsFixture } from '../../lib/gameInfoTestFixtures'
import { gameInfoShellContextFixture } from '../../lib/gameInfoShellContextTestFixtures'

describe('minefieldsInactiveReasonFromGameSettings', () => {
  it('returns null when minefields exist', () => {
    expect(minefieldsInactiveReasonFromGameSettings(gameSettingsFixture())).toBeNull()
  })

  it('detects nominefields', () => {
    expect(
      minefieldsInactiveReasonFromGameSettings(gameSettingsFixture({ nominefields: true }))
    ).toBe(INACTIVE_REASON_NO_MINEFIELDS)
  })
})

describe('minefieldsInactiveHint', () => {
  it('uses the locked product copy', () => {
    expect(minefieldsInactiveHint(INACTIVE_REASON_NO_MINEFIELDS)).toBe(MINEFIELDS_INACTIVE_HINT)
  })
})

describe('foldAvailableEnabledAnalyticIds (minefields availability)', () => {
  it('keeps minefields when available', () => {
    expect(
      foldAvailableEnabledAnalyticIds(['scores', MINEFIELDS_ANALYTIC_ID], gameInfoShellContextFixture({
        hostTurn: 1,
      }))
    ).toEqual(['scores', MINEFIELDS_ANALYTIC_ID])
  })

  it('drops minefields from effective enabled ids when nominefields', () => {
    expect(
      foldAvailableEnabledAnalyticIds(['scores', MINEFIELDS_ANALYTIC_ID], gameInfoShellContextFixture({
        hostTurn: 1,
        minefieldsInactiveReason: INACTIVE_REASON_NO_MINEFIELDS,
      }))
    ).toEqual(['scores'])
  })
})
