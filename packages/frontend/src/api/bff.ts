import { turnUsernamesByPlayerIdFromPayload } from '../lib/turnPlayerUsernames'
import { turnRelationsFromPayload, type TurnRelationEdge } from '../lib/turnRelations'
import { turnContentFingerprintFromPayload } from '../lib/turnContentFingerprint'
import { pendingBackfillWalkStop } from '../lib/backfillWalkStop'

import type { AnalyticFreshness } from '../analytics/analyticFreshness'
import {
  appendRegisteredMapQueryParams,
  appendRegisteredTableQueryParams,
} from '../analytics/shellAnalyticQueryParams'
import {
  parseFleetComponentCatalog,
  type FleetComponentCatalog,
} from '../analytics/fleet/fleetComponentCatalog'
import type {
  MilitaryScoreArithmetic,
  MilitaryScoreLineItem,
} from '../analytics/scores/inferenceConstraints'
import type {
  MapDataResponse,
  StellarCartographySampleResponse,
  StellarCartographyTurnSummaryResponse,
} from './bffCartographyTypes'
import { normalizeMapDataResponse } from './normalizeMapDataResponse'
import {
  parseLoadAllStreamEvent,
  type LoadAllProgressUpdate,
  type LoadAllStreamEvent,
  type LoadAllTurnsResponse,
} from './parseLoadAllStreamEvent'
import {
  parseInferenceStreamEvent,
  type InferenceStreamEvent,
} from './parseInferenceStreamEvent'
import {
  parseFleetTableStreamEvent,
  type FleetTableStreamEvent,
} from './parseFleetTableStreamEvent'
import type {
  FleetTorpInputStatus,
  InferenceDisplayStatus,
  LatticeSignature,
  UnknownLossLeftover,
} from './inferenceStreamEventSchema'
import { fetchAnalyticTableNdjsonStream } from './fetchAnalyticTableNdjsonStream'
import { readNdjsonStream } from './readNdjsonStream'
import type { components } from './schema-games'
import type { components as shellComponents } from './schema-shell'
import type { components as territoryMovieComponents } from './schema-territory-movie'
import {
  throwBffHttpError,
  throwBffHttpErrorFromResponse,
  withEndpointIfGeneric,
} from './bffHttpError'
import { sendBffRequest, type BffRequestTarget } from './bffSend'

export {
  BffHttpError,
  isCredentialRequiredError,
  isGenericServerErrorMessage,
  withEndpointIfGeneric,
} from './bffHttpError'

export type {
  ConnectionsFlareDepth,
  ConnectionsFlareMode,
  ConnectionsMapParams,
} from '../analytics/connections/api'

export type { ScoresTableParams } from '../analytics/scores/api'

export type {
  BlackHoleOverlayCircle,
  CartographyOverlayLayerId,
  CombinedMapData,
  DebrisDiskOverlayCircle,
  HomeworldMapMarkerDisplay,
  HomeworldMapMarkerWire,
  IllustrativeRouteStep,
  IonStormOverlayCircle,
  KnownMinefield,
  MapCell,
  MapDataResponse,
  MapEdge,
  MapNode,
  MapPlanetSnapshot,
  NebulaOverlayCircle,
  NormalWellMapCell,
  PlanetPairRoute,
  RouteMapWaypoint,
  NeutronClusterOverlayCircle,
  StarClusterOverlayCircle,
  StellarCartographyOverlayCircle,
  StellarCartographySampleEntry,
  StellarCartographySampleLayerId,
  StellarCartographySampleResponse,
  StellarCartographyTurnSummaryResponse,
  WormholeUnknownEntrance,
} from './bffCartographyTypes'

export { isStellarCartographySampleLayerId } from './bffCartographyTypes'
export { normalizeMapDataResponse } from './normalizeMapDataResponse'

/**
 * Send a BFF request. A request naming game G first waits for G's pending Backfill walk stop, so
 * the stop reaches the server before any later request for G can submit compute.
 */
export async function bffRequest(
  target: BffRequestTarget,
  init: RequestInit | undefined,
  endpointLabel: string
): Promise<Response> {
  if (target.gameId != null) {
    await pendingBackfillWalkStop(target.gameId)
  }
  return sendBffRequest(target.path, init, endpointLabel)
}

/** True when a BFF fetch failed because the requested store path does not exist (HTTP 404). */
export function isBffNotFoundError(err: unknown): boolean {
  if (!(err instanceof Error)) {
    return false
  }
  const msg = err.message.trim()
  if (/^404\b/.test(msg)) {
    return true
  }
  if (msg.startsWith('Not Found')) {
    return true
  }
  return msg.startsWith('Document not found:') || msg.startsWith('Path does not exist:')
}

