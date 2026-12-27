import { inferenceActionDisplayRank, isComboActionId } from './inferenceActionFamily'
import type { MilitaryScoreLineItem } from './inferenceConstraints'

/** Player-facing row order within a solution action table. */
export function solutionLineItemDisplayRank(actionId: string): number {
  return inferenceActionDisplayRank(actionId)
}

/** ``2x Freighter``; a count of 1 leaves the label bare. */
export function multipliedLabel(count: number, label: string): string {
  return count > 1 ? `${count}x ${label}` : label
}

/** ``label`` with the line's count; aggregates use brackets, multi-copy ships use ``Nx``. */
export function formatSolutionLineItemLabel(line: MilitaryScoreLineItem, label: string): string {
  return isComboActionId(line.actionId)
    ? multipliedLabel(line.count, label)
    : `${label} (${line.count})`
}

export function sortSolutionLineItemsForDisplay(
  lineItems: MilitaryScoreLineItem[]
): MilitaryScoreLineItem[] {
  return [...lineItems]
    .map((line, index) => ({ line, index }))
    .sort((left, right) => {
      const rankDiff =
        solutionLineItemDisplayRank(left.line.actionId) -
        solutionLineItemDisplayRank(right.line.actionId)
      return rankDiff !== 0 ? rankDiff : left.index - right.index
    })
    .map(({ line }) => line)
}
