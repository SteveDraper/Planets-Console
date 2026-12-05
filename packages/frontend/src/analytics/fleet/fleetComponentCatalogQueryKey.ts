import type { AnalyticShellScope } from '../../api/bff'
import { analyticQueryKey } from '../../lib/analyticScopeKey'
import { FLEET_ANALYTIC_ID } from '../mapAnalyticIds'

export function fleetComponentCatalogQueryKey(analyticScope: AnalyticShellScope | null) {
  return analyticQueryKey(analyticScope, FLEET_ANALYTIC_ID, 'component-catalog', analyticScope)
}
