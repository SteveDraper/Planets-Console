import {
  bffRequest,
  type AnalyticShellScope,
} from '../../api/bff'
import { throwBffHttpErrorFromResponse } from '../../api/bffHttpError'
import type { components } from '../../api/schema-analytics'
import { HOMEWORLD_LOCATOR_ANALYTIC_ID } from './constants'
import {
  parseHomeworldLocatorPayload,
  type HomeworldLocatorPayload,
} from './wireSchema'

export type HomeworldAssertionRequest =
  components['schemas']['HomeworldAssertionRequest']

function homeworldScopeQuery(scope: AnalyticShellScope): string {
  const params = new URLSearchParams({
    gameId: scope.gameId,
    turn: String(scope.turn),
    perspective: String(scope.perspective),
  })
  const username = scope.username?.trim()
  if (username) {
    params.set('username', username)
  }
  return `?${params.toString()}`
}

async function fetchHomeworldLocator(
  view: 'table' | 'map',
  scope: AnalyticShellScope
): Promise<HomeworldLocatorPayload> {
  const path = `/bff/analytics/${encodeURIComponent(HOMEWORLD_LOCATOR_ANALYTIC_ID)}/${view}`
  const qs = homeworldScopeQuery(scope)
  const endpointLabel = `GET ${path}`
  const response = await bffRequest(
    { path: `${path}${qs}`, gameId: scope.gameId },
    { cache: 'no-store' },
    endpointLabel
  )
  if (!response.ok) {
    await throwBffHttpErrorFromResponse(response, endpointLabel)
  }
  const raw: unknown = await response.json()
  const parsed = parseHomeworldLocatorPayload(raw)
  if (parsed == null) {
    throw new Error(`${endpointLabel}: invalid homeworld locator payload`)
  }
  return parsed
}

export function fetchHomeworldLocatorTable(
  scope: AnalyticShellScope
): Promise<HomeworldLocatorPayload> {
  return fetchHomeworldLocator('table', scope)
}

export function fetchHomeworldLocatorMap(
  scope: AnalyticShellScope
): Promise<HomeworldLocatorPayload> {
  return fetchHomeworldLocator('map', scope)
}

async function parseHomeworldMutationResponse(
  response: Response,
  endpointLabel: string
): Promise<HomeworldLocatorPayload> {
  if (!response.ok) {
    await throwBffHttpErrorFromResponse(response, endpointLabel)
  }
  const raw: unknown = await response.json()
  const parsed = parseHomeworldLocatorPayload(raw)
  if (parsed == null) {
    throw new Error(`${endpointLabel}: invalid homeworld locator payload`)
  }
  return parsed
}

/** Upsert or revoke a location/ownership homeworld assertion. */
export async function postHomeworldLocatorAssertion(
  scope: AnalyticShellScope,
  body: HomeworldAssertionRequest
): Promise<HomeworldLocatorPayload> {
  const path = `/bff/analytics/${encodeURIComponent(HOMEWORLD_LOCATOR_ANALYTIC_ID)}/assertions`
  const qs = homeworldScopeQuery(scope)
  const endpointLabel = `POST ${path}`
  const response = await bffRequest(
    { path: `${path}${qs}`, gameId: scope.gameId },
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    },
    endpointLabel
  )
  return parseHomeworldMutationResponse(response, endpointLabel)
}

/** Wipe machine homeworld state and rebuild via ensure (asserts preserved). */
export async function postHomeworldLocatorRefresh(
  scope: AnalyticShellScope
): Promise<HomeworldLocatorPayload> {
  const path = `/bff/analytics/${encodeURIComponent(HOMEWORLD_LOCATOR_ANALYTIC_ID)}/refresh`
  const qs = homeworldScopeQuery(scope)
  const endpointLabel = `POST ${path}`
  const response = await bffRequest(
    { path: `${path}${qs}`, gameId: scope.gameId },
    { method: 'POST' },
    endpointLabel
  )
  return parseHomeworldMutationResponse(response, endpointLabel)
}

export type FleetAgeRefetchCheck =
  components['schemas']['FleetAgeRefetchCheckResponse']

/**
 * Whether the aggregate the map shows at `scope.turn` is fleet-age stale, judged
 * from the `fleetAgeObservedGeneration` it was served with (null: answer only the
 * clock generation). Does not ensure.
 */
export async function fetchHomeworldFleetAgeRefetch(
  scope: Pick<AnalyticShellScope, 'gameId' | 'turn' | 'perspective'>,
  fleetAgeObservedGeneration: number | null
): Promise<FleetAgeRefetchCheck> {
  const params = new URLSearchParams({
    gameId: scope.gameId,
    turn: String(scope.turn),
    perspective: String(scope.perspective),
  })
  if (fleetAgeObservedGeneration != null) {
    params.set('fleetAgeObservedGeneration', String(fleetAgeObservedGeneration))
  }
  const path = `/bff/analytics/${encodeURIComponent(HOMEWORLD_LOCATOR_ANALYTIC_ID)}/fleet-age-refetch`
  const endpointLabel = `GET ${path}`
  const response = await bffRequest(
    { path: `${path}?${params.toString()}`, gameId: scope.gameId },
    { cache: 'no-store' },
    endpointLabel
  )
  if (!response.ok) {
    await throwBffHttpErrorFromResponse(response, endpointLabel)
  }
  return response.json()
}
