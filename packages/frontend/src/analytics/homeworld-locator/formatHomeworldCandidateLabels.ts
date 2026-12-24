/**
 * Shared homeworld candidate confidence and owner-slot display labels.
 * Table UI uses Title Case; planet hover uses lowercase.
 */

import { playerIdForPerspectiveOrdinal, type PerspectiveRow } from '../../lib/gameInfoShell'
import type { PlayerNames } from '../../lib/playerNames'
import { CONFIDENCE_DEFINITE } from './constants'
import type { HomeworldCandidateRecord } from './wireSchema'

export type HomeworldCandidateLabelCasing = 'title' | 'lower'

export type FormatHomeworldCandidateConfidenceLabelOptions = {
  casing?: HomeworldCandidateLabelCasing
  /**
   * When true, fold locationAsserted into the label (sidebar Confidence cell).
   * Ownership-only assertedCue must not read as a homeworld pin. Hover keeps
   * asserted as a separate token.
   */
  includeAsserted?: boolean
}

type CandidateConfidenceFields = Pick<
  HomeworldCandidateRecord,
  'confidenceTier' | 'isMostProbable' | 'locationAsserted'
>

const CONFIDENCE_LABELS = {
  definite: { title: 'Definite', lower: 'definite' },
  possible: { title: 'Possible', lower: 'possible' },
  possibleMostProbable: {
    title: 'Possible (most probable)',
    lower: 'possible (most probable)',
  },
  possibleMostProbableAsserted: {
    title: 'Possible (most probable, asserted)',
    lower: 'possible (most probable, asserted)',
  },
} as const

/** Base confidence tier label for a homeworld candidate row. */
export function formatHomeworldCandidateConfidenceLabel(
  row: CandidateConfidenceFields,
  options: FormatHomeworldCandidateConfidenceLabelOptions = {}
): string {
  const casing = options.casing ?? 'title'
  const includeAsserted = options.includeAsserted ?? false

  let label: string
  if (row.confidenceTier === CONFIDENCE_DEFINITE) {
    label = CONFIDENCE_LABELS.definite[casing]
  } else if (row.isMostProbable) {
    label = CONFIDENCE_LABELS.possibleMostProbable[casing]
  } else {
    label = CONFIDENCE_LABELS.possible[casing]
  }

  if (includeAsserted && row.locationAsserted === true) {
    if (row.isMostProbable && row.confidenceTier !== CONFIDENCE_DEFINITE) {
      return CONFIDENCE_LABELS.possibleMostProbableAsserted[casing]
    }
    return `${label} (asserted)`
  }

  return label
}

export type FormatHomeworldCandidateOwnerSlotLabelOptions = {
  casing?: HomeworldCandidateLabelCasing
}

/**
 * Owner label for a homeworld candidate or sector, from the owner's perspective slot.
 * ``Slot N`` stands in only for a slot outside the roster.
 */
export function formatHomeworldCandidateOwnerSlotLabel(
  perspective: number | null,
  roster: readonly PerspectiveRow[],
  playerNames: PlayerNames,
  options: FormatHomeworldCandidateOwnerSlotLabelOptions = {}
): string {
  const casing = options.casing ?? 'title'

  if (perspective == null) {
    return casing === 'title' ? 'Orphan' : 'orphan'
  }

  const playerId = playerIdForPerspectiveOrdinal(roster, perspective)
  if (playerId != null) {
    return playerNames.full(playerId)
  }

  const slotWord = casing === 'title' ? 'Slot' : 'slot'
  return `${slotWord} ${perspective}`
}
