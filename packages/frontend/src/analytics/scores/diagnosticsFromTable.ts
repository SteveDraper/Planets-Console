import type { AnalyticShellScope, ScoresInferenceRowDetail, TableDataResponse } from '../../api/bff'
import { isScoresInferenceRowDetail } from '../../api/bff'
import type { PlayerNames } from '../../lib/playerNames'
import type { ScoresAnalyticDiagnostics } from '../../stores/analyticDiagnostics'
import { inferenceRowSummary } from './inferenceRowSummary'
import { isRecord } from './scoresWireParsers'

function readTurn(diagnostics: Record<string, unknown>): number | null {
  if (typeof diagnostics.turn === 'number') {
    return diagnostics.turn
  }
  const constraints = diagnostics.constraints
  if (isRecord(constraints) && typeof constraints.turn === 'number') {
    return constraints.turn
  }
  return null
}

function readSection(
  diagnostics: Record<string, unknown>,
  key: 'constraints' | 'actionCatalog' | 'solver'
): Record<string, unknown> | undefined {
  const direct = diagnostics[key]
  if (isRecord(direct)) {
    return direct
  }
  return undefined
}

function playerDiagnosticsFromRow(
  playerLabel: string,
  detail: ScoresInferenceRowDetail,
  rowIndex: number,
  playerNames: PlayerNames
): ScoresAnalyticDiagnostics['players'][number] | null {
  const diagnostics = isRecord(detail.diagnostics) ? detail.diagnostics : {}
  const turn = readTurn(diagnostics)
  if (turn == null) {
    return null
  }

  const playerId =
    typeof detail.playerId === 'number'
      ? detail.playerId
      : isRecord(diagnostics.constraints) && typeof diagnostics.constraints.playerId === 'number'
        ? diagnostics.constraints.playerId
        : -(rowIndex + 1)

  return {
    playerId,
    playerLabel,
    status: detail.status,
    summary: inferenceRowSummary(detail, playerNames),
    turn,
    constraints: readSection(diagnostics, 'constraints'),
    actionCatalog: readSection(diagnostics, 'actionCatalog'),
    solver: readSection(diagnostics, 'solver'),
    diagnostics,
    fleetTorpInputStatus: detail.fleetTorpInputStatus,
    fleetTorpOverlayBeliefSetTorpIds: detail.fleetTorpOverlayBeliefSetTorpIds,
  }
}

export function scoresDiagnosticsFromTable(
  data: TableDataResponse,
  scope: AnalyticShellScope,
  playerNames: PlayerNames
): ScoresAnalyticDiagnostics | null {
  if (data.analyticId !== 'scores' || data.includeBuildInference !== true) {
    return null
  }
  const inferenceByRow = data.inferenceByRow
  if (inferenceByRow == null) {
    return null
  }

  const players = data.rows.flatMap((row, rowIndex) => {
    const detail = inferenceByRow[rowIndex]
    if (detail == null || !isScoresInferenceRowDetail(detail)) {
      return []
    }
    const parsed = playerDiagnosticsFromRow(String(row[0] ?? ''), detail, rowIndex, playerNames)
    return parsed != null ? [parsed] : []
  })

  return {
    scope,
    capturedAt: new Date().toISOString(),
    includeBuildInference: true,
    players,
  }
}
