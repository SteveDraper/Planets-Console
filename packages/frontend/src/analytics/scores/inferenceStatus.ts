import type { ScoresInferenceRowDetail } from '../../api/bff'
import type { PlayerNames } from '../../lib/playerNames'
import {
  fleetTorpInputAccessibleLabel,
  fleetTorpInputAppendsToInferenceAccessibleLabel,
  readFleetTorpInputStatusFromDetail,
} from './fleetTorpInputStatus'
import { inferenceRowSummary } from './inferenceRowSummary'
import {
  isCompleteShipFirstResidualList,
  shipFirstResidualAccessibleLabel,
} from './shipFirstFamilyChrome'
import { uncharacterizedRosterAccessibleLabel } from './uncharacterizedRosterChrome'

export type InferenceDisplayStatus = ScoresInferenceRowDetail['displayStatus']

function baseInferenceAccessibleLabel(
  detail: ScoresInferenceRowDetail,
  playerNames: PlayerNames
): string {
  if (detail.displayStatus === 'success') {
    const summary = inferenceRowSummary(detail, playerNames)
    if (!detail.isComplete && detail.solutionCount > 0) {
      return `${summary || 'Held explanations'}; search continuing`
    }
    return summary || 'Feasible build explanation found'
  }
  if (detail.displayStatus === 'pending') {
    return detail.summary || 'Build inference in progress'
  }
  if (detail.displayStatus === 'paused') {
    return detail.summary || 'Build inference paused'
  }
  if (detail.displayStatus === 'stopped') {
    return detail.summary || 'Build inference halted'
  }
  if (detail.displayStatus === 'skipped') {
    return detail.summary || 'Build inference skipped'
  }
  if (
    detail.displayStatus === 'moderate_residual' ||
    detail.displayStatus === 'mine_score_residual'
  ) {
    if (isCompleteShipFirstResidualList(detail)) {
      return shipFirstResidualAccessibleLabel(detail)
    }
    return detail.summary || 'Build inference leftover'
  }
  if (detail.displayStatus === 'uncharacterized_roster') {
    return uncharacterizedRosterAccessibleLabel(detail)
  }
  return detail.summary || 'No build inference result'
}

function combineInferenceAccessibleLabel(
  inferenceLabel: string,
  detail: ScoresInferenceRowDetail
): string {
  const fleetStatus = readFleetTorpInputStatusFromDetail(detail)
  if (fleetStatus == null || !fleetTorpInputAppendsToInferenceAccessibleLabel(fleetStatus)) {
    return inferenceLabel
  }
  return `${inferenceLabel}. ${fleetTorpInputAccessibleLabel(fleetStatus)}`
}

export function inferenceAccessibleLabel(
  detail: ScoresInferenceRowDetail,
  playerNames: PlayerNames
): string {
  return combineInferenceAccessibleLabel(baseInferenceAccessibleLabel(detail, playerNames), detail)
}

export function canOpenInferenceDetail(detail: ScoresInferenceRowDetail): boolean {
  if (detail.displayStatus === 'skipped') {
    return false
  }
  if (
    (detail.displayStatus === 'success' || detail.displayStatus === 'paused') &&
    detail.solutionCount > 0
  ) {
    return true
  }
  return (
    detail.isComplete &&
    (detail.displayStatus === 'failure' ||
      detail.displayStatus === 'stopped' ||
      detail.displayStatus === 'moderate_residual' ||
      detail.displayStatus === 'mine_score_residual' ||
      detail.displayStatus === 'uncharacterized_roster')
  )
}

export function isIncompleteInferenceRow(detail: ScoresInferenceRowDetail): boolean {
  if (detail.isComplete) {
    return false
  }
  return (
    detail.displayStatus === 'pending' ||
    detail.displayStatus === 'paused' ||
    detail.displayStatus === 'success'
  )
}

export function isActivelySearchingInference(detail: ScoresInferenceRowDetail): boolean {
  if (detail.isComplete || detail.displayStatus === 'paused') {
    return false
  }
  return detail.displayStatus === 'pending' || detail.displayStatus === 'success'
}
