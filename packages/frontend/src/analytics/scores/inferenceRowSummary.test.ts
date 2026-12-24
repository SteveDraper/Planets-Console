import { describe, expect, it } from 'vitest'
import type { ScoresInferenceRowDetail, ScoresInferenceSolution } from '../../api/bff'
import { inferenceRowSummary } from './inferenceRowSummary'
import { scoresPlayerNames } from './scoresPlayerNamesTestFixture'

const empty: ScoresInferenceSolution = { objectiveValue: 1, actions: [] }
const defense = { actionId: 'planet_defense_posts_added_total', label: 'Defense post', count: 3 }
const freighter = { comboId: 'combo_freighter', label: 'Freighter', count: 1 }

function summaryOf(
  solutions: ScoresInferenceSolution[],
  overrides: Partial<ScoresInferenceRowDetail> = {}
): string {
  return inferenceRowSummary(
    {
      displayStatus: 'success',
      status: 'exact',
      summary: 'Core summary',
      solutionCount: solutions.length,
      isComplete: true,
      solutions,
      diagnostics: {},
      ...overrides,
    },
    scoresPlayerNames
  )
}

describe('inferenceRowSummary', () => {
  it('lists actions, then ship builds, with a multiplier above one', () => {
    expect(summaryOf([{ ...empty, shipBuilds: [freighter], actions: [defense] }])).toBe(
      'Best: 3x Defense post; Freighter'
    )
    expect(summaryOf([{ ...empty, shipBuilds: [{ ...freighter, count: 2 }] }])).toBe(
      'Best: 2x Freighter'
    )
  })

  it('names the other player in the short form', () => {
    const swap = {
      actionId: 'trade:warship:with:3:swap:40',
      label: 'Possible warship swap with player 3',
      count: 1,
      counterpartyPlayerId: 3,
    }
    expect(summaryOf([{ ...empty, actions: [swap] }])).toBe(
      'Best: Possible warship swap with Fred'
    )
  })

  it('says so when the best solution is empty', () => {
    expect(summaryOf([empty])).toBe('Best: no actions')
  })

  it('counts the alternatives', () => {
    expect(summaryOf([empty, empty])).toBe('Best: no actions; 1 alternative')
    expect(summaryOf([empty, empty, empty])).toBe('Best: no actions; 2 alternatives')
  })

  it('describes the best solution of a time-limited row', () => {
    expect(summaryOf([empty], { status: 'time_limited' })).toBe('Best: no actions')
  })

  it.each<[string, ScoresInferenceSolution[], Partial<ScoresInferenceRowDetail>]>([
    ['no solutions', [], {}],
    ['a search still in progress', [empty], { status: 'pending' }],
    ['a stopped search', [empty], { status: 'stopped' }],
    ['a paused time-limited row', [empty], { status: 'time_limited', displayStatus: 'paused' }],
    [
      'a leftover row',
      [empty],
      { status: 'mine_score_residual', displayStatus: 'mine_score_residual' },
    ],
  ])('keeps the summary of a row with %s', (_case, solutions, overrides) => {
    expect(summaryOf(solutions, overrides)).toBe('Core summary')
  })
})
