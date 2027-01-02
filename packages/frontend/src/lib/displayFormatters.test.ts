import { describe, it, expect } from 'vitest'
import {
  formatMegabytes,
  formatStoredGameRowLabel,
  formatViewpointRowLabel,
} from './displayFormatters'
import { perspectiveRow } from './perspectiveRowTestFixtures'

describe('formatViewpointRowLabel', () => {
  const alice = perspectiveRow(1, 'alice', {
    raceName: 'The Solar Federation',
    raceAdjective: 'Fed',
  })

  it('shows the short name in player_names_only mode', () => {
    expect(formatViewpointRowLabel('player_names_only', alice)).toBe('alice')
  })

  it('shows the full race name, or a placeholder without one, in race_names_only mode', () => {
    expect(formatViewpointRowLabel('race_names_only', alice)).toBe('The Solar Federation')
    expect(formatViewpointRowLabel('race_names_only', perspectiveRow(1, 'alice'))).toBe('—')
  })

  it('shows the full name in player_and_race_names mode', () => {
    expect(formatViewpointRowLabel('player_and_race_names', alice)).toBe('alice (Fed)')
  })

  it.each(['player_names_only', 'race_names_only', 'player_and_race_names'] as const)(
    'labels a null player as the spectator in %s mode',
    (mode) => {
      expect(formatViewpointRowLabel(mode, null)).toBe('<Spectator>')
    }
  )
})

describe('formatStoredGameRowLabel', () => {
  it('formats ids, names, and combined labels', () => {
    expect(formatStoredGameRowLabel('sector_ids_only', '628580', 'Serada')).toBe('628580')
    expect(formatStoredGameRowLabel('sector_names_only', '628580', 'Serada')).toBe('Serada')
    expect(formatStoredGameRowLabel('sector_names_only', '628580', undefined)).toBe('628580')
    expect(formatStoredGameRowLabel('both_ids_and_names', '628580', 'Serada')).toBe(
      'Serada (628580)'
    )
    expect(formatStoredGameRowLabel('both_ids_and_names', '628580', null)).toBe('628580')
  })
})

describe('formatMegabytes', () => {
  it('rounds to whole megabytes of a million bytes', () => {
    expect(formatMegabytes(85_300_000)).toMatch(/^85\D+$/)
    expect(formatMegabytes(0)).toMatch(/^0\D+$/)
  })
})
