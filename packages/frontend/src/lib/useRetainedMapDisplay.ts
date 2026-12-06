import { useState } from 'react'
import type { CombinedMapData } from '../api/bff'
import {
  deriveMapShellView,
  hasDisplayableMapData,
  type MapFrame,
  type MapShellView,
} from './mapDisplayRetention'

export type MapDisplayRetentionKey = {
  gameId: string
  perspective: number
  mapIdsKey: string
}

export type UseRetainedMapDisplayInput = {
  /**
   * Live combined map. Must keep its identity across renders while its content is unchanged
   * (as a TanStack `useQueries` `combine` result does): retention is adjusted during render,
   * and a fresh object on every render would re-render without end.
   */
  combined: CombinedMapData | null | undefined
  gameId: string | null
  perspective: number | null
  mapIds: readonly string[]
  turnDataReady: boolean
  turnEnsurePending: boolean
  mapPending: boolean
  mapHasError: boolean
  mapHasAnyData: boolean
  mapError: unknown
}

export type UseRetainedMapDisplayResult = {
  mapShellView: MapShellView
}

type RetainedMapDisplay = {
  key: MapDisplayRetentionKey | null
  data: CombinedMapData | null
}

function mapIdsRetentionKey(mapIds: readonly string[]): string {
  return mapIds.join('\0')
}

function mapDisplayRetentionKey(
  gameId: string | null,
  perspective: number | null,
  mapIds: readonly string[]
): MapDisplayRetentionKey | null {
  if (gameId == null || perspective == null) {
    return null
  }
  return { gameId, perspective, mapIdsKey: mapIdsRetentionKey(mapIds) }
}

function retentionKeysEqual(
  a: MapDisplayRetentionKey | null,
  b: MapDisplayRetentionKey | null
): boolean {
  return (
    a?.gameId === b?.gameId &&
    a?.perspective === b?.perspective &&
    a?.mapIdsKey === b?.mapIdsKey
  )
}

function deriveMapFrame(
  liveCombined: CombinedMapData | null | undefined,
  retainedForCurrentKey: CombinedMapData | null
): MapFrame {
  if (liveCombined != null && hasDisplayableMapData(liveCombined)) {
    return { source: 'live', data: liveCombined }
  }
  if (retainedForCurrentKey != null && hasDisplayableMapData(retainedForCurrentKey)) {
    return { source: 'retained', data: retainedForCurrentKey }
  }
  return { source: 'none' }
}

/**
 * Retains the last displayable combined map while map queries reload.
 * Clears when game id, perspective, or fetched map analytic set changes; retains across turn steps.
 */
export function useRetainedMapDisplay({
  combined,
  gameId,
  perspective,
  mapIds,
  turnDataReady,
  turnEnsurePending,
  mapPending,
  mapHasError,
  mapHasAnyData,
  mapError,
}: UseRetainedMapDisplayInput): UseRetainedMapDisplayResult {
  const [retained, setRetained] = useState<RetainedMapDisplay>({ key: null, data: null })

  const currentKey = mapDisplayRetentionKey(gameId, perspective, mapIds)
  const retentionKeyMatches = retentionKeysEqual(currentKey, retained.key)
  const retainedForCurrentKey = retentionKeyMatches ? retained.data : null

  // Adjusted during render so a key change never paints another viewpoint's retained map.
  const nextRetainedData =
    combined != null && hasDisplayableMapData(combined) ? combined : retainedForCurrentKey
  if (!retentionKeyMatches || nextRetainedData !== retained.data) {
    setRetained({ key: currentKey, data: nextRetainedData })
  }

  const frame = deriveMapFrame(combined, retainedForCurrentKey)
  const hasAnalyticScope = gameId != null && perspective != null
  const mapShellView = deriveMapShellView({
    frame,
    hasAnalyticScope,
    turnDataReady,
    turnEnsurePending,
    mapPending,
    mapHasError,
    mapHasAnyData,
    mapError,
  })

  return { mapShellView }
}
