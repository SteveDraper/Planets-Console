import { describe, expect, it } from 'vitest'
import type { EvidenceGapKind } from '../../api/evidenceGapSchema'
import {
  inferenceStreamEventSchema,
  type DepartureReceiver,
  type DonorLedger,
  type InferenceStreamEvent,
} from '../../api/inferenceStreamEventSchema'
import {
  initialRowStreamState,
  isRowStreamSettled,
  pointUnexplainedMilitaryDelta2x,
  reduceRowStreamState,
  rowDetailFromStreamState,
  withTablePause,
} from './inferenceRowStreamState'

const BEHIND = ['fleet_history_behind_mark' as const]
const PRIOR = ['prior_fleet_incomplete' as const]
const SOLUTION = {
  objectiveValue: 1,
  actions: [{ actionId: 'a1', label: 'Build fighter', count: 1 }],
}

function complete(evidenceGaps: EvidenceGapKind[]) {
  return {
    type: 'complete' as const,
    status: 'exact',
    displayStatus: 'success' as const,
    summary: 'Best build',
    solutionCount: 1,
    isComplete: true,
    solutions: [SOLUTION],
    evidenceGaps,
  }
}

function storedRow(evidenceGaps: EvidenceGapKind[]) {
  return { ...complete(evidenceGaps), type: 'stored_row' as const }
}

