import { describe, expect, it } from 'vitest'
import { readInferenceSolution } from './scoresWireParsers'

describe('readInferenceSolution', () => {
  it('parses shipBuilds with hullId for icon rendering', () => {
    const parsed = readInferenceSolution({
      objectiveValue: 80,
      actions: [],
      shipBuilds: [
        {
          comboId: 'combo_60_4_none_none_0_0',
          label: 'Build Ruby Class Light Cruiser: 2x SuperStarDrive 4',
          count: 1,
          hullId: 60,
          engineId: 4,
          beamId: null,
          torpId: null,
          beamCount: 0,
          launcherCount: 0,
        },
      ],
    })

    expect(parsed).toMatchObject({
      objectiveValue: 80,
      shipBuilds: [
        {
          comboId: 'combo_60_4_none_none_0_0',
          hullId: 60,
          engineId: 4,
          beamCount: 0,
          launcherCount: 0,
        },
      ],
    })
  })

  it('parses shipFirstFamily on residual near-solutions', () => {
    const parsed = readInferenceSolution({
      objectiveValue: -10,
      actions: [{ actionId: 'build_rush', label: 'Build Rush', count: 1 }],
      shipFirstFamily: 'mine_overshoot',
    })
    expect(parsed?.shipFirstFamily).toBe('mine_overshoot')
  })

  it('parses counterpartyPlayerId on trade/acquired actions', () => {
    const parsed = readInferenceSolution({
      objectiveValue: 0,
      actions: [
        {
          actionId: 'trade:warship:with:3:point:40',
          label: 'Trade warship with player 3',
          count: 1,
          counterpartyPlayerId: 3,
        },
      ],
    })
    expect(parsed?.actions[0]).toEqual({
      actionId: 'trade:warship:with:3:point:40',
      label: 'Trade warship with player 3',
      count: 1,
      counterpartyPlayerId: 3,
    })
  })

  it.each([
    ['keeps the donor records of a recorded arrival', [{ recordId: 'given', total2x: 500 }], true],
    ['drops malformed donor records', [{ recordId: 'given' }], false],
    ['leaves out donor records an action does not have', undefined, false],
  ])('%s', (_label, donorRecords, isKept) => {
    const action = { actionId: 'acquired:warship:from:3', label: 'Acquired', count: 1 }
    const parsed = readInferenceSolution({
      objectiveValue: 0,
      actions: [{ ...action, donorRecords }],
    })
    expect(parsed?.actions[0]).toEqual(isKept ? { ...action, donorRecords } : action)
  })
})