/** base = always-on map (planets + edges), not shown in pane. selectable = user can toggle. */
export type AnalyticType = 'base' | 'selectable'

export type AnalyticItem = {
  id: string
  name: string
  supportsTable: boolean
  supportsMap: boolean
  type?: AnalyticType
}

export type AnalyticsListResponse = {
  analytics: AnalyticItem[]
}

/** Initial table payload before per-row inference GETs complete. */
export type ScoresInferenceRowStub = {
  playerId?: number
}

export type TableDataResponse = {
  analyticId: string
  columns: string[]
  rows: string[][]
  /** Parallel to `rows`; host player id for each scoreboard row when known. */
  rowPlayerIds?: Array<number | null>
  includeBuildInference?: boolean
  buildInferenceAvailable?: boolean
  inferenceByRow?: Array<ScoresInferenceRowStub | ScoresInferenceRowDetail>
}

export type ScoresInferenceSolutionAction = {
  actionId: string
  label: string
  count: number
  counterpartyPlayerId?: number
}

export type ScoresInferenceMilitaryScoreLineItem = MilitaryScoreLineItem

export type ScoresInferenceMilitaryScoreArithmetic = MilitaryScoreArithmetic

export type ScoresInferenceSolutionShipBuild = {
  comboId: string
  label: string
  count: number
  hullId?: number
  engineId?: number
  beamId?: number
  torpId?: number
  beamCount?: number
  launcherCount?: number
}

export type ScoresInferenceSolution = {
  objectiveValue: number
  actions: ScoresInferenceSolutionAction[]
  shipBuilds?: ScoresInferenceSolutionShipBuild[]
  militaryScoreArithmetic?: ScoresInferenceMilitaryScoreArithmetic
  shipFirstFamily?: 'mine_overshoot' | 'ammo_top_up'
}

export type ScoresInferenceRowDetail = {
  playerId?: number
  displayStatus: InferenceDisplayStatus
  status: string
  summary: string
  solutionCount: number
  isComplete: boolean
  solutions: ScoresInferenceSolution[]
  diagnostics: Record<string, unknown>
  placeholders?: Record<string, unknown>[]
  leftover?: UnknownLossLeftover
  latticeSignatures?: LatticeSignature[]
  unexplainedMilitaryDelta2x?: number
  fleetTorpInputStatus?: FleetTorpInputStatus
  fleetTorpOverlayBeliefSetTorpIds?: number[]
  /** Absent when there is no freshness word. Turn load hides inference status. */
  freshness?: Exclude<AnalyticFreshness, 'none'>
}

/** Scores table after per-row inference queries have been merged for display. */
export type ScoresTableWithInferenceData = Omit<
  TableDataResponse,
  'includeBuildInference' | 'inferenceByRow'
> & {
  includeBuildInference: true
  inferenceByRow: ScoresInferenceRowDetail[]
}

export function isScoresInferenceRowDetail(
  row: ScoresInferenceRowStub | ScoresInferenceRowDetail
): row is ScoresInferenceRowDetail {
  return 'displayStatus' in row
}

export type StoredGameItem = {
  id: string
  /** Cached game / settings title when `games/{id}/info` exists in storage. */
  sectorName?: string
}

export type GamesListResponse = {
  games: StoredGameItem[]
}

export async function fetchGames(): Promise<GamesListResponse> {
  const path = '/bff/games'
  const endpointLabel = 'GET /bff/games'
  const r = await bffRequest({ path, gameId: null }, undefined, endpointLabel)
  if (!r.ok) {
    throw new Error(withEndpointIfGeneric(String(r.status), endpointLabel))
  }
  return r.json()
}

export type RefreshGameInfoParams = {
  username: string
  password?: string
}

export type GameInfoResponse = components['schemas']['BffGameInfoResponse']
export type Game = components['schemas']['Game']
export type GameSettings = components['schemas']['GameSettings']
export type Player = components['schemas']['Player']

export type EnsureTurnParams = {
  turn: number
  perspective: number
  username: string
  password?: string
}

export type ShellBootstrapResponse = shellComponents['schemas']['ShellBootstrapResponse']