describe('reduceRowStreamState', () => {
  it('replaces held solutions wholesale on solution events', () => {
    const state = initialRowStreamState()
    const next = reduceRowStreamState(state, {
      type: 'solution',
      solutions: [
        {
          objectiveValue: 10,
          actions: [{ actionId: 'a1', label: 'Build fighter', count: 1 }],
        },
      ],
    })

    expect(next.heldSolutions).toHaveLength(1)
    expect(rowDetailFromStreamState(8, next).solutionCount).toBe(1)
    expect(rowDetailFromStreamState(8, next).displayStatus).toBe('success')
  })

  it('shows zero-solution time_limited complete as a visible failure', () => {
    const next = reduceRowStreamState(initialRowStreamState(), {
      type: 'complete',
      status: 'time_limited',
      displayStatus: 'failure',
      summary: 'Inference timed out before finding a solution',
      solutionCount: 0,
      isComplete: true,
    })
    const detail = rowDetailFromStreamState(4, next)
    expect(detail.displayStatus).toBe('failure')
    expect(detail.isComplete).toBe(true)
    expect(detail.summary).toMatch(/timed out/i)
  })

  it('updates held top-K from target accelerated segment solutions', () => {
    const next = reduceRowStreamState(initialRowStreamState(), {
      type: 'solution',
      segmentId: 'reported_host_turn',
      solutions: [
        {
          objectiveValue: 12,
          actions: [{ actionId: 'a2', label: 'Build warship', count: 1 }],
        },
      ],
    })

    expect(next.heldSolutions).toHaveLength(1)
    expect(next.heldSolutions[0]?.actions[0]?.actionId).toBe('a2')
    expect(rowDetailFromStreamState(8, next).solutionCount).toBe(1)
  })

  it('leaves row state unchanged on globalPause events', () => {
    const withSolution = reduceRowStreamState(initialRowStreamState(), {
      type: 'solution',
      solutions: [
        {
          objectiveValue: 10,
          actions: [{ actionId: 'a1', label: 'Build fighter', count: 1 }],
        },
      ],
    })

    expect(reduceRowStreamState(withSolution, { type: 'globalPause', paused: true })).toBe(
      withSolution
    )
  })

  it('replaces held solutions from complete events when solutions are present', () => {
    const withSolution = reduceRowStreamState(initialRowStreamState(), {
      type: 'solution',
      solutions: [
        {
          objectiveValue: 10,
          actions: [{ actionId: 'a1', label: 'Build fighter', count: 1 }],
        },
      ],
    })
    const complete = reduceRowStreamState(withSolution, {
      type: 'complete',
      status: 'exact',
      displayStatus: 'success',
      summary: 'Best: built warship',
      solutionCount: 1,
      isComplete: true,
      solutions: [
        {
          objectiveValue: 20,
          actions: [{ actionId: 'a2', label: 'Build warship', count: 1 }],
        },
      ],
    })

    expect(complete.isComplete).toBe(true)
    expect(complete.heldSolutions).toHaveLength(1)
    expect(complete.heldSolutions[0]?.actions[0]?.actionId).toBe('a2')
    expect(rowDetailFromStreamState(8, complete).solutionCount).toBe(1)
  })

  it('leaves diagnostics empty on progress events', () => {
    const next = reduceRowStreamState(initialRowStreamState(), {
      type: 'progress',
      policyStepId: 'early_game_bands',
      comboCount: 2142,
      heldCount: 1,
    })

    expect(next.summary).toBe('Searching (early game bands)')
    expect(next.isComplete).toBe(false)
    expect(next.diagnostics).toEqual({})
    expect(rowDetailFromStreamState(11, next).diagnostics).toEqual({})
  })

  it('keeps held solutions through later progress events', () => {
    const withSolution = reduceRowStreamState(initialRowStreamState(), {
      type: 'solution',
      segmentId: 'accel_window',
      solutions: [
        {
          objectiveValue: 10,
          actions: [{ actionId: 'a1', label: 'Build fighter', count: 1 }],
        },
      ],
    })
    const next = reduceRowStreamState(withSolution, {
      type: 'progress',
      policyStepId: 'early_game_bands',
      heldCount: 0,
    })

    expect(next.heldSolutions).toEqual(withSolution.heldSolutions)
  })

  it('populates diagnostics only on complete events', () => {
    const complete = reduceRowStreamState(initialRowStreamState(), {
      type: 'complete',
      status: 'exact',
      displayStatus: 'success',
      summary: 'Best: Freighter',
      solutionCount: 1,
      isComplete: true,
      diagnostics: {
        turn: 3,
        solver: { status: 'exact', solver_status: 'FREIGHTER_ONLY_FAST_PATH' },
      },
    })

    expect(complete.isComplete).toBe(true)
    expect(complete.diagnostics).toMatchObject({
      turn: 3,
      solver: { status: 'exact' },
    })
  })

  it('updates fleet torp first-class fields when a second complete event arrives', () => {
    const firstComplete = reduceRowStreamState(initialRowStreamState(), {
      type: 'complete',
      status: 'exact',
      displayStatus: 'success',
      summary: 'Provisional',
      solutionCount: 1,
      isComplete: true,
      fleetTorpInputStatus: 'pending',
      diagnostics: { fleetTorpInputStatus: 'pending' },
    })
    const secondComplete = reduceRowStreamState(firstComplete, {
      type: 'complete',
      status: 'exact',
      displayStatus: 'success',
      summary: 'Authoritative',
      solutionCount: 1,
      isComplete: true,
      fleetTorpInputStatus: 'applied',
      fleetTorpOverlayBeliefSetTorpIds: [4],
      diagnostics: {
        fleetTorpInputStatus: 'applied',
        fleetTorpOverlay: { beliefSetTorpIds: [4] },
      },
    })

    const detail = rowDetailFromStreamState(8, secondComplete)
    expect(detail.fleetTorpInputStatus).toBe('applied')
    expect(detail.fleetTorpOverlayBeliefSetTorpIds).toEqual([4])
    expect(secondComplete.diagnostics).toMatchObject({
      fleetTorpInputStatus: 'applied',
      fleetTorpOverlay: { beliefSetTorpIds: [4] },
    })
  })

  it('preserves held solutions on complete events without solutions payload', () => {
    const withSolution = reduceRowStreamState(initialRowStreamState(), {
      type: 'solution',
      solutions: [
        {
          objectiveValue: 10,
          actions: [{ actionId: 'a1', label: 'Build fighter', count: 1 }],
        },
      ],
    })
    const complete = reduceRowStreamState(withSolution, {
      type: 'complete',
      status: 'exact',
      displayStatus: 'success',
      summary: 'Done',
      solutionCount: 1,
      isComplete: true,
    })

    expect(complete.heldSolutions).toHaveLength(1)
    expect(complete.heldSolutions[0]?.actions[0]?.actionId).toBe('a1')
  })

  it('marks failure from error events', () => {
    const next = reduceRowStreamState(initialRowStreamState(), {
      type: 'error',
      playerId: 8,
      detail: 'stream ended early',
    })

    expect(next.isComplete).toBe(true)
    expect(isRowStreamSettled(next)).toBe(true)
    expect(next.status).toBe('fetch_error')
    expect(next.summary).toBe('stream ended early')
    expect(rowDetailFromStreamState(8, next).displayStatus).toBe('failure')
  })

  it('maps skip complete to skipped display status without opening solutions', () => {
    const next = reduceRowStreamState(initialRowStreamState(), {
      type: 'complete',
      status: 'dead',
      displayStatus: 'skipped',
      summary: 'Player is dead',
      solutionCount: 0,
      isComplete: true,
      solutions: [],
      placeholders: [],
    })
    const detail = rowDetailFromStreamState(4, next)
    expect(detail.displayStatus).toBe('skipped')
    expect(detail.solutionCount).toBe(0)
    expect(detail.placeholders).toEqual([])
  })

  it('does not reclassify Core skip statuses when BFF stamps failure', () => {
    const next = reduceRowStreamState(initialRowStreamState(), {
      type: 'complete',
      status: 'dead',
      displayStatus: 'failure',
      summary: 'Player is dead',
      solutionCount: 0,
      isComplete: true,
      solutions: [],
      placeholders: [],
    })
    expect(rowDetailFromStreamState(4, next).displayStatus).toBe('failure')
  })

  it('maps unknown complete without a skip stamp to failure', () => {
    const next = reduceRowStreamState(initialRowStreamState(), {
      type: 'complete',
      status: 'novel_terminal',
      displayStatus: 'failure',
      summary: 'unrecognized complete',
      solutionCount: 0,
      isComplete: true,
    })
    expect(rowDetailFromStreamState(4, next).displayStatus).toBe('failure')
  })

  it('maps residual complete to residual display status with leftover', () => {
    const next = reduceRowStreamState(initialRowStreamState(), {
      type: 'complete',
      status: 'moderate_residual',
      displayStatus: 'moderate_residual',
      summary: 'Moderate military leftover (11)',
      solutionCount: 0,
      isComplete: true,
      solutions: [],
      placeholders: [],
      unexplainedMilitaryDelta2x: 22,
    })
    const detail = rowDetailFromStreamState(4, next)
    expect(detail.displayStatus).toBe('moderate_residual')
    expect(detail.unexplainedMilitaryDelta2x).toBe(22)
    expect(detail.placeholders).toEqual([])
  })

  it('maps mine-score residual complete with ship-first solutions without flipping to success', () => {
    const next = reduceRowStreamState(initialRowStreamState(), {
      type: 'complete',
      status: 'mine_score_residual',
      displayStatus: 'mine_score_residual',
      summary: 'Mine-score leftover (27)',
      solutionCount: 2,
      isComplete: true,
      solutions: [
        {
          objectiveValue: 10,
          actions: [{ actionId: 'a1', label: 'Build fighter', count: 1 }],
          shipFirstFamily: 'mine_overshoot',
        },
        {
          objectiveValue: 8,
          actions: [{ actionId: 'a2', label: 'Load torps', count: 1 }],
          shipFirstFamily: 'ammo_top_up',
        },
      ],
      placeholders: [],
      unexplainedMilitaryDelta2x: 54,
    })
    const detail = rowDetailFromStreamState(4, next)
    expect(detail.displayStatus).toBe('mine_score_residual')
    expect(detail.solutionCount).toBe(2)
    expect(detail.solutions[0]?.shipFirstFamily).toBe('mine_overshoot')
    expect(detail.unexplainedMilitaryDelta2x).toBe(54)
  })

  it('shows held time_limited complete using BFF success chrome', () => {
    const next = reduceRowStreamState(initialRowStreamState(), {
      type: 'complete',
      status: 'time_limited',
      displayStatus: 'success',
      summary: 'Timed out with held solutions',
      solutionCount: 1,
      isComplete: true,
      solutions: [
        {
          objectiveValue: 10,
          actions: [{ actionId: 'a1', label: 'Build fighter', count: 1 }],
        },
      ],
    })
    expect(rowDetailFromStreamState(8, next).displayStatus).toBe('success')
  })

  it('stamps uncharacterized roster complete with bound leftover, not a point leftover', () => {
    const next = reduceRowStreamState(initialRowStreamState(), {
      type: 'complete',
      status: 'uncharacterized_roster',
      displayStatus: 'uncharacterized_roster',
      summary: 'Uncharacterized roster',
      solutionCount: 0,
      isComplete: true,
      solutions: [],
      leftover: { kind: 'unknown_loss_bound', lowerBound2x: 800 },
      unexplainedMilitaryDelta2x: 800,
      placeholders: [{ id: 'placeholder_departure', shipClass: 'warship', count: 1 }],
      latticeSignatures: [
        {
          shipClass: 'warship',
          build: {
            id: 'unknown_military_ship',
            hullId: -1,
            count: 1,
            buildSlotUsage: 1,
          },
          departure: {
            id: 'placeholder_departure',
            shipClass: 'warship',
            count: 1,
          },
        },
      ],
    })
    const detail = rowDetailFromStreamState(4, next)
    expect(detail.displayStatus).toBe('uncharacterized_roster')
    expect(detail.leftover).toEqual({ kind: 'unknown_loss_bound', lowerBound2x: 800 })
    expect(detail.unexplainedMilitaryDelta2x).toBeUndefined()
    expect(detail.latticeSignatures).toHaveLength(1)
    expect(detail.solutionCount).toBe(0)
  })

  it('shows the departure receivers of the latest paint, and none when it recorded none', () => {
    const paint = (departureReceivers?: DepartureReceiver[]): InferenceStreamEvent => ({
      type: 'complete',
      status: 'exact',
      displayStatus: 'success',
      summary: 'Best: built warship',
      solutionCount: 0,
      isComplete: true,
      ...(departureReceivers != null ? { departureReceivers } : {}),
    })
    const receivers: DepartureReceiver[] = [{ shipClass: 'warship', playerId: 5, maxCount: 1 }]

    const populated = reduceRowStreamState(initialRowStreamState(), paint(receivers))
    expect(rowDetailFromStreamState(4, populated).departureReceivers).toEqual(receivers)
    const empty = reduceRowStreamState(populated, paint([]))
    expect(rowDetailFromStreamState(4, empty).departureReceivers).toEqual([])
    const absent = reduceRowStreamState(populated, paint())
    expect(rowDetailFromStreamState(4, absent)).not.toHaveProperty('departureReceivers')
  })

  it('shows the donor ledgers of the latest paint, and none when it was not evaluated', () => {
    const paint = (donorLedgers?: DonorLedger[]): InferenceStreamEvent => ({
      type: 'complete',
      status: 'exact',
      displayStatus: 'success',
      summary: 'Best: acquired warship',
      solutionCount: 0,
      isComplete: true,
      ...(donorLedgers != null ? { donorLedgers } : {}),
    })
    const ledgers: DonorLedger[] = [
      { playerId: 3, status: 'recorded', unpricedWarships: 0, inferredWarships: 1 },
    ]

    const populated = reduceRowStreamState(initialRowStreamState(), paint(ledgers))
    expect(rowDetailFromStreamState(4, populated).donorLedgers).toEqual(ledgers)
    const empty = reduceRowStreamState(populated, paint([]))
    expect(rowDetailFromStreamState(4, empty).donorLedgers).toEqual([])
    const absent = reduceRowStreamState(populated, paint())
    expect(rowDetailFromStreamState(4, absent)).not.toHaveProperty('donorLedgers')
  })

  it('clears a prior point leftover alias when a later complete is bound leftover', () => {
    const residual = reduceRowStreamState(initialRowStreamState(), {
      type: 'complete',
      status: 'moderate_residual',
      displayStatus: 'moderate_residual',
      summary: 'Moderate military leftover (11)',
      solutionCount: 0,
      isComplete: true,
      unexplainedMilitaryDelta2x: 22,
    })
    const bound = reduceRowStreamState(residual, {
      type: 'complete',
      status: 'uncharacterized_roster',
      displayStatus: 'uncharacterized_roster',
      summary: 'Uncharacterized roster',
      solutionCount: 0,
      isComplete: true,
      leftover: { kind: 'unknown_loss_bound', lowerBound2x: 800 },
    })
    expect(rowDetailFromStreamState(4, residual).unexplainedMilitaryDelta2x).toBe(22)
    expect(rowDetailFromStreamState(4, bound).unexplainedMilitaryDelta2x).toBeUndefined()
  })

  it.each(['complete', 'stored_row'] as const)(
    'drops refused-row details when a solved row follows a refused %s paint',
    (type) => {
      const refused = reduceRowStreamState(initialRowStreamState(), {
        type,
        status: 'uncharacterized_roster',
        displayStatus: 'uncharacterized_roster',
        summary: 'Uncharacterized roster',
        solutionCount: 0,
        isComplete: true,
        solutions: [],
        evidenceGaps: [],
        leftover: { kind: 'unknown_loss_bound', lowerBound2x: 800 },
        latticeSignatures: [
          {
            shipClass: 'warship',
            build: { id: 'unknown_military_ship', hullId: -1, count: 1, buildSlotUsage: 1 },
            departure: { id: 'placeholder_departure', shipClass: 'warship', count: 1 },
          },
        ],
      })
      expect(rowDetailFromStreamState(4, refused).latticeSignatures).toHaveLength(1)

      const solved = rowDetailFromStreamState(4, reduceRowStreamState(refused, complete([])))
      expect(solved.leftover).toBeUndefined()
      expect(solved.latticeSignatures).toBeUndefined()
    }
  )

  it('drops a point leftover when the next paint has none', () => {
    const residual = reduceRowStreamState(initialRowStreamState(), {
      type: 'complete',
      status: 'moderate_residual',
      displayStatus: 'moderate_residual',
      summary: 'Moderate military leftover (11)',
      solutionCount: 0,
      isComplete: true,
      solutions: [],
      unexplainedMilitaryDelta2x: 22,
    })
    const solved = reduceRowStreamState(residual, complete([]))
    expect(rowDetailFromStreamState(4, solved).unexplainedMilitaryDelta2x).toBeUndefined()
  })

  it('omits a point leftover alias from row detail when leftover is already bound', () => {
    const detail = rowDetailFromStreamState(4, {
      ...initialRowStreamState(),
      status: 'uncharacterized_roster',
      displayStatus: 'uncharacterized_roster',
      summary: 'Uncharacterized roster',
      isComplete: true,
      leftover: { kind: 'unknown_loss_bound', lowerBound2x: 800 },
      unexplainedMilitaryDelta2x: 800,
    })
    expect(detail.leftover).toEqual({ kind: 'unknown_loss_bound', lowerBound2x: 800 })
    expect(detail.unexplainedMilitaryDelta2x).toBeUndefined()
  })

  it('seeds a connecting row with no label that still counts as open', () => {
    const seeded = initialRowStreamState()
    expect(rowDetailFromStreamState(3, seeded).freshness).toBeUndefined()
    expect(seeded.freshness.runPhase).toBe('connecting')
    expect(isRowStreamSettled(seeded)).toBe(false)
  })

  it('shows Turn load after the no-stored prelude until accept', () => {
    expect(inferenceStreamEventSchema.safeParse({ type: 'no_stored_row', playerId: 3 }).success).toBe(
      true
    )
    const loading = reduceRowStreamState(initialRowStreamState(), { type: 'no_stored_row' })
    expect(rowDetailFromStreamState(3, loading).freshness).toEqual({ label: 'turn-load', gaps: [] })
    expect(loading.freshness.runPhase).toBe('admitted')
    const accepted = reduceRowStreamState(loading, { type: 'work_accepted' })
    expect(rowDetailFromStreamState(3, accepted).freshness).toBeUndefined()
    expect(rowDetailFromStreamState(3, accepted).displayStatus).toBe('pending')
    expect(accepted.freshness.runPhase).toBe('accepted')
  })

  it('shows no Turn load when no_stored_row re-admits a row after accept', () => {
    const loading = reduceRowStreamState(initialRowStreamState(), { type: 'no_stored_row' })
    const accepted = reduceRowStreamState(loading, { type: 'work_accepted' })
    const again = reduceRowStreamState(accepted, { type: 'no_stored_row' })
    expect(again.freshness.runPhase).toBe('admitted')
    expect(rowDetailFromStreamState(3, again).freshness).toBeUndefined()
  })

  it('shows no Turn load when a stored row is deleted and the row is re-admitted', () => {
    const stored = reduceRowStreamState(initialRowStreamState(), storedRow([]))
    const absent = reduceRowStreamState(stored, { type: 'no_stored_row' })
    expect(absent.freshness.gaps).toBeNull()
    expect(rowDetailFromStreamState(4, absent).freshness).toBeUndefined()
  })

  it('shows Provisional on a stored paint with gaps, before and after accept', () => {
    const painted = reduceRowStreamState(initialRowStreamState(), storedRow(BEHIND))
    const paintedDetail = rowDetailFromStreamState(4, painted)
    expect(paintedDetail.freshness).toEqual({ label: 'provisional', gaps: BEHIND })
    expect(paintedDetail.displayStatus).toBe('success')
    expect(paintedDetail.isComplete).toBe(true)
    expect(isRowStreamSettled(painted)).toBe(false)

    const accepted = reduceRowStreamState(painted, { type: 'work_accepted' })
    const busy = rowDetailFromStreamState(4, accepted)
    expect(busy.freshness?.label).toBe('provisional')
    expect(busy.displayStatus).toBe('pending')
    expect(busy.isComplete).toBe(false)
    expect(isRowStreamSettled(accepted)).toBe(false)
  })

  it('takes the complete gaps and settles: none when complete, Partial when not', () => {
    const accepted = reduceRowStreamState(
      reduceRowStreamState(initialRowStreamState(), storedRow(BEHIND)),
      { type: 'work_accepted' }
    )
    const finished = reduceRowStreamState(accepted, complete([]))
    expect(isRowStreamSettled(finished)).toBe(true)
    expect(rowDetailFromStreamState(4, finished).freshness).toBeUndefined()

    const partial = reduceRowStreamState(accepted, complete(PRIOR))
    expect(rowDetailFromStreamState(4, partial).freshness).toEqual({
      label: 'partial',
      gaps: PRIOR,
    })
  })

  it('keeps the stored gaps when a complete paints no stored row', () => {
    const accepted = reduceRowStreamState(
      reduceRowStreamState(initialRowStreamState(), storedRow(PRIOR)),
      { type: 'work_accepted' }
    )
    const settled = reduceRowStreamState(accepted, { ...complete([]), evidenceGaps: undefined })
    expect(settled.freshness.gaps).toEqual(PRIOR)
    expect(rowDetailFromStreamState(4, settled).freshness?.label).toBe('partial')
  })

  it('reopens a settled row on progress or a solution, in any phase', () => {
    const settled = reduceRowStreamState(initialRowStreamState(), complete(BEHIND))
    expect(rowDetailFromStreamState(4, settled).freshness?.label).toBe('partial')

    const searching = reduceRowStreamState(settled, { type: 'progress', policyStepId: 'tier_1' })
    expect(searching.freshness).toMatchObject({ gaps: BEHIND, runPhase: 'accepted' })
    expect(searching.isComplete).toBe(false)
    expect(searching.displayStatus).toBe('pending')
    expect(rowDetailFromStreamState(4, searching).freshness?.label).toBe('provisional')

    const withSolution = reduceRowStreamState(settled, {
      type: 'solution',
      solutions: [SOLUTION],
    })
    expect(withSolution.freshness.runPhase).toBe('accepted')
    expect(rowDetailFromStreamState(4, withSolution).freshness?.label).toBe('provisional')
    expect(rowDetailFromStreamState(4, withSolution).displayStatus).toBe('pending')
  })

  it('settles on an error and keeps the gaps', () => {
    const painted = reduceRowStreamState(initialRowStreamState(), storedRow(PRIOR))
    const failed = reduceRowStreamState(painted, { type: 'error', detail: 'boom' })
    expect(isRowStreamSettled(failed)).toBe(true)
    expect(rowDetailFromStreamState(4, failed).freshness).toEqual({ label: 'partial', gaps: PRIOR })
  })

  it('leaves freshness unchanged on globalPause', () => {
    const painted = reduceRowStreamState(initialRowStreamState(), storedRow(BEHIND))
    expect(reduceRowStreamState(painted, { type: 'globalPause', paused: true })).toBe(painted)
  })

  it('shows no label on a stored skip row, which carries no gaps', () => {
    const storedSkip = reduceRowStreamState(initialRowStreamState(), {
      ...complete([]),
      status: 'dead',
      displayStatus: 'skipped',
      summary: 'Player is dead',
      solutionCount: 0,
    })
    expect(rowDetailFromStreamState(4, storedSkip).freshness).toBeUndefined()
    expect(rowDetailFromStreamState(4, storedSkip).displayStatus).toBe('skipped')
  })

  it('keeps Provisional when the accept arrives late after a stored prelude', () => {
    const painted = reduceRowStreamState(initialRowStreamState(), storedRow(PRIOR))
    const progressed = reduceRowStreamState(painted, { type: 'progress', policyStepId: 'tier_1' })
    const accepted = reduceRowStreamState(progressed, { type: 'work_accepted' })
    expect(accepted.freshness).toEqual({ gaps: PRIOR, runPhase: 'accepted', hasShownResult: true })
    expect(rowDetailFromStreamState(4, accepted).freshness?.label).toBe('provisional')
  })
})

