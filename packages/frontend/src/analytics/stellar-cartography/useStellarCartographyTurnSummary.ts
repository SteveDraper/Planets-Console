import { useQuery } from '@tanstack/react-query'
import {
  fetchStellarCartographyTurnSummary,
  type AnalyticShellScope,
} from '../../api/bff'
import { analyticQueryKey } from '../../lib/analyticScopeKey'
import { STELLAR_CARTOGRAPHY_ANALYTIC_ID } from '../mapAnalyticIds'

export function stellarCartographyTurnSummaryQueryKey(analyticScope: AnalyticShellScope | null) {
  return analyticQueryKey(analyticScope, STELLAR_CARTOGRAPHY_ANALYTIC_ID, 'summary', analyticScope)
}

export function useStellarCartographyTurnSummary({
  analyticScope,
  turnDataReady,
  ionStormsGate,
}: {
  analyticScope: AnalyticShellScope | null
  turnDataReady: boolean
  ionStormsGate: boolean
}) {
  return useQuery({
    queryKey: stellarCartographyTurnSummaryQueryKey(analyticScope),
    queryFn: () => fetchStellarCartographyTurnSummary(analyticScope!),
    enabled: turnDataReady && analyticScope != null && ionStormsGate,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  })
}
