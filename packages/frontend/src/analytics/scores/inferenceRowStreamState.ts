import type { ScoresInferenceRowDetail, ScoresInferenceSolution } from '../../api/bff'
import type {
  DepartureReceiver,
  DonorLedger,
  InferenceDisplayStatus,
  InferenceStreamEvent,
  InferenceStreamSolutionPayload,
  FleetTorpInputStatus,
  LatticeSignature,
  UnknownLossLeftover,
} from '../../api/inferenceStreamEventSchema'
import {
  freshnessAfterAbsentPaint,
  freshnessAfterRunActivity,
  freshnessAfterSettle,
  freshnessAfterStoredPaint,
  freshnessDisplay,
  initialFreshnessState,
  type FreshnessState,
} from '../analyticFreshness'
import { readMilitaryScoreArithmetic } from './inferenceConstraints'

function omitNull<T>(value: T | null | undefined): T | undefined {
  return value ?? undefined
}

export function pointUnexplainedMilitaryDelta2x(
  leftover: UnknownLossLeftover | undefined,
  unexplainedMilitaryDelta2x: number | undefined
): number | undefined {
  if (leftover?.kind === 'unknown_loss_bound') {
    return undefined
  }
  return unexplainedMilitaryDelta2x
}

export function streamSolutionsToRowSolutions(
  solutions: InferenceStreamSolutionPayload[]
): ScoresInferenceSolution[] {
  return solutions.map((solution) => {
    const militaryScoreArithmetic = readMilitaryScoreArithmetic(solution.militaryScoreArithmetic)
    return {
      objectiveValue: solution.objectiveValue,
      actions: solution.actions,
      shipBuilds: solution.shipBuilds?.map((shipBuild) => ({
        comboId: shipBuild.comboId,
        label: shipBuild.label,
        count: shipBuild.count,
        hullId: omitNull(shipBuild.hullId),
        engineId: omitNull(shipBuild.engineId),
        beamId: omitNull(shipBuild.beamId),
        torpId: omitNull(shipBuild.torpId),
        beamCount: omitNull(shipBuild.beamCount),
        launcherCount: omitNull(shipBuild.launcherCount),
      })),
      ...(militaryScoreArithmetic != null
        ? { militaryScoreArithmetic }
        : {}),
      ...(solution.shipFirstFamily != null
        ? { shipFirstFamily: solution.shipFirstFamily }
        : {}),
    }
  })
}

export type RowStreamState = {
  heldSolutions: ScoresInferenceSolution[]
  status: string
  summary: string
  /** Painted result is finished. A stored row can be finished while the run is still open. */
  isComplete: boolean
  diagnostics: Record<string, unknown>
  placeholders: Record<string, unknown>[]
  displayStatus?: InferenceDisplayStatus
  leftover?: UnknownLossLeftover
  latticeSignatures?: LatticeSignature[]
  /** Empty when none were found; undefined when the painted row did not record them. */
  departureReceivers?: DepartureReceiver[]
  /** Empty when the row had no warship donor; undefined when it was not evaluated. */
  donorLedgers?: DonorLedger[]
  unexplainedMilitaryDelta2x?: number
  fleetTorpInputStatus?: FleetTorpInputStatus
  fleetTorpOverlayBeliefSetTorpIds?: number[]
  /** Stored gaps and run phase. A real complete or error settles the run; a stored paint does not. */
  freshness: FreshnessState
}

const BUILD_INFERENCE_IN_PROGRESS_SUMMARY = 'Build inference in progress'

export function initialRowStreamState(): RowStreamState {
  return {
    heldSolutions: [],
    status: 'pending',
    summary: BUILD_INFERENCE_IN_PROGRESS_SUMMARY,
    isComplete: false,
    diagnostics: {},
    placeholders: [],
    freshness: initialFreshnessState(),
  }
}

/** The row's run has reached its terminal (a real complete or error). */
export function isRowStreamSettled(state: RowStreamState): boolean {
  return state.freshness.runPhase === 'settled'
}

function pausedSummary(solutionCount: number): string {
  return solutionCount > 0
    ? `Paused with ${solutionCount} held solution(s)`
    : 'Build inference paused'
}

/**
 * Show a row as paused while the table's inference is globally paused.
 *
 * The table-level pause is the only pause rule: a row is not paused by the
 * events it happened to receive, so a row accepted or restarted while paused
 * shows paused too. A complete row, or any row while the table is not paused,
 * is returned unchanged.
 */
