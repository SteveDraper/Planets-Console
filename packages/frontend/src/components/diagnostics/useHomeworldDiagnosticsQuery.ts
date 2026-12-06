import { skipToken, useQuery } from '@tanstack/react-query'
import type { AnalyticShellScope } from '../../api/bff'
import {
  fetchLayoutPriorReports,
  type LayoutPriorReportsResponse,
} from '../../api/bffLayoutPriorDiagnostics'
import { analyticScopeKey } from '../../lib/analyticScopeKey'

/** True when the snapshot holds any report or ensure failure worth showing or copying. */
export function hasAnyHomeworldDiagnostics(snapshot: LayoutPriorReportsResponse): boolean {
  return (
    snapshot.reports.length > 0 ||
    snapshot.evidenceRefineReports.length > 0 ||
    snapshot.baselineReports.length > 0 ||
    snapshot.ensureFailures.length > 0
  )
}

/**
 * Homeworld layout-prior and evidence-refine diagnostics for a shell scope. Always stale, so
 * each mount (modal open, tab selected) reloads the reports.
 */
export function useHomeworldDiagnosticsQuery(scope: AnalyticShellScope | null, enabled: boolean) {
  return useQuery({
    queryKey: ['diagnostics', 'homeworlds', scope == null ? null : analyticScopeKey(scope)],
    queryFn: enabled && scope != null ? () => fetchLayoutPriorReports(scope) : skipToken,
    staleTime: 0,
    retry: false,
  })
}
