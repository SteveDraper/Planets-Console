import { describe, expect, it } from 'vitest'
import { perspectiveRow } from '../../lib/perspectiveRowTestFixtures'
import {
  defaultFleetPlayerVisible,
  orderFleetSidebarPlayers,
  resolveFleetPlayerVisible,
  visibleFleetPlayerIds,
} from './fleetPlayerVisibilityPolicy'

const players = [
  perspectiveRow(1, 'Alice', { playerId: 8 }),
  perspectiveRow(2, 'Bob', { playerId: 9 }),
  perspectiveRow(3, 'Carol', { playerId: 10 }),
]

describe('fleetPlayerVisibilityPolicy', () => {
  it('defaults to all players visible', () => {
    expect(defaultFleetPlayerVisible(8, 8)).toBe(true)
    expect(defaultFleetPlayerVisible(9, 8)).toBe(true)
    expect(defaultFleetPlayerVisible(8, null)).toBe(true)
  })

  it('uses persisted overrides when present', () => {
    expect(resolveFleetPlayerVisible(9, 8, { '9': false })).toBe(false)
    expect(resolveFleetPlayerVisible(8, 8, { '8': false })).toBe(false)
    expect(resolveFleetPlayerVisible(10, 8, {})).toBe(true)
  })

  it('orders viewpoint player first in the sidebar', () => {
    expect(orderFleetSidebarPlayers(players, 9).map((player) => player.username)).toEqual([
      'Bob',
      'Alice',
      'Carol',
    ])
  })

  it('returns visible fleet player ids from defaults and overrides', () => {
    expect(visibleFleetPlayerIds(players, 8, {})).toEqual([8, 9, 10])
    expect(visibleFleetPlayerIds(players, 8, { '8': false, '10': false })).toEqual([9])
  })
})