export async function fetchShellBootstrap(): Promise<ShellBootstrapResponse> {
  const path = '/bff/shell/bootstrap'
  const endpointLabel = 'GET /bff/shell/bootstrap'
  const r = await bffRequest({ path, gameId: null }, undefined, endpointLabel)
  if (!r.ok) {
    throw new Error(withEndpointIfGeneric(String(r.status), endpointLabel))
  }
  return r.json()
}

/** Game info from server storage only (no Planets.nu refresh). */
export async function fetchStoredGameInfo(gameId: string): Promise<GameInfoResponse> {
  const path = `/bff/games/${encodeURIComponent(gameId)}/info`
  const endpointLabel = `GET ${path}`
  const r = await bffRequest({ path, gameId }, undefined, endpointLabel)
  if (!r.ok) {
    let detail = r.statusText
    try {
      const j: { detail?: string | unknown } = await r.json()
      if (j?.detail != null) {
        detail = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail)
      }
    } catch {
      /* use statusText */
    }
    throw new Error(withEndpointIfGeneric(detail, endpointLabel))
  }
  return r.json()
}

export type BackfillEarlierTurnsBody = components['schemas']['BackfillEarlierTurnsBody']

/** Game-wide Backfill earlier turns choice. A missing record is false. */
export async function fetchBackfillEarlierTurns(
  gameId: string
): Promise<BackfillEarlierTurnsBody> {
  const path = `/bff/games/${encodeURIComponent(gameId)}/backfill-earlier-turns`
  const endpointLabel = `GET ${path}`
  const r = await bffRequest({ path, gameId }, undefined, endpointLabel)
  if (!r.ok) {
    await throwBffHttpErrorFromResponse(r, endpointLabel)
  }
  return r.json()
}

/** Settings checkbox writer. One value per game id. */
export async function putBackfillEarlierTurns(
  gameId: string,
  backfillEarlierTurns: boolean
): Promise<BackfillEarlierTurnsBody> {
  const path = `/bff/games/${encodeURIComponent(gameId)}/backfill-earlier-turns`
  const endpointLabel = `PUT ${path}`
  const r = await bffRequest(
    { path, gameId },
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ backfillEarlierTurns }),
    },
    endpointLabel
  )
  if (!r.ok) {
    await throwBffHttpErrorFromResponse(r, endpointLabel)
  }
  return r.json()
}

export type StoredTurnPerspectivesResponse = {
  perspectives: number[]
}

/** Perspective slots that already have turn data in storage (no Planets.nu). */
export async function fetchStoredTurnPerspectives(
  gameId: string,
  turn: number
): Promise<StoredTurnPerspectivesResponse> {
  const path = `/bff/games/${encodeURIComponent(gameId)}/turns/${encodeURIComponent(String(turn))}/stored-perspectives`
  const endpointLabel = `GET ${path}`
  const r = await bffRequest({ path, gameId }, undefined, endpointLabel)
  if (!r.ok) {
    let detail = r.statusText
    try {
      const j: { detail?: string | unknown } = await r.json()
      if (j?.detail != null) {
        detail = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail)
      }
    } catch {
      /* use statusText */
    }
    throw new Error(withEndpointIfGeneric(detail, endpointLabel))
  }
  return r.json()
}

export type ViewpointEligibilityResponse = {
  perspectives: number[]
}

/** Allowed perspective slots for this login (Core viewpoint eligibility via BFF). */
export async function fetchViewpointEligibility(
  gameId: string,
  username: string
): Promise<ViewpointEligibilityResponse> {
  const params = new URLSearchParams({ username })
  const path = `/bff/games/${encodeURIComponent(gameId)}/viewpoint-eligibility?${params}`
  const endpointLabel = `GET ${path}`
  const r = await bffRequest({ path, gameId }, undefined, endpointLabel)
  if (!r.ok) {
    await throwBffHttpErrorFromResponse(r, endpointLabel)
  }
  return r.json()
}

export type LeagueTeamsResponse = components['schemas']['LeagueTeamsResponse']

/** League team id and name pairs for one game. Separate from turn-analytic map compute. */
export async function fetchLeagueTeams(gameId: string): Promise<LeagueTeamsResponse> {
  const path = `/bff/games/${encodeURIComponent(gameId)}/league-teams`
  const endpointLabel = `GET ${path}`
  const r = await bffRequest({ path, gameId }, undefined, endpointLabel)
  if (!r.ok) {
    await throwBffHttpErrorFromResponse(r, endpointLabel)
  }
  return r.json()
}

export type TerritoryMovieResponse = components['schemas']['TerritoryMovieResponse']

