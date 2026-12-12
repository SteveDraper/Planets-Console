import { useQuery, type QueryClient } from '@tanstack/react-query'
import type { AnalyticShellScope } from '../../api/bff'
import { fetchHomeworldFleetAgeRefetch, type FleetAgeRefetchCheck } from './api'
import { HOMEWORLD_LOCATOR_ANALYTIC_ID } from './constants'
import {
  homeworldLocatorMapQueryKey,
  readHomeworldLocatorMapServed,
  type HomeworldLocatorMapServed,
} from './mapAnalytic'
import { analyticQueryKey } from '../../lib/analyticScopeKey'
import { useShellStore } from '../../stores/shell'

/**
 * Poll while the locator is enabled in map mode, the only mode that shows its layer. The map
 * query's own fetch checks staleness, so a map shown again after tabular mode starts fresh.
 */
export const HOMEWORLD_FLEET_AGE_REFETCH_INTERVAL_MS = 2000

/** Last fleet-age change clock generation the poll got back; null before the first answer. */
type FleetAgeRefetchPoll = {
  generation: number | null
}

function sameServed(a: HomeworldLocatorMapServed, b: HomeworldLocatorMapServed): boolean {
  if (a.kind === 'aggregate' && b.kind === 'aggregate') {
    return a.fleetAgeObservedGeneration === b.fleetAgeObservedGeneration
  }
  return a.kind === b.kind
}

/**
 * Whether the map entry should refetch after `check` answered for what it showed as `served`.
 * A served aggregate refetches when it is stale. An unserved map entry has no aggregate to judge,
 * so it refetches only when the clock generation moved since the previous answer; a failing
 * ensure is not retried on every poll.
 */
export function mapRefetchesAfterFleetAgeCheck(input: {
  served: HomeworldLocatorMapServed
  check: FleetAgeRefetchCheck
  previousGeneration: number | null
}): boolean {
  if (input.served.kind === 'aggregate') return input.check.isStale
  if (input.served.kind === 'unserved') {
    return (
      input.previousGeneration != null && input.check.generation !== input.previousGeneration
    )
  }
  return false
}

export function homeworldFleetAgeRefetchQueryKey(
  scope: Pick<AnalyticShellScope, 'gameId' | 'turn' | 'perspective'> | null,
) {
  return analyticQueryKey(
    scope,
    HOMEWORLD_LOCATOR_ANALYTIC_ID,
    'fleet-age-refetch',
    scope?.perspective ?? null,
    scope?.turn ?? null,
  )
}

/**
 * One poll: read what the map entry shows, ask whether it is fleet-age stale, and invalidate
 * the map entry when it should refetch. Runs inside the poll's `queryFn`, so an identical
 * repeated answer still invalidates once the map is idle. A map fetch already in flight is
 * left alone (the next poll asks about what it served), and a map entry that changed while
 * the check was in flight is not invalidated for an answer about what it showed before.
 */
async function pollFleetAgeRefetch(
  client: QueryClient,
  analyticScope: AnalyticShellScope,
  previous: FleetAgeRefetchPoll | undefined,
): Promise<FleetAgeRefetchPoll> {
  const served = readHomeworldLocatorMapServed(client, analyticScope)
  if (served.kind === 'noAggregate') {
    return previous ?? { generation: null }
  }
  const check = await fetchHomeworldFleetAgeRefetch(
    analyticScope,
    served.kind === 'aggregate' ? served.fleetAgeObservedGeneration : null,
  )
  const mapKey = homeworldLocatorMapQueryKey(analyticScope)
  if (
    mapRefetchesAfterFleetAgeCheck({
      served,
      check,
      previousGeneration: previous?.generation ?? null,
    }) &&
    client.isFetching({ queryKey: mapKey, exact: true }) === 0 &&
    sameServed(served, readHomeworldLocatorMapServed(client, analyticScope))
  ) {
    void client.invalidateQueries({ queryKey: mapKey, exact: true }, { cancelRefetch: false })
  }
  return { generation: check.generation }
}

export function useHomeworldFleetAgeRefetch(
  analyticScope: AnalyticShellScope | null,
  enabled: boolean,
): undefined {
  const isMapShown = useShellStore((s) => s.viewMode === 'map')
  useQuery({
    queryKey: homeworldFleetAgeRefetchQueryKey(analyticScope),
    enabled: enabled && isMapShown && analyticScope != null,
    refetchInterval: HOMEWORLD_FLEET_AGE_REFETCH_INTERVAL_MS,
    queryFn: ({ client, queryKey }) => {
      if (analyticScope == null) {
        throw new Error('fleet-age refetch requires a shell scope')
      }
      return pollFleetAgeRefetch(
        client,
        analyticScope,
        client.getQueryData<FleetAgeRefetchPoll>(queryKey),
      )
    },
  })
}
