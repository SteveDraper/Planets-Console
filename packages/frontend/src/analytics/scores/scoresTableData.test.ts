import { describe, expect, it } from 'vitest'
import { scoresPlayerNames } from './scoresPlayerNamesTestFixture'
import { parseScoresTableData, withPlayerColumn } from './scoresTableData'

const table = {
  analyticId: 'scores',
  columns: ['Planets', 'Military'],
  rows: [
    ['12', '9001'],
    ['7', '400'],
  ],
}

describe('withPlayerColumn', () => {
  it("puts each row's full player name first, by row player id", () => {
    const named = withPlayerColumn({ ...table, rowPlayerIds: [4, 9] }, scoresPlayerNames)
    expect(named.columns).toEqual(['Player (race)', 'Planets', 'Military'])
    expect(named.rows).toEqual([
      ['Bob (Fed)', '12', '9001'],
      ['Player 9', '7', '400'],
    ])
  })
})

describe('parseScoresTableData', () => {
  it('keeps the table and its row player ids', () => {
    const wire = { ...table, rowPlayerIds: [4, 9] }
    expect(parseScoresTableData(wire)).toEqual(wire)
  })

  it.each([
    ['missing', table],
    ['not numbers', { ...table, rowPlayerIds: [4, null] }],
  ])('rejects row player ids that are %s', (_case, wire) => {
    expect(() => parseScoresTableData(wire)).toThrow('Invalid scores table wire payload')
  })
})