/** Packed Territory movie for one game at one viewpoint. The BFF does not repack it. */
export async function fetchTerritoryMovie(
  gameId: string,
  perspective: number
): Promise<TerritoryMovieResponse> {
  const path = `/bff/games/${encodeURIComponent(gameId)}/${encodeURIComponent(String(perspective))}/territory-movie`
  const endpointLabel = `GET ${path}`
  const r = await bffRequest({ path, gameId }, undefined, endpointLabel)
  if (!r.ok) {
    await throwBffHttpErrorFromResponse(r, endpointLabel)
  }
  return r.json()
}

export type TerritoryMoviePageRef =
  territoryMovieComponents['schemas']['TerritoryMoviePageCreateResponse']

/** Hold one movie document at an http address until the window closes. */
export async function publishTerritoryMoviePage(html: string): Promise<TerritoryMoviePageRef> {
  const path = '/bff/territory-movie-pages'
  const endpointLabel = `POST ${path}`
  const r = await bffRequest(
    { path, gameId: null },
    {
      method: 'POST',
      headers: { 'Content-Type': 'text/html; charset=utf-8' },
      body: html,
    },
    endpointLabel
  )
  if (!r.ok) {
    await throwBffHttpErrorFromResponse(r, endpointLabel)
  }
  return r.json()
}

/** Drop a movie document after its window closes. A missed delete ends with the process. */
export async function discardTerritoryMoviePage(pageId: string): Promise<void> {
  const path = `/bff/territory-movie-pages/${encodeURIComponent(pageId)}`
  const endpointLabel = `DELETE ${path}`
  try {
    const r = await bffRequest({ path, gameId: null }, { method: 'DELETE' }, endpointLabel)
    if (!r.ok && r.status !== 404) {
      await throwBffHttpErrorFromResponse(r, endpointLabel)
    }
  } catch {
    // The window is already gone. The process drops the page on exit.
  }
}

export type LoadAllTurnsRequestBody = components['schemas']['LoadAllTurnsRequest']

export type LoadAllTurnsStatusResponse = components['schemas']['LoadAllTurnsStatusResponse']

export type { LoadAllProgressUpdate, LoadAllTurnsResponse }

/** Load all turns with streaming progress (NDJSON). */
export async function loadAllTurnsWithProgress(
  gameId: string,
  params: RefreshGameInfoParams,
  onProgress: (update: LoadAllProgressUpdate) => void
): Promise<LoadAllTurnsResponse> {
  const trimmedUser = params.username.trim()
  if (!trimmedUser) {
    throw new Error('Set login name in the header before loading all turns.')
  }
  const body: LoadAllTurnsRequestBody = { username: trimmedUser }
  if (params.password) {
    body.password = params.password
  }
  const path = `/bff/games/${encodeURIComponent(gameId)}/turns/load-all/stream`
  const endpointLabel = `POST ${path}`
  const r = await bffRequest(
    { path, gameId },
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    },
    endpointLabel
  )
  if (!r.ok) {
    await throwBffHttpErrorFromResponse(r, endpointLabel)
  }
  if (!r.body) {
    throw new Error(withEndpointIfGeneric('No response body', endpointLabel))
  }

  let result: LoadAllTurnsResponse | null = null

  const dispatchLoadAllEvent = (event: LoadAllStreamEvent) => {
    if (event.type === 'progress') {
      const { type: _type, ...progress } = event
      onProgress(progress)
    } else if (event.type === 'complete') {
      result = event.result
    } else if (event.type === 'error') {
      throwBffHttpError(event.http_error, event.detail, endpointLabel)
    }
  }

  await readNdjsonStream(r.body, (line) => {
    const event = parseLoadAllStreamEvent(line)
    if (event) {
      dispatchLoadAllEvent(event)
    }
  })

  if (!result) {
    throw new Error(withEndpointIfGeneric('Load all turns ended without a result', endpointLabel))
  }
  return result
}

/** Whether storage already has every turn from a full bulk load for this login. */
export async function fetchLoadAllTurnsStatus(
  gameId: string,
  username: string
): Promise<LoadAllTurnsStatusResponse> {
  const params = new URLSearchParams()
  if (username.trim()) {
    params.set('username', username.trim())
  }
  const qs = params.toString()
  const path = `/bff/games/${encodeURIComponent(gameId)}/turns/load-all-status${qs ? `?${qs}` : ''}`
  const endpointLabel = `GET ${path}`
  const r = await bffRequest({ path, gameId }, undefined, endpointLabel)
  if (!r.ok) {
    let detail = r.statusText
    try {
      const j: { detail?: string | unknown } = await r.json()
      if (j?.detail != null) {
        detail = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail)
      }
    } catch {
      /* use statusText */
    }
    throw new Error(withEndpointIfGeneric(detail, endpointLabel))
  }
  return r.json()
}

