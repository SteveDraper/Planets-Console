import type * as bff from '../../api/bff'
import type { AnalyticShellScope } from '../../api/bff'
import type { InferenceStreamEvent } from '../../api/inferenceStreamEventSchema'
import type { ScoresTableData } from './scoresTableData'

export type StreamHandlers = Parameters<typeof bff.fetchScoresTableInferenceStream>[2]

export const scope: AnalyticShellScope = {
  gameId: '628580',
  turn: 111,
  perspective: 1,
}

export const tableData: ScoresTableData = {
  analyticId: 'scores',
  includeBuildInference: true,
  columns: ['Planets', 'Build inference'],
  rows: [['12'], ['7']],
  rowPlayerIds: [8, 9],
  inferenceByRow: [{ playerId: 8 }, { playerId: 9 }],
}

/** A one-row Scores table response without build inference. */
export function scoresTableResponse(overrides: Partial<ScoresTableData> = {}): ScoresTableData {
  return {
    analyticId: 'scores',
    columns: ['Planets'],
    rows: [['12']],
    rowPlayerIds: [1],
    ...overrides,
  }
}

export function delay(ms: number): Promise<void> {
  return new Promise((resolve) => {
    setTimeout(resolve, ms)
  })
}

export function emitComplete(
  onEvent: StreamHandlers['onEvent'],
  playerId: number,
  summary: string,
  diagnostics?: Record<string, unknown>
): void {
  onEvent({
    type: 'complete',
    playerId,
    status: 'exact',
    displayStatus: 'success',
    summary,
    solutionCount: 1,
    isComplete: true,
    ...(diagnostics != null ? { diagnostics } : {}),
  })
}

export function emitGlobalPause(
  onEvent: StreamHandlers['onEvent'],
  paused: boolean
): void {
  onEvent({ type: 'globalPause', paused } satisfies InferenceStreamEvent)
}
