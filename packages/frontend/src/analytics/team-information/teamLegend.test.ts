import { describe, expect, it } from 'vitest'
import { perspectiveRow } from '../../lib/perspectiveRowTestFixtures'
import { playerNamesFrom } from '../../lib/playerNames'
import {
  teamInformationLegendHoverTitle,
  teamInformationLegendRows,
  teamInformationLegendText,
} from './teamLegend'
import type { TeamInformationTeam } from './wireSchema'

const teams: TeamInformationTeam[] = [
  { leagueTeamId: 4, fillColor: '#38bdf8', fillPattern: 'solid', playerIds: [2, 7] },
  { leagueTeamId: 9, fillColor: '#f472b6', fillPattern: 'forward', playerIds: [3] },
]

const playerNames = playerNamesFrom(
  [
    perspectiveRow(1, 'alice', { playerId: 2 }),
    perspectiveRow(2, 'dead', { playerId: 7, raceAdjective: 'Lizard' }),
    perspectiveRow(3, 'carol', { playerId: 3 }),
  ],
  null,
  null
)

describe('teamInformationLegendRows', () => {
  it('uses the directory name as legend text and keeps member names', () => {
    const rows = teamInformationLegendRows(
      teams,
      playerNames,
      new Map([
        [4, 'Alpha'],
        [9, 'Beta'],
      ])
    )
    expect(rows).toEqual([
      {
        leagueTeamId: 4,
        fillColor: '#38bdf8',
        fillPattern: 'solid',
        name: 'Alpha',
        memberNames: ['alice', 'dead (Lizard)'],
      },
      {
        leagueTeamId: 9,
        fillColor: '#f472b6',
        fillPattern: 'forward',
        name: 'Beta',
        memberNames: ['carol'],
      },
    ])
    expect(rows.map((row) => teamInformationLegendText(row))).toEqual(['Alpha', 'Beta'])
  })

  it('uses the numeric id when the directory name is null or blank', () => {
    const rows = teamInformationLegendRows(
      teams,
      playerNames,
      new Map<number, string | null>([
        [4, null],
        [9, '  '],
      ])
    )
    expect(rows[0]?.name).toBeNull()
    expect(rows[1]?.name).toBeNull()
    expect(teamInformationLegendText(rows[0]!)).toBe('4')
    expect(teamInformationLegendText(rows[1]!)).toBe('9')
    expect(rows[0]?.memberNames).toEqual(['alice', 'dead (Lizard)'])
    expect(teamInformationLegendHoverTitle(rows[0]!.memberNames)).toBe('alice, dead (Lizard)')
    expect(teamInformationLegendHoverTitle([])).toBeUndefined()
  })

  it('gives Player N for members missing from the roster', () => {
    const rows = teamInformationLegendRows(teams, playerNamesFrom([], null, null), new Map())
    expect(rows[0]?.memberNames).toEqual(['Player 2', 'Player 7'])
  })
})