/** What the shell's turn-ensure query caches from one ensure answer. */
export type TurnEnsureResult = {
  ready: true
  turnUsernamesByPlayerId: Map<number, string>
  turnRelations: TurnRelationEdge[]
  /** Moves only when the stored turn content behind the answer changes. */
  turnContentFingerprint: string
}

/**
 * Ensures turn data exists in Core storage (Planets.nu loadturn when missing).
 * Username may be empty when the turn is already stored (no upstream fetch).
 */
export async function ensureTurnData(
  gameId: string,
  params: EnsureTurnParams
): Promise<TurnEnsureResult> {
  const trimmedUser = params.username.trim()
  const body: {
    turn: number
    perspective: number
    username: string
    password?: string
  } = {
    turn: params.turn,
    perspective: params.perspective,
    username: trimmedUser,
  }
  if (params.password) {
    body.password = params.password
  }
  const path = `/bff/games/${encodeURIComponent(gameId)}/turns/ensure`
  const endpointLabel = `POST ${path}`
  const r = await bffRequest(
    { path, gameId },
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    },
    endpointLabel
  )
  if (!r.ok) {
    await throwBffHttpErrorFromResponse(r, endpointLabel)
  }
  const payload: unknown = await r.json().catch(() => undefined)
  return {
    ready: true,
    turnUsernamesByPlayerId: turnUsernamesByPlayerIdFromPayload(payload),
    turnRelations: turnRelationsFromPayload(payload),
    turnContentFingerprint: turnContentFingerprintFromPayload(payload),
  }
}

export async function refreshGameInfo(
  gameId: string,
  params: RefreshGameInfoParams
): Promise<GameInfoResponse> {
  const trimmedUser = params.username.trim()
  if (!trimmedUser) {
    throw new Error('Set login name in the header before selecting a game.')
  }
  const body: {
    operation: 'refresh'
    params: { username: string; password?: string }
  } = {
    operation: 'refresh',
    params: { username: trimmedUser },
  }
  if (params.password) {
    body.params.password = params.password
  }
  const path = `/bff/games/${encodeURIComponent(gameId)}/info`
  const endpointLabel = `POST ${path}`
  const r = await bffRequest(
    { path, gameId },
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    },
    endpointLabel
  )
  if (!r.ok) {
    await throwBffHttpErrorFromResponse(r, endpointLabel)
  }
  return r.json()
}

export async function fetchAnalytics(): Promise<AnalyticsListResponse> {
  const path = '/bff/analytics'
  const endpointLabel = 'GET /bff/analytics'
  const r = await bffRequest({ path, gameId: null }, undefined, endpointLabel)
  if (!r.ok) {
    throw new Error(withEndpointIfGeneric(String(r.status), endpointLabel))
  }
  return r.json()
}

/** Scope for per-turn analytics (Core game id, turn, perspective slot). */
export type AnalyticShellScope = {
  gameId: string
  turn: number
  perspective: number
  /** Login identity for upstream turn ensure (e.g. homeworld baseline turn 1). Never a password. */
  username?: string
}

function analyticScopeParams(scope: AnalyticShellScope): URLSearchParams {
  const params = new URLSearchParams({
    gameId: scope.gameId,
    turn: String(scope.turn),
    perspective: String(scope.perspective),
  })
  const username = scope.username?.trim()
  if (username) {
    params.set('username', username)
  }
  return params
}

function analyticMapQueryString(scope: AnalyticShellScope, analyticId: string): string {
  const params = analyticScopeParams(scope)
  appendRegisteredMapQueryParams(analyticId, params)
  return `?${params.toString()}`
}

export async function fetchAnalyticTable(
  analyticId: string,
  scope: AnalyticShellScope,
  extraAppend?: (params: URLSearchParams) => void
): Promise<TableDataResponse> {
  const path = `/bff/analytics/${encodeURIComponent(analyticId)}/table`
  const params = analyticScopeParams(scope)
  if (extraAppend != null) {
    extraAppend(params)
  } else {
    appendRegisteredTableQueryParams(analyticId, params)
  }
  const qs = `?${params.toString()}`
  const endpointLabel = `GET ${path}`
  const r = await bffRequest(
    { path: `${path}${qs}`, gameId: scope.gameId },
    undefined,
    endpointLabel
  )
  if (!r.ok) {
    throw new Error(withEndpointIfGeneric(String(r.status), endpointLabel))
  }
  return r.json()
}

