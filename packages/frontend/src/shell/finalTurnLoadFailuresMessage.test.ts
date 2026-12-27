import { describe, it, expect } from 'vitest'
import { formatFinalTurnLoadFailuresMessage } from './finalTurnLoadFailuresMessage'
import { perspectiveRow } from '../lib/perspectiveRowTestFixtures'

const perspectives = [
  perspectiveRow(1, 'Alice', { playerId: 11, raceAdjective: 'Fed' }),
  perspectiveRow(2, 'Bob', { playerId: 1, raceAdjective: 'Lizard' }),
  perspectiveRow(3, 'Carol', { playerId: 2 }),
]

describe('formatFinalTurnLoadFailuresMessage', () => {
  it('gives the full name of a single failed player', () => {
    expect(formatFinalTurnLoadFailuresMessage([2], perspectives)).toBe(
      'Load-all finished but the final turn could not be fetched for Bob (Lizard). Retry Load all turns or change turn to load the latest turn manually.'
    )
  })

  it('lists multiple failed perspectives', () => {
    expect(formatFinalTurnLoadFailuresMessage([1, 3], perspectives)).toBe(
      'Load-all finished but the final turn could not be fetched for Alice (Fed) and Carol. Retry Load all turns or change turn to load the latest turn manually.'
    )
  })

  it('labels the spectator slot', () => {
    expect(formatFinalTurnLoadFailuresMessage([0], perspectives)).toContain(
      'could not be fetched for <Spectator>. '
    )
  })

  it('falls back to perspective slot when player name is unknown', () => {
    expect(formatFinalTurnLoadFailuresMessage([9], perspectives)).toBe(
      'Load-all finished but the final turn could not be fetched for perspective 9. Retry Load all turns or change turn to load the latest turn manually.'
    )
  })
})