export function withTablePause(
  detail: ScoresInferenceRowDetail,
  isGloballyPaused: boolean
): ScoresInferenceRowDetail {
  if (!isGloballyPaused || detail.isComplete) {
    return detail
  }
  return {
    ...detail,
    displayStatus: 'paused',
    summary: pausedSummary(detail.solutionCount),
  }
}

function inFlightDisplayStatus(state: RowStreamState): InferenceDisplayStatus {
  if (state.heldSolutions.length > 0) {
    return 'success'
  }
  if (!state.isComplete) {
    return 'pending'
  }
  return 'failure'
}

function searchingSummary(policyStepId: string | undefined): string {
  return policyStepId
    ? `Searching (${policyStepId.replace(/_/g, ' ')})`
    : BUILD_INFERENCE_IN_PROGRESS_SUMMARY
}

type RowRunUpdate = Partial<
  Pick<RowStreamState, 'heldSolutions' | 'summary' | 'fleetTorpInputStatus'>
>

type RowRunActivity = {
  restart: 'always' | 'when-complete'
  summary: string
  updates: RowRunUpdate
  /** The event shows a result (accepted work or held solutions), not only progress. */
  showsResult: boolean
}

/**
 * Run activity opens the row's run in any phase.
 * A restart keeps a stored row and shows it as pending.
 * With nothing stored, the row is replaced by a fresh row.
 * An open run that is not restarting only applies the event updates.
 */
function rowForRunActivity(state: RowStreamState, activity: RowRunActivity): RowStreamState {
  const freshness = freshnessAfterRunActivity(state.freshness, {
    showsResult: activity.showsResult,
  })
  const restarting = activity.restart === 'always' || state.isComplete
  if (!restarting) {
    return { ...state, ...activity.updates, freshness }
  }
  if (state.freshness.gaps != null) {
    return {
      ...state,
      ...activity.updates,
      freshness,
      isComplete: false,
      status: 'pending',
      displayStatus: 'pending',
      summary: activity.summary,
    }
  }
  return {
    ...initialRowStreamState(),
    ...activity.updates,
    freshness,
    summary: activity.summary,
  }
}

export function rowDetailFromStreamState(
  playerId: number,
  state: RowStreamState
): ScoresInferenceRowDetail {
  const solutionCount = state.heldSolutions.length
  const unexplainedMilitaryDelta2x = pointUnexplainedMilitaryDelta2x(
    state.leftover,
    state.unexplainedMilitaryDelta2x
  )
  return {
    playerId,
    displayStatus: state.displayStatus ?? inFlightDisplayStatus(state),
    status: state.status,
    summary: state.summary,
    solutionCount,
    isComplete: state.isComplete,
    solutions: state.heldSolutions,
    diagnostics: state.diagnostics,
    placeholders: state.placeholders,
    ...(state.leftover != null ? { leftover: state.leftover } : {}),
    ...(state.latticeSignatures != null ? { latticeSignatures: state.latticeSignatures } : {}),
    ...(state.departureReceivers != null
      ? { departureReceivers: state.departureReceivers }
      : {}),
    ...(state.donorLedgers != null ? { donorLedgers: state.donorLedgers } : {}),
    ...(unexplainedMilitaryDelta2x != null ? { unexplainedMilitaryDelta2x } : {}),
    ...(state.fleetTorpInputStatus != null
      ? { fleetTorpInputStatus: state.fleetTorpInputStatus }
      : {}),
    ...(state.fleetTorpOverlayBeliefSetTorpIds != null
      ? { fleetTorpOverlayBeliefSetTorpIds: state.fleetTorpOverlayBeliefSetTorpIds }
      : {}),
    ...freshnessField(state.freshness),
  }
}

function freshnessField(freshness: FreshnessState): Pick<ScoresInferenceRowDetail, 'freshness'> {
  const display = freshnessDisplay(freshness)
  return display != null ? { freshness: display } : {}
}

export function pendingDetail(
  playerId: number,
  solutions: ScoresInferenceSolution[] = []
): ScoresInferenceRowDetail {
  return rowDetailFromStreamState(playerId, {
    ...initialRowStreamState(),
    heldSolutions: [...solutions],
  })
}

