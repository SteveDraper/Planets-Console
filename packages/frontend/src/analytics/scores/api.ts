import type { AnalyticShellScope } from '../../api/bff'
import { analyticQueryKey } from '../../lib/analyticScopeKey'

export const SCORES_ANALYTIC_ID = 'scores'

/** Wire query names for Scores table GETs. */
export const SCORES_QUERY_WIRE = {
  includeBuildInference: 'includeBuildInference',
} as const

/** Query parameters for the Scores table analytic (BFF forwards to Core). */
export type ScoresTableParams = {
  includeBuildInference: boolean
}

export function appendScoresTableQueryParams(
  params: URLSearchParams,
  scoresParams: ScoresTableParams
): void {
  if (scoresParams.includeBuildInference) {
    params.set(SCORES_QUERY_WIRE.includeBuildInference, 'true')
  }
}

/** Full TanStack Query key for the Scores table GET (shared by TableTile and availability). */
export function scoresAnalyticTableQueryKey(
  analyticScope: AnalyticShellScope | null,
  scoresParams: ScoresTableParams
) {
  return analyticQueryKey(
    analyticScope,
    SCORES_ANALYTIC_ID,
    'table',
    analyticScope,
    scoresParams.includeBuildInference
  )
}
