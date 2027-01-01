import { useQuery } from '@tanstack/react-query'
import type { AnalyticShellScope } from '../../api/bff'
import { ALWAYS_AVAILABLE_VISIBILITY_REGION_KINDS, type VisibilityRegionKind } from './kinds'
import { visibilityMapQuerySpec } from './mapAnalytic'

/**
 * The region kinds to offer controls for. Only reads what the map layer fetched, and
 * never requests anything. Keeps the last answer for the same game while a turn loads.
 */
export function useAvailableVisibilityKinds(
  analyticScope: AnalyticShellScope | null
): readonly VisibilityRegionKind[] {
  const { data } = useQuery({
    ...visibilityMapQuerySpec(analyticScope, false),
    placeholderData: (previousData, previousQuery) =>
      previousQuery?.queryKey[1] === analyticScope?.gameId ? previousData : undefined,
  })
  return data?.availableRegionKinds ?? ALWAYS_AVAILABLE_VISIBILITY_REGION_KINDS
}
