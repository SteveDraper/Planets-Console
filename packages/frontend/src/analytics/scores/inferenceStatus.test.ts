import { describe, expect, it } from 'vitest'
import type { ScoresInferenceRowDetail } from '../../api/bff'
import {
  canOpenInferenceDetail,
  inferenceAccessibleLabel,
  isActivelySearchingInference,
  isIncompleteInferenceRow,
} from './inferenceStatus'
import { scoresPlayerNames } from './scoresPlayerNamesTestFixture'

function detail(
  overrides: Partial<ScoresInferenceRowDetail> = {}
): ScoresInferenceRowDetail {
  return {
    displayStatus: 'failure',
    status: 'no_exact_solution',
    summary: 'No feasible build explanation found',
    solutionCount: 0,
    isComplete: true,
    solutions: [],
    diagnostics: {},
    ...overrides,
  }
}

describe('inferenceAccessibleLabel', () => {
  it('uses summary text for each display status', () => {
    expect(
      inferenceAccessibleLabel(detail({ summary: 'Build inference failed' }), scoresPlayerNames)
    ).toBe('Build inference failed')
  })

  it('says the search continues after the best solution of an unfinished row', () => {
    const unfinished = detail({
      displayStatus: 'success',
      status: 'time_limited',
      summary: 'Feasible build explanation found',
      solutionCount: 1,
      isComplete: false,
      solutions: [{ objectiveValue: 1, actions: [] }],
    })
    expect(inferenceAccessibleLabel(unfinished, scoresPlayerNames)).toBe(
      'Best: no actions; search continuing'
    )
  })

  it('appends fleet torp context for non-not_applicable statuses', () => {
    const base = detail({ summary: 'Best: one build' })
    expect(
      inferenceAccessibleLabel(
        {
          ...base,
          fleetTorpInputStatus: 'pending',
        },
        scoresPlayerNames
      )
    ).toContain('pending')
    expect(
      inferenceAccessibleLabel(
        {
          ...base,
          fleetTorpInputStatus: 'not_applicable',
        },
        scoresPlayerNames
      )
    ).toBe('Best: one build')
  })

  it('puts count first and leftover second for ship-first residual lists', () => {
    expect(
      inferenceAccessibleLabel(
        detail({
          displayStatus: 'mine_score_residual',
          status: 'mine_score_residual',
          summary: 'Mine-score leftover (27)',
          solutionCount: 1,
          isComplete: true,
          solutions: [
            { objectiveValue: 10, actions: [], shipFirstFamily: 'mine_overshoot' },
          ],
          unexplainedMilitaryDelta2x: 54,
        }),
        scoresPlayerNames
      )
    ).toBe('1 probable build. Leftover 27.')
  })

  it('describes uncharacterized roster leftover as a bound, not exact', () => {
    expect(
      inferenceAccessibleLabel(
        detail({
          displayStatus: 'uncharacterized_roster',
          status: 'uncharacterized_roster',
          summary: 'Uncharacterized roster',
          leftover: { kind: 'unknown_loss_bound', lowerBound2x: 800 },
        }),
        scoresPlayerNames
      )
    ).toBe(
      'Uncharacterized roster. Military leftover at least 400. Includes unknown lost-ship contribution.'
    )
  })
})

describe('canOpenInferenceDetail', () => {
  it('allows modal only for successful rows with solutions', () => {
    expect(
      canOpenInferenceDetail(
        detail({
          displayStatus: 'success',
          solutionCount: 2,
          solutions: [{ objectiveValue: 1, actions: [] }],
        })
      )
    ).toBe(true)
    expect(
      canOpenInferenceDetail(
        detail({
          displayStatus: 'paused',
          solutionCount: 1,
          solutions: [{ objectiveValue: 1, actions: [] }],
        })
      )
    ).toBe(true)
    expect(canOpenInferenceDetail(detail({ displayStatus: 'pending' }))).toBe(false)
    expect(
      canOpenInferenceDetail(detail({ displayStatus: 'success', solutionCount: 0 }))
    ).toBe(false)
    expect(canOpenInferenceDetail(detail({ displayStatus: 'failure', isComplete: true }))).toBe(
      true
    )
    expect(canOpenInferenceDetail(detail({ displayStatus: 'skipped', isComplete: true }))).toBe(
      false
    )
    expect(
      canOpenInferenceDetail(
        detail({
          displayStatus: 'uncharacterized_roster',
          status: 'uncharacterized_roster',
          isComplete: true,
          leftover: { kind: 'unknown_loss_bound', lowerBound2x: 800 },
        })
      )
    ).toBe(true)
    expect(
      canOpenInferenceDetail(
        detail({
          displayStatus: 'moderate_residual',
          status: 'moderate_residual',
          isComplete: true,
          unexplainedMilitaryDelta2x: 22,
        })
      )
    ).toBe(true)
    expect(
      canOpenInferenceDetail(
        detail({
          displayStatus: 'mine_score_residual',
          status: 'mine_score_residual',
          isComplete: true,
          unexplainedMilitaryDelta2x: 54,
        })
      )
    ).toBe(true)
  })
})

describe('incomplete inference row presentation', () => {
  it('treats pending, paused, and in-flight success rows as incomplete', () => {
    expect(isIncompleteInferenceRow(detail({ displayStatus: 'pending', isComplete: false }))).toBe(
      true
    )
    expect(isIncompleteInferenceRow(detail({ displayStatus: 'paused', isComplete: false }))).toBe(
      true
    )
    expect(
      isIncompleteInferenceRow(
        detail({ displayStatus: 'success', solutionCount: 1, isComplete: false })
      )
    ).toBe(true)
    expect(
      isIncompleteInferenceRow(
        detail({ displayStatus: 'success', solutionCount: 1, isComplete: true })
      )
    ).toBe(false)
  })

  it('animates only while actively searching and not paused', () => {
    const inFlight = detail({ displayStatus: 'success', solutionCount: 1, isComplete: false })
    expect(isActivelySearchingInference(inFlight)).toBe(true)
    expect(
      isActivelySearchingInference(detail({ displayStatus: 'paused', isComplete: false }))
    ).toBe(false)
  })
})