export async function fetchScoresRowInference(
  scope: AnalyticShellScope,
  playerId: number
): Promise<ScoresInferenceRowDetail> {
  const path = '/bff/analytics/scores/inference'
  const params = analyticScopeParams(scope)
  params.set('playerId', String(playerId))
  const qs = `?${params.toString()}`
  const endpointLabel = `GET ${path}`
  const r = await bffRequest(
    { path: `${path}${qs}`, gameId: scope.gameId },
    undefined,
    endpointLabel
  )
  if (!r.ok) {
    throw new Error(withEndpointIfGeneric(String(r.status), endpointLabel))
  }
  return r.json()
}

export type { InferenceStreamEvent }

export type InferenceHullCatalogEntry = {
  hullId: number
  name: string
  defaultEnabled: boolean
  userEnabled: boolean
  effectiveEnabled: boolean
}

export type InferenceHullCatalogMaskResponse = {
  gameId: number
  playerId: number
  perspective: number
  turn: number
  campaignMode: boolean
  raceId: number
  raceName: string
  masterCatalog: InferenceHullCatalogEntry[]
  defaultEnabledHullIds: number[]
  userEnabledHullIds: number[] | null
  effectiveEnabledHullIds: number[]
  hasUserOverride: boolean
}

export async function fetchInferenceHullCatalogMask(
  scope: AnalyticShellScope,
  playerId: number
): Promise<InferenceHullCatalogMaskResponse> {
  const path = '/bff/analytics/scores/inference/hull-catalog'
  const params = analyticScopeParams(scope)
  params.set('playerId', String(playerId))
  const qs = `?${params.toString()}`
  const endpointLabel = `GET ${path}`
  const r = await bffRequest(
    { path: `${path}${qs}`, gameId: scope.gameId },
    undefined,
    endpointLabel
  )
  if (!r.ok) {
    throw new Error(withEndpointIfGeneric(String(r.status), endpointLabel))
  }
  return r.json()
}

export async function putInferenceHullCatalogMask(
  scope: AnalyticShellScope,
  playerId: number,
  enabledHullIds: number[]
): Promise<InferenceHullCatalogMaskResponse> {
  const path = '/bff/analytics/scores/inference/hull-catalog'
  const params = analyticScopeParams(scope)
  params.set('playerId', String(playerId))
  const qs = `?${params.toString()}`
  const endpointLabel = `PUT ${path}`
  const r = await bffRequest(
    { path: `${path}${qs}`, gameId: scope.gameId },
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabledHullIds }),
    },
    endpointLabel
  )
  if (!r.ok) {
    throw new Error(withEndpointIfGeneric(String(r.status), endpointLabel))
  }
  return r.json()
}

export async function resetInferenceHullCatalogMask(
  scope: AnalyticShellScope,
  playerId: number
): Promise<InferenceHullCatalogMaskResponse> {
  const path = '/bff/analytics/scores/inference/hull-catalog'
  const params = analyticScopeParams(scope)
  params.set('playerId', String(playerId))
  const qs = `?${params.toString()}`
  const endpointLabel = `DELETE ${path}`
  const r = await bffRequest(
    { path: `${path}${qs}`, gameId: scope.gameId },
    { method: 'DELETE' },
    endpointLabel
  )
  if (!r.ok) {
    throw new Error(withEndpointIfGeneric(String(r.status), endpointLabel))
  }
  return r.json()
}

export type InferenceGlobalPauseStatus = {
  gameId: number
  perspective: number
  turn: number
  paused: boolean
  activeScope: {
    gameId: number
    perspective: number
    turn: number
  } | null
  heldJobCount: number
  heldContinuationCount: number
  activeSessionCount: number
}

export async function fetchInferenceGlobalPauseStatus(
  scope: AnalyticShellScope
): Promise<InferenceGlobalPauseStatus> {
  const path = '/bff/analytics/scores/inference/global-pause'
  const qs = `?${analyticScopeParams(scope).toString()}`
  const endpointLabel = `GET ${path}`
  const r = await bffRequest(
    { path: `${path}${qs}`, gameId: scope.gameId },
    undefined,
    endpointLabel
  )
  if (!r.ok) {
    throw new Error(withEndpointIfGeneric(String(r.status), endpointLabel))
  }
  return r.json()
}