describe('pointUnexplainedMilitaryDelta2x', () => {
  it('is the only bound leftover omit branch', () => {
    expect(
      pointUnexplainedMilitaryDelta2x({ kind: 'unknown_loss_bound', lowerBound2x: 800 }, 800)
    ).toBeUndefined()
    expect(
      pointUnexplainedMilitaryDelta2x({ kind: 'point', unexplainedMilitaryDelta2x: 22 }, 22)
    ).toBe(22)
    expect(pointUnexplainedMilitaryDelta2x(undefined, 54)).toBe(54)
    expect(pointUnexplainedMilitaryDelta2x(undefined, undefined)).toBeUndefined()
  })
})


describe('withTablePause', () => {
  const solution = {
    objectiveValue: 10,
    actions: [{ actionId: 'a1', label: 'Build fighter', count: 1 }],
  }

  it('shows an incomplete row as paused while the table is paused', () => {
    const searching = rowDetailFromStreamState(
      4,
      reduceRowStreamState(initialRowStreamState(), { type: 'solution', solutions: [solution] })
    )

    const paused = withTablePause(searching, true)

    expect(paused.displayStatus).toBe('paused')
    expect(paused.summary).toBe('Paused with 1 held solution(s)')
    expect(paused.solutionCount).toBe(1)
    expect(paused.isComplete).toBe(false)
  })

  it('shows a row restarted from a stored row as paused while the table is paused', () => {
    const stored = reduceRowStreamState(initialRowStreamState(), {
      type: 'stored_row',
      status: 'exact',
      displayStatus: 'success',
      summary: 'Best build',
      solutionCount: 0,
      isComplete: true,
      evidenceGaps: ['fleet_history_behind_mark'],
      solutions: [],
    })
    const restarted = rowDetailFromStreamState(
      4,
      reduceRowStreamState(stored, { type: 'work_accepted' })
    )
    expect(restarted.displayStatus).toBe('pending')

    const paused = withTablePause(restarted, true)

    expect(paused.displayStatus).toBe('paused')
    expect(paused.summary).toBe('Build inference paused')
  })

  it('leaves complete rows as they are', () => {
    const complete = rowDetailFromStreamState(
      4,
      reduceRowStreamState(initialRowStreamState(), {
        type: 'complete',
        status: 'exact',
        displayStatus: 'success',
        summary: 'Best build',
        solutionCount: 1,
        isComplete: true,
        solutions: [solution],
      })
    )

    expect(withTablePause(complete, true)).toBe(complete)
  })

  it('leaves every row as it is while the table is not paused', () => {
    const pending = rowDetailFromStreamState(4, initialRowStreamState())

    expect(withTablePause(pending, false)).toBe(pending)
  })
})