export function failureDetail(playerId: number, summary: string): ScoresInferenceRowDetail {
  return {
    playerId,
    displayStatus: 'failure',
    status: 'fetch_error',
    summary,
    solutionCount: 0,
    isComplete: true,
    solutions: [],
    diagnostics: {},
    placeholders: [],
  }
}

type ScoreboardPaintEvent = Extract<InferenceStreamEvent, { type: 'complete' | 'stored_row' }>

function fleetTorpFieldsFromPaint(
  event: ScoreboardPaintEvent
): Pick<RowStreamState, 'fleetTorpInputStatus' | 'fleetTorpOverlayBeliefSetTorpIds'> {
  const fields: Pick<RowStreamState, 'fleetTorpInputStatus' | 'fleetTorpOverlayBeliefSetTorpIds'> =
    {}
  if (event.fleetTorpInputStatus != null) {
    fields.fleetTorpInputStatus = event.fleetTorpInputStatus
  }
  if (event.fleetTorpOverlayBeliefSetTorpIds != null) {
    fields.fleetTorpOverlayBeliefSetTorpIds = event.fleetTorpOverlayBeliefSetTorpIds
  }
  return fields
}

/** A stored paint admits the row with its gaps; a complete settles it, with gaps when a row is stored. */
function freshnessAfterScoreboardPaint(
  freshness: FreshnessState,
  event: ScoreboardPaintEvent
): FreshnessState {
  if (event.type === 'stored_row') {
    return freshnessAfterStoredPaint(event.evidenceGaps)
  }
  return freshnessAfterSettle(freshness, { gaps: event.evidenceGaps, showsResult: true })
}

/** Each paint states the row's whole product, so a product field it omits is cleared. */
function applyScoreboardPaint(
  state: RowStreamState,
  event: ScoreboardPaintEvent
): RowStreamState {
  return {
    ...state,
    freshness: freshnessAfterScoreboardPaint(state.freshness, event),
    status: event.status,
    displayStatus: event.displayStatus,
    summary: event.summary,
    isComplete: event.isComplete,
    diagnostics: event.diagnostics ?? {},
    placeholders: event.placeholders ?? [],
    leftover: event.leftover,
    latticeSignatures: event.latticeSignatures,
    departureReceivers: event.departureReceivers,
    donorLedgers: event.donorLedgers,
    unexplainedMilitaryDelta2x: pointUnexplainedMilitaryDelta2x(
      event.leftover,
      event.unexplainedMilitaryDelta2x
    ),
    ...fleetTorpFieldsFromPaint(event),
    ...(event.solutions != null
      ? { heldSolutions: streamSolutionsToRowSolutions(event.solutions) }
      : {}),
  }
}

export function reduceRowStreamState(
  state: RowStreamState,
  event: InferenceStreamEvent
): RowStreamState {
  if (event.type === 'no_stored_row') {
    return { ...state, freshness: freshnessAfterAbsentPaint(state.freshness) }
  }

  if (event.type === 'work_accepted') {
    return rowForRunActivity(state, {
      restart: 'always',
      summary: BUILD_INFERENCE_IN_PROGRESS_SUMMARY,
      updates: { heldSolutions: state.heldSolutions },
      showsResult: true,
    })
  }

  if (event.type === 'progress') {
    const summary = searchingSummary(event.policyStepId)
    return rowForRunActivity(state, {
      restart: 'when-complete',
      summary,
      updates: { summary },
      showsResult: false,
    })
  }

  if (event.type === 'solution') {
    const fleetTorpInputStatus =
      event.fleetTorpInputStatus != null
        ? { fleetTorpInputStatus: event.fleetTorpInputStatus }
        : {}
    return rowForRunActivity(state, {
      restart: 'when-complete',
      summary: BUILD_INFERENCE_IN_PROGRESS_SUMMARY,
      updates: {
        heldSolutions: streamSolutionsToRowSolutions(event.solutions),
        ...fleetTorpInputStatus,
      },
      showsResult: true,
    })
  }

  if (event.type === 'complete' || event.type === 'stored_row') {
    return applyScoreboardPaint(state, event)
  }

  if (event.type === 'error') {
    return {
      ...state,
      status: 'fetch_error',
      displayStatus: 'failure',
      summary: event.detail,
      isComplete: true,
      freshness: freshnessAfterSettle(state.freshness, { showsResult: false }),
    }
  }

  return state
}