export async function pauseInferenceGlobally(
  scope: AnalyticShellScope
): Promise<InferenceGlobalPauseStatus> {
  const path = '/bff/analytics/scores/inference/global-pause'
  const qs = `?${analyticScopeParams(scope).toString()}`
  const endpointLabel = `POST ${path}`
  const r = await bffRequest(
    { path: `${path}${qs}`, gameId: scope.gameId },
    { method: 'POST' },
    endpointLabel
  )
  if (!r.ok) {
    throw new Error(withEndpointIfGeneric(String(r.status), endpointLabel))
  }
  return r.json()
}

export async function resumeInferenceGlobally(
  scope: AnalyticShellScope
): Promise<InferenceGlobalPauseStatus> {
  const path = '/bff/analytics/scores/inference/global-pause'
  const qs = `?${analyticScopeParams(scope).toString()}`
  const endpointLabel = `DELETE ${path}`
  const r = await bffRequest(
    { path: `${path}${qs}`, gameId: scope.gameId },
    { method: 'DELETE' },
    endpointLabel
  )
  if (!r.ok) {
    throw new Error(withEndpointIfGeneric(String(r.status), endpointLabel))
  }
  return r.json()
}

export async function fetchScoresInferenceRecompute(
  scope: AnalyticShellScope
): Promise<InferenceGlobalPauseStatus> {
  const path = '/bff/analytics/scores/inference/recompute'
  const qs = `?${analyticScopeParams(scope).toString()}`
  const endpointLabel = `POST ${path}`
  const r = await bffRequest(
    { path: `${path}${qs}`, gameId: scope.gameId },
    { method: 'POST' },
    endpointLabel
  )
  if (!r.ok) {
    throw new Error(withEndpointIfGeneric(String(r.status), endpointLabel))
  }
  return r.json()
}

export async function fetchScoresTableInferenceStream(
  scope: AnalyticShellScope,
  playerIds: number[],
  handlers: {
    signal?: AbortSignal
    onEvent: (event: InferenceStreamEvent) => void
  }
): Promise<void> {
  const path = '/bff/analytics/scores/inference/table-stream'
  const params = analyticScopeParams(scope)
  params.set('playerIds', playerIds.join(','))
  await fetchAnalyticTableNdjsonStream(
    bffRequest,
    withEndpointIfGeneric,
    { path, gameId: scope.gameId },
    params,
    parseInferenceStreamEvent,
    handlers
  )
}

export async function fetchFleetTableStream(
  scope: AnalyticShellScope,
  playerIds: number[],
  handlers: {
    signal?: AbortSignal
    onEvent: (event: FleetTableStreamEvent) => void
  }
): Promise<void> {
  const path = '/bff/analytics/fleet/table-stream'
  const params = analyticScopeParams(scope)
  params.set('playerIds', playerIds.join(','))
  await fetchAnalyticTableNdjsonStream(
    bffRequest,
    withEndpointIfGeneric,
    { path, gameId: scope.gameId },
    params,
    parseFleetTableStreamEvent,
    handlers
  )
}

export async function fetchFleetComponentCatalog(
  scope: AnalyticShellScope
): Promise<FleetComponentCatalog> {
  const path = '/bff/analytics/fleet/component-catalog'
  const qs = `?${analyticScopeParams(scope).toString()}`
  const endpointLabel = `GET ${path}`
  const response = await bffRequest(
    { path: `${path}${qs}`, gameId: scope.gameId },
    undefined,
    endpointLabel
  )
  if (!response.ok) {
    throw new Error(withEndpointIfGeneric(String(response.status), endpointLabel))
  }
  const body = (await response.json()) as { componentCatalog?: unknown }
  const catalog = parseFleetComponentCatalog(body.componentCatalog)
  if (catalog == null) {
    throw new Error(`${endpointLabel}: response componentCatalog failed validation`)
  }
  return catalog
}

export async function fetchAnalyticMap(
  analyticId: string,
  scope: AnalyticShellScope
): Promise<MapDataResponse> {
  const path = `/bff/analytics/${encodeURIComponent(analyticId)}/map`
  const qs = analyticMapQueryString(scope, analyticId)
  const endpointLabel = `GET ${path}`
  const r = await bffRequest(
    { path: `${path}${qs}`, gameId: scope.gameId },
    { cache: 'no-store' },
    endpointLabel
  )
  if (!r.ok) {
    await throwBffHttpErrorFromResponse(r, endpointLabel)
  }
  const raw = await r.json()
  return normalizeMapDataResponse(raw)
}

