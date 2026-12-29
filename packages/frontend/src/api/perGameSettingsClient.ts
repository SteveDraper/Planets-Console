import { bffRequest } from './bff'
import { throwBffHttpErrorFromResponse } from './bffHttpError'
import type { components, paths } from './schema-games'

/** How the SPA caches, reads and saves one setting the server stores per game. */
export type PerGameSettingSpec<T> = {
  queryKeyName: string
  fetch(gameId: string): Promise<T>
  /** Resolves to the value the server stored. */
  save(gameId: string, value: T): Promise<T>
}

type GameRoute = Extract<keyof paths, `/games/{game_id}/${string}`>

async function requestSettingBody<TBody>(
  method: 'GET' | 'PUT',
  route: GameRoute,
  gameId: string,
  init?: RequestInit
): Promise<TBody> {
  const path = `/bff${route.replace('{game_id}', encodeURIComponent(gameId))}`
  const endpointLabel = `${method} ${path}`
  const r = await bffRequest({ path, gameId }, init, endpointLabel)
  if (!r.ok) {
    await throwBffHttpErrorFromResponse(r, endpointLabel)
  }
  return r.json()
}

/** A setting whose route reads and writes one body, `TBody`, that wraps its value. */
function perGameSettingSpec<T, TBody>({
  queryKeyName,
  route,
  toBody,
  toValue,
}: {
  queryKeyName: string
  route: GameRoute
  toBody: (value: T) => TBody
  toValue: (body: TBody) => T
}): PerGameSettingSpec<T> {
  return {
    queryKeyName,
    async fetch(gameId) {
      return toValue(await requestSettingBody<TBody>('GET', route, gameId))
    },
    async save(gameId, value) {
      const storedBody = await requestSettingBody<TBody>('PUT', route, gameId, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(toBody(value)),
      })
      return toValue(storedBody)
    },
  }
}

/** Game-wide Backfill earlier turns choice. The server reads a missing record as false. */
export const BACKFILL_EARLIER_TURNS_SETTING = perGameSettingSpec<
  boolean,
  components['schemas']['BackfillEarlierTurnsBody']
>({
  queryKeyName: 'backfillEarlierTurns',
  route: '/games/{game_id}/backfill-earlier-turns',
  toBody: (backfillEarlierTurns) => ({ backfillEarlierTurns }),
  toValue: (body) => body.backfillEarlierTurns,
})

export type SearchEffortLevel = components['schemas']['SearchEffortLevel']

/** Game-wide search effort level. The server reads a missing record as Balanced. */
export const SEARCH_EFFORT_LEVEL_SETTING = perGameSettingSpec<
  SearchEffortLevel,
  components['schemas']['SearchEffortLevelBody']
>({
  queryKeyName: 'searchEffortLevel',
  route: '/games/{game_id}/search-effort-level',
  toBody: (searchEffortLevel) => ({ searchEffortLevel }),
  toValue: (body) => body.searchEffortLevel,
})
