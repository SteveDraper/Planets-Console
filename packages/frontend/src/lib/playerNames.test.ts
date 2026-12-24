import { describe, expect, it } from 'vitest'
import type { PlayerIdentity } from './gameInfoShell'
import { perspectiveRow } from './perspectiveRowTestFixtures'
import { formatPlayerName, playerNamesFrom } from './playerNames'

function player(username: string | null, raceAdjective: string | null): PlayerIdentity {
  return { playerId: 4, username, raceName: null, raceAdjective }
}

describe('formatPlayerName', () => {
  it.each([
    ['username and race', player('Fred', 'Lizard'), 'Fred (Lizard)', 'Fred'],
    ['username only', player('Fred', null), 'Fred', 'Fred'],
    ['race only', player(null, 'Lizard'), 'Lizard', 'Lizard'],
    ['dead', player('dead', 'Lizard'), 'dead (Lizard)', 'dead (Lizard)'],
    ['open', player('open', 'Lizard'), 'open (Lizard)', 'open (Lizard)'],
    ['dead with no race', player('dead', null), 'dead', 'dead'],
    ['neither', player(null, null), 'Player 4', 'Player 4'],
  ])('%s', (_case, identity, full, short) => {
    expect(formatPlayerName(identity, 'full')).toBe(full)
    expect(formatPlayerName(identity, 'short')).toBe(short)
  })
})

// Core applies the same rule; `test_player_usernames.py` holds the same cases.
describe('which usernames are real names', () => {
  it.each([
    ['Fred', true],
    [' Fred ', true],
    ['Dead', true],
    ['deadeye', true],
    ['dead', false],
    [' dead ', false],
    ['open', false],
    ['', false],
    ['  ', false],
  ])('%j: %s', (username, isRealName) => {
    const roster = [perspectiveRow(1, null, { raceAdjective: 'Lizard' })]
    const short = playerNamesFrom(roster, 5, new Map([[1, username]])).short(1)
    expect(short === username.trim()).toBe(isRealName)
  })
})

describe('playerNamesFrom', () => {
  const roster = [
    perspectiveRow(1, 'Fred', { playerId: 8, raceAdjective: 'Lizard' }),
    perspectiveRow(2, 'dead', { playerId: 3, raceAdjective: 'Fed', eliminationTurn: 49 }),
  ]

  it('looks players up by host player id, not by perspective slot', () => {
    const names = playerNamesFrom(roster, null, null)
    expect(names.full(8)).toBe('Fred (Lizard)')
    expect(names.short(8)).toBe('Fred')
    expect(names.short(1)).toBe('Player 1')
  })

  it("uses the viewed turn's username", () => {
    const turnUsernames = new Map([[3, 'dougp314']])
    expect(playerNamesFrom(roster, 8, turnUsernames).short(3)).toBe('dougp314')
    expect(playerNamesFrom(roster, 49, turnUsernames).short(3)).toBe('dead (Fed)')
  })

  it('gives Player N for an id outside the roster, even when the turn names it', () => {
    const names = playerNamesFrom(roster, 8, new Map([[97, 'stranger']]))
    expect(names.full(97)).toBe('Player 97')
    expect(names.short(97)).toBe('Player 97')
  })
})
