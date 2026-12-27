import { describe, expect, it } from 'vitest'
import { scoresPlayerNames } from './scoresPlayerNamesTestFixture'
import { solutionActionLabel } from './solutionActionLabel'

describe('solutionActionLabel', () => {
  it.each([
    ['trade:warship:with:3:point:40', 'Trade warship with player 3', 'Trade warship with Fred (Lizard)'],
    ['trade:freighter:with:3:envelope:0:40', 'Trade freighter', 'Trade freighter with Fred (Lizard)'],
    [
      'trade:warship:with:3:swap:-40',
      'Possible warship swap with player 3',
      'Possible warship swap with Fred (Lizard)',
    ],
    ['acquired:freighter:from:3', 'Acquired freighter', 'Acquired freighter from Fred (Lizard)'],
  ])('words %s from its id, whatever its label', (actionId, label, worded) => {
    const action = { actionId, label, count: 1, counterpartyPlayerId: 3 }
    expect(solutionActionLabel(action, scoresPlayerNames.full)).toBe(worded)
  })

  it('uses the given name form and the unknown-player name', () => {
    const action = { actionId: 'acquired:warship:from:3', label: 'Acquired warship', count: 1 }
    expect(
      solutionActionLabel({ ...action, counterpartyPlayerId: 3 }, scoresPlayerNames.short)
    ).toBe('Acquired warship from Fred')
    expect(
      solutionActionLabel({ ...action, counterpartyPlayerId: 9 }, scoresPlayerNames.full)
    ).toBe('Acquired warship from Player 9')
  })

  it('keeps the label of an action that names no other player', () => {
    const action = {
      actionId: 'planet_defense_posts_added_total',
      label: 'Planet defense post',
      count: 2,
    }
    expect(solutionActionLabel(action, scoresPlayerNames.full)).toBe('Planet defense post')
  })
})
