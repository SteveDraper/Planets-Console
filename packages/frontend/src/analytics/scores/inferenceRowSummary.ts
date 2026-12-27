import type { ScoresInferenceRowDetail, ScoresInferenceSolution } from '../../api/bff'
import type { PlayerNames } from '../../lib/playerNames'
import { solutionActionLabel } from './solutionActionLabel'
import { multipliedLabel } from './solutionLineItemDisplayOrder'

function solutionBrief(solution: ScoresInferenceSolution, playerNames: PlayerNames): string {
  const parts = [
    ...solution.actions.map((action) =>
      multipliedLabel(action.count, solutionActionLabel(action, playerNames.short))
    ),
    ...(solution.shipBuilds ?? []).map((build) => multipliedLabel(build.count, build.label)),
  ]
  return parts.length > 0 ? parts.join('; ') : 'no actions'
}

function alternativesSuffix(alternativeCount: number): string {
  if (alternativeCount === 0) {
    return ''
  }
  return alternativeCount === 1 ? '; 1 alternative' : `; ${alternativeCount} alternatives`
}

/** The row's one-line summary: its best solution when it is solved, else Core's summary text. */
export function inferenceRowSummary(
  detail: ScoresInferenceRowDetail,
  playerNames: PlayerNames
): string {
  const isSolved =
    detail.displayStatus === 'success' &&
    (detail.status === 'exact' || detail.status === 'time_limited') &&
    detail.solutions.length > 0
  if (!isSolved) {
    return detail.summary
  }
  const [best, ...alternatives] = detail.solutions
  return `Best: ${solutionBrief(best, playerNames)}${alternativesSuffix(alternatives.length)}`
}
