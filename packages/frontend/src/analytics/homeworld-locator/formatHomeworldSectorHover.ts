/**
 * Client-side hover copy for homeworld sector region overlays.
 * Core emits structured facts only; English templates live here.
 */

import type {
  MapRegionOverlay,
  MapRegionPossibleOwner,
} from '../../api/mapRegionOverlayTypes'
import type { PerspectiveRow } from '../../lib/gameInfoShell'
import type { PlayerNames } from '../../lib/playerNames'
import { formatHomeworldCandidateOwnerSlotLabel } from './formatHomeworldCandidateLabels'
import {
  formatHomeworldOwnershipInferenceSummary,
  uniqueOwnershipWinningStrength,
} from './formatHomeworldOwnershipInference'
import { isHomeworldSectorOverlay } from './homeworldSectorIndex'

/** Ownership-evidence hover parts: the single owner, or the ambiguous contenders. */
function ownershipEvidenceParts(
  overlay: MapRegionOverlay,
  roster: readonly PerspectiveRow[],
  playerNames: PlayerNames
): string[] {
  const possibleOwners = overlay.possibleOwners ?? []
  if (possibleOwners.length === 0) return []

  const isUniqueOwner = possibleOwners.length === 1
  const winningStrength = uniqueOwnershipWinningStrength(
    possibleOwners,
    overlay.ownershipWinningStrength
  )
  const ownerDisplay = (owner: MapRegionPossibleOwner): string => {
    const label = formatHomeworldCandidateOwnerSlotLabel(owner.ownerSlot, roster, playerNames, {
      casing: 'lower',
    })
    const inference = formatHomeworldOwnershipInferenceSummary(owner, {
      winningStrength,
      // Ambiguous contenders must not inherit legacy unique-owner ship→definite.
      allowLegacyShipDefinite: isUniqueOwner,
    })
    return inference != null ? `${label} · ${inference}` : label
  }

  if (isUniqueOwner) {
    const ownerPrefix = overlay.isPinned ? 'player' : 'homeworld owner'
    return [`${ownerPrefix}: ${ownerDisplay(possibleOwners[0]!)}`]
  }
  return ['ambiguous', `homeworld owners: ${possibleOwners.map(ownerDisplay).join(', ')}`]
}

/** Format one homeworld-sector overlay into a tooltip line, or null if not applicable. */
export function formatHomeworldSectorHoverLine(
  overlay: MapRegionOverlay,
  roster: readonly PerspectiveRow[],
  playerNames: PlayerNames
): string | null {
  if (!isHomeworldSectorOverlay(overlay)) return null
  if (overlay.status === 'error') return 'no candidates'

  const parts = ownershipEvidenceParts(overlay, roster, playerNames)
  if (overlay.status === 'incomplete') {
    parts.push('incomplete scan')
  }
  const count = overlay.candidateCount ?? 0
  parts.push(count === 1 ? '1 candidate homeworld' : `${count} candidate homeworlds`)
  return parts.join(' · ')
}
