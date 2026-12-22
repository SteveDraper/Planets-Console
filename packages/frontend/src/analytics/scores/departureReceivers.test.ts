import { describe, expect, it } from 'vitest'
import type { DepartureReceiver } from '../../api/inferenceStreamEventSchema'
import { departureOutcomeSuffix } from './departureReceivers'

const receivers: DepartureReceiver[] = [
  { shipClass: 'freighter', playerId: 4, maxCount: 1 },
  { shipClass: 'warship', playerId: 3, maxCount: 2 },
  { shipClass: 'warship', playerId: 5, maxCount: 1, sharedTotal: 1 },
  { shipClass: 'freighter', playerId: 5, maxCount: 1, sharedTotal: 1 },
]

describe('departureOutcomeSuffix', () => {
  it('offers loss first, then each receiver of the class with its limit', () => {
    expect(departureOutcomeSuffix('warship', receivers)).toBe(
      ': lost, or to player 3 (≤2) / player 5 (≤1) (≤1 across both classes)'
    )
    expect(departureOutcomeSuffix('freighter', receivers.slice(0, 1))).toBe(
      ': lost, or to player 4 (≤1)'
    )
  })

  it('adds nothing without a receiver of the class or for a line that is no departure', () => {
    expect(departureOutcomeSuffix('warship', receivers.slice(0, 1))).toBe('')
    expect(departureOutcomeSuffix('warship', undefined)).toBe('')
    expect(departureOutcomeSuffix(null, receivers)).toBe('')
  })
})
