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

function getSettingBody<TBody>(route: GameRoute, gameId: string): Promise<TBody> {
  return requestSettingBody('GET', route, gameId)
}

function putSettingBody<TBody>(route: GameRoute, gameId: string, body: TBody): Promise<TBody> {
  return requestSettingBody('PUT', route, gameId, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
}

type BackfillEarlierTurnsBody = components['schemas']['BackfillEarlierTurnsBody']

const BACKFILL_EARLIER_TURNS_ROUTE = '/games/{game_id}/backfill-earlier-turns'

/** Game-wide Backfill earlier turns choice. The server reads a missing record as false. */
export const BACKFILL_EARLIER_TURNS_SETTING: PerGameSettingSpec<boolean> = {
  queryKeyName: 'backfillEarlierTurns',
  async fetch(gameId) {
    const body = await getSettingBody<BackfillEarlierTurnsBody>(
      BACKFILL_EARLIER_TURNS_ROUTE,
      gameId
    )
    return body.backfillEarlierTurns
  },
  async save(gameId, value) {
    const body = await putSettingBody<BackfillEarlierTurnsBody>(
      BACKFILL_EARLIER_TURNS_ROUTE,
      gameId,
      { backfillEarlierTurns: value }
    )
    return body.backfillEarlierTurns
  },
}
