import { describe, expect, it } from 'vitest'
import type { DepartureReceiver } from '../../api/inferenceStreamEventSchema'
import { departureOutcomeSuffix } from './departureReceivers'
import { scoresPlayerNames } from './scoresPlayerNamesTestFixture'

const receivers: DepartureReceiver[] = [
  { shipClass: 'freighter', playerId: 4, maxCount: 1 },
  { shipClass: 'warship', playerId: 3, maxCount: 2 },
  { shipClass: 'warship', playerId: 5, maxCount: 1, sharedTotal: 1 },
  { shipClass: 'freighter', playerId: 5, maxCount: 1, sharedTotal: 1 },
]

describe('departureOutcomeSuffix', () => {
  it('offers loss first, then each receiver of the class with its limit', () => {
    expect(departureOutcomeSuffix('warship', receivers, scoresPlayerNames)).toBe(
      ': lost, or to Fred (≤2) / dead (Bird Man) (≤1) (≤1 across both classes)'
    )
    expect(departureOutcomeSuffix('freighter', receivers.slice(0, 1), scoresPlayerNames)).toBe(
      ': lost, or to Bob (≤1)'
    )
  })

  it('adds nothing without a receiver of the class or for a line that is no departure', () => {
    expect(departureOutcomeSuffix('warship', receivers.slice(0, 1), scoresPlayerNames)).toBe('')
    expect(departureOutcomeSuffix('warship', undefined, scoresPlayerNames)).toBe('')
    expect(departureOutcomeSuffix(null, receivers, scoresPlayerNames)).toBe('')
  })
})
