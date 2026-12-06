import { describe, expect, it } from 'vitest'
import {
  freshnessAfterAbsentPaint,
  freshnessAfterRunActivity,
  freshnessAfterSave,
  freshnessAfterSettle,
  freshnessAfterStoredPaint,
  freshnessDisplay,
  freshnessLabel,
  initialFreshnessState,
  type FreshnessState,
} from './analyticFreshness'

const COMPLETE = [] as const
const BEHIND = ['fleet_history_behind_mark'] as const

function state(overrides: Partial<FreshnessState>): FreshnessState {
  return { ...initialFreshnessState(), ...overrides }
}

describe('freshnessLabel', () => {
  it.each([
    ['connecting with gaps', state({ gaps: BEHIND, runPhase: 'connecting' }), 'none'],
    ['admitted, nothing stored, no result shown', state({ runPhase: 'admitted' }), 'turn-load'],
    [
      'admitted, nothing stored, after a shown result',
      state({ runPhase: 'admitted', hasShownResult: true }),
      'none',
    ],
    ['accepted, nothing stored', state({ runPhase: 'accepted' }), 'none'],
    ['settled, nothing stored', state({ runPhase: 'settled' }), 'none'],
    ['admitted, complete evidence', state({ gaps: COMPLETE, runPhase: 'admitted' }), 'none'],
    ['settled, complete evidence', state({ gaps: COMPLETE, runPhase: 'settled' }), 'none'],
    ['admitted with gaps', state({ gaps: BEHIND, runPhase: 'admitted' }), 'provisional'],
    ['accepted with gaps', state({ gaps: BEHIND, runPhase: 'accepted' }), 'provisional'],
    ['settled with gaps', state({ gaps: BEHIND, runPhase: 'settled' }), 'partial'],
  ] as const)('%s is %s', (_name, freshness, label) => {
    expect(freshnessLabel(freshness)).toBe(label)
  })
})

describe('freshness transitions', () => {
  it('seeds connecting with nothing stored and no result shown', () => {
    expect(initialFreshnessState()).toEqual({
      gaps: null,
      runPhase: 'connecting',
      hasShownResult: false,
    })
  })

  it('a stored paint admits the row with its gaps and shows a result', () => {
    expect(freshnessAfterStoredPaint(BEHIND)).toEqual({
      gaps: BEHIND,
      runPhase: 'admitted',
      hasShownResult: true,
    })
  })

  it('an absent paint clears the gaps and keeps a shown result', () => {
    const shown = state({ gaps: BEHIND, runPhase: 'settled', hasShownResult: true })
    expect(freshnessAfterAbsentPaint(shown)).toEqual({
      gaps: null,
      runPhase: 'admitted',
      hasShownResult: true,
    })
  })

  it('accept then re-admission with nothing stored shows no Turn load', () => {
    const accepted = freshnessAfterRunActivity(freshnessAfterAbsentPaint(initialFreshnessState()), {
      showsResult: true,
    })
    expect(freshnessLabel(accepted)).toBe('none')
    expect(freshnessLabel(freshnessAfterAbsentPaint(accepted))).toBe('none')
  })

  it('progress alone opens the run without showing a result', () => {
    const progressed = freshnessAfterRunActivity(state({ runPhase: 'settled', gaps: BEHIND }), {
      showsResult: false,
    })
    expect(progressed).toEqual({ gaps: BEHIND, runPhase: 'accepted', hasShownResult: false })
  })

  it('a save replaces the gaps without moving the run phase', () => {
    expect(freshnessAfterSave(state({ runPhase: 'accepted' }), COMPLETE)).toEqual({
      gaps: COMPLETE,
      runPhase: 'accepted',
      hasShownResult: true,
    })
  })

  it('a settle takes painted gaps when present and keeps them otherwise', () => {
    const open = state({ gaps: BEHIND, runPhase: 'accepted' })
    expect(freshnessAfterSettle(open, { gaps: COMPLETE, showsResult: true }).gaps).toEqual([])
    expect(freshnessAfterSettle(open, { showsResult: false })).toEqual({
      gaps: BEHIND,
      runPhase: 'settled',
      hasShownResult: false,
    })
  })

  it('displays the label with the gaps the hover explains', () => {
    expect(freshnessDisplay(state({ gaps: BEHIND, runPhase: 'settled' }))).toEqual({
      label: 'partial',
      gaps: BEHIND,
    })
    expect(freshnessDisplay(state({ runPhase: 'admitted' }))).toEqual({
      label: 'turn-load',
      gaps: [],
    })
    expect(freshnessDisplay(state({ gaps: COMPLETE, runPhase: 'settled' }))).toBeNull()
  })
})