export async function fetchStellarCartographySample(
  scope: AnalyticShellScope,
  x: number,
  y: number
): Promise<StellarCartographySampleResponse> {
  const path = `/bff/games/${encodeURIComponent(scope.gameId)}/${scope.perspective}/turns/${scope.turn}/concepts/stellar-cartography/sample`
  const params = new URLSearchParams({ x: String(x), y: String(y) })
  const endpointLabel = `GET ${path}`
  const r = await bffRequest(
    { path: `${path}?${params.toString()}`, gameId: scope.gameId },
    { cache: 'no-store' },
    endpointLabel
  )
  if (!r.ok) {
    throw new Error(withEndpointIfGeneric(String(r.status), endpointLabel))
  }
  return r.json()
}

export async function fetchStellarCartographyTurnSummary(
  scope: AnalyticShellScope
): Promise<StellarCartographyTurnSummaryResponse> {
  const path = `/bff/games/${encodeURIComponent(scope.gameId)}/${scope.perspective}/turns/${scope.turn}/concepts/stellar-cartography/summary`
  const endpointLabel = `GET ${path}`
  const r = await bffRequest({ path, gameId: scope.gameId }, { cache: 'no-store' }, endpointLabel)
  if (!r.ok) {
    throw new Error(withEndpointIfGeneric(String(r.status), endpointLabel))
  }
  return r.json()
}

// --- Server diagnostics (MRU buffer of request trees) ---

/**
 * Finitely nested JSON shape (natively JSON-serializable; matches Core/BFF `JSONValue` on trees).
 * Request roots usually attach only scalars; child nodes may add arrays or small objects.
 */
export type JsonValue =
  | null
  | string
  | number
  | boolean
  | JsonValue[]
  | { [key: string]: JsonValue }

export type DiagnosticTree = {
  name: string
  values: Record<string, JsonValue>
  timings: Record<string, number>
  children: DiagnosticTree[]
}

export type DiagnosticsRecentItem = {
  capturedAt: string
  summary: string
  diagnostics: DiagnosticTree
}

export type DiagnosticsRecentResponse = {
  items: DiagnosticsRecentItem[]
}

const DIAGNOSTICS_RECENT_404_HELP =
  'HTTP 404 for /bff/diagnostics/recent and /diagnostics/recent. ' +
  'Run `uv run serve` from the repo root so the process on :8000 includes the BFF (not the Core API alone). ' +
  'Confirm the Vite proxy in vite.config.ts forwards /bff and /diagnostics to that port.'

export async function fetchDiagnosticsRecent(): Promise<DiagnosticsRecentResponse> {
  const attempts: [string, string][] = [
    ['/bff/diagnostics/recent', 'GET /bff/diagnostics/recent'],
    [
      '/diagnostics/recent',
      'GET /diagnostics/recent (server alias; use if /bff is not proxied)',
    ],
  ]
  let lastNetworkError: Error | null = null
  let notFoundCount = 0
  for (const [path, label] of attempts) {
    let r: Response
    try {
      r = await bffRequest({ path, gameId: null }, undefined, label)
    } catch (e) {
      lastNetworkError = e instanceof Error ? e : new Error(String(e))
      continue
    }
    if (r.ok) {
      return (await r.json()) as DiagnosticsRecentResponse
    }
    if (r.status !== 404) {
      const body = await r.text().catch(() => '')
      const clip = body.length > 400 ? `${body.slice(0, 400)}…` : body
      // Do not use `withEndpointIfGeneric` here: a body snippet (e.g. "500: <html>…") is not
      // a "generic" message, so the label would be omitted. Always include the attempt label.
      const parts: string[] = [label, `HTTP ${r.status}`]
      if (clip) parts.push(clip)
      throw new Error(parts.join(' — '))
    }
    notFoundCount += 1
  }
  if (notFoundCount === attempts.length) {
    throw new Error(DIAGNOSTICS_RECENT_404_HELP)
  }
  if (lastNetworkError != null) {
    if (notFoundCount > 0) {
      throw new Error(
        'Diagnostics: one path could not be reached, another returned HTTP 404. ' +
          `Tried: ${attempts.map((a) => a[0]).join(' → ')}. ` +
          `Last connection error: ${lastNetworkError.message}`
      )
    }
    throw new Error(
      `Diagnostics: could not reach any diagnostics recent path (${attempts.map((a) => a[0]).join(' → ')}). ` +
        `Last error: ${lastNetworkError.message}`
    )
  }
  throw new Error('Unexpected state in fetchDiagnosticsRecent')
}
