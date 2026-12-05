import type { AnalyticShellScope, TurnEnsureResponse } from '../api/bff'
import type { GameInfoShellContext } from '../stores/shell'
import {
  perspectiveDisplayName,
  PSEUDO_VIEWPOINT_PERSPECTIVE,
  SPECTATOR_VIEWPOINT_NAME,
  viewpointOrdinalForLogin,
  type PerspectiveRow,
} from '../lib/gameInfoShell'
import { turnContentFingerprint } from '../lib/turnContentFingerprint'
import { turnUsernamesByPlayerIdFromPayload } from '../lib/turnPlayerUsernames'
import { turnRelationsFromPayload, type TurnRelationEdge } from '../lib/turnRelations'

export type ShellViewpointRow = {
  ordinal: number
  displayName: string
  raceName: string | null
  disabled: boolean
}

export type ShellContextInputs = {
  selectedGameId: string | null
  gameInfoContext: GameInfoShellContext | null
  selectedTurn: number | null
  perspectiveOverrideOrdinal: number | null
  loginName: string | null
  storageOnlyLoad: boolean
  storageAvailablePerspectives: number[] | null
  /** Core/BFF allowed slots when login is set; null while loading or when login is empty. */
  eligiblePerspectives: number[] | null
  viewedDataTurn: number | null
  turnUsernamesByPlayerId: ReadonlyMap<number, string> | null
}

/** Inputs that resolve the viewpoint; the viewed turn plays no part. */
export type ViewpointResolutionInputs = Pick<
  ShellContextInputs,
  | 'gameInfoContext'
  | 'perspectiveOverrideOrdinal'
  | 'loginName'
  | 'storageOnlyLoad'
  | 'storageAvailablePerspectives'
  | 'eligiblePerspectives'
>

/**
 * Highest selectable (non-future) turn for the resolved viewpoint: Core's latest loadable turn
 * for that perspective. Null while the viewpoint is unresolved or the perspective has no turn yet.
 */
export function deriveShellTurnMax(
  gameInfoContext: GameInfoShellContext | null,
  viewpointOrdinal: number | null
): number | null {
  if (gameInfoContext == null || viewpointOrdinal == null) return null
  const latestTurn = gameInfoContext.latestTurnByPerspective.get(viewpointOrdinal)
  return latestTurn != null && latestTurn >= 1 ? latestTurn : null
}

/**
 * Upper bound of the turn controls (selector, stepper and keyboard shortcuts); null disables
 * them. With a resolved viewpoint it is that viewpoint's data-turn maximum (`deriveShellTurnMax`).
 * Until one resolves it is the highest latest turn across perspectives: a storage-only session
 * can land on a turn where no perspective is stored, leaving no viewpoint, and the user must
 * still be able to step to a turn where one is. The data-turn maximum stays null meanwhile, so
 * there is no data turn and no turn fetch until a viewpoint resolves.
 */
export function deriveTurnControlMax(
  gameInfoContext: GameInfoShellContext | null,
  viewpointOrdinal: number | null
): number | null {
  const viewpointTurnMax = deriveShellTurnMax(gameInfoContext, viewpointOrdinal)
  if (viewpointTurnMax != null || gameInfoContext == null) return viewpointTurnMax
  const highestLatestTurn = Math.max(0, ...gameInfoContext.latestTurnByPerspective.values())
  return highestLatestTurn >= 1 ? highestLatestTurn : null
}

/**
 * Turn whose stored perspectives a storage-only session lists. With a resolved viewpoint it is
 * the data turn; until one resolves it is the selected turn capped at the turn-control maximum,
 * so stepping while unresolved finds the turns where a perspective is stored and resolves one.
 */
export function deriveStoredPerspectivesTurn(
  selectedTurn: number | null,
  turnControlMax: number | null
): number | null {
  return deriveTurnView(selectedTurn, turnControlMax).dataTurn
}

/** A resolved viewpoint and its turn maximum. */
export type ResolvedViewpoint = {
  ordinal: number
  turnMax: number
}

/** What moved since the selected turn was last set. */
export type TurnSelectionChange = {
  isGameSwitch: boolean
  /** Last resolved viewpoint in this game; null when none has resolved yet. */
  previousViewpoint: ResolvedViewpoint | null
  /** Viewpoint resolved now; null while unresolved. */
  viewpoint: ResolvedViewpoint | null
}

/**
 * The selected turn after a shell change. Rules, in order:
 * - a game switch resets the turn to null;
 * - a null turn takes the resolved viewpoint's maximum;
 * - a change between two resolved viewpoints to a lower maximum clamps a turn above that maximum;
 * - anything else leaves the turn alone, so future turns survive refresh and reload.
 */
export function nextSelectedTurn(
  selectedTurn: number | null,
  change: TurnSelectionChange
): number | null {
  const { isGameSwitch, previousViewpoint, viewpoint } = change
  if (isGameSwitch) return null
  if (viewpoint == null) return selectedTurn
  if (selectedTurn == null) return viewpoint.turnMax
  if (
    previousViewpoint != null &&
    previousViewpoint.ordinal !== viewpoint.ordinal &&
    viewpoint.turnMax < previousViewpoint.turnMax &&
    selectedTurn > viewpoint.turnMax
  ) {
    return viewpoint.turnMax
  }
  return selectedTurn
}

export type TurnView = {
  selectedTurn: number | null
  dataTurn: number | null
  futureOffset: number
  isFuture: boolean
}

/**
 * Selected turn may exceed shellTurnMax (future "time machine" turns); fetches use dataTurn only.
 * Until the viewpoint resolves (null shellTurnMax) there is no data turn.
 */
export function deriveTurnView(
  selectedTurn: number | null,
  shellTurnMax: number | null
): TurnView {
  if (selectedTurn == null || shellTurnMax == null) {
    return {
      selectedTurn,
      dataTurn: null,
      futureOffset: 0,
      isFuture: false,
    }
  }
  const futureOffset = Math.max(0, selectedTurn - shellTurnMax)
  return {
    selectedTurn,
    dataTurn: Math.min(selectedTurn, shellTurnMax),
    futureOffset,
    isFuture: futureOffset > 0,
  }
}

/** Default among allowed slots: spectator if 0 is in the set, else login slot if allowed, else first player slot. */
export function deriveShellDefaultViewpointOrdinal(
  gameInfoContext: GameInfoShellContext | null,
  loginName: string | null,
  eligiblePerspectives: number[]
): number | null {
  if (!gameInfoContext) return null
  const { perspectives } = gameInfoContext
  const allowed = new Set(eligiblePerspectives)
  if (allowed.has(PSEUDO_VIEWPOINT_PERSPECTIVE)) {
    return PSEUDO_VIEWPOINT_PERSPECTIVE
  }
  const loginSlot = viewpointOrdinalForLogin(perspectives, loginName)
  if (loginSlot != null && allowed.has(loginSlot)) {
    return loginSlot
  }
  const playerSlots = [...allowed]
    .filter((slot) => slot !== PSEUDO_VIEWPOINT_PERSPECTIVE)
    .sort((a, b) => a - b)
  return playerSlots[0] ?? null
}

function shellDisplayName(
  row: PerspectiveRow,
  inputs: ShellContextInputs
): string {
  return perspectiveDisplayName(
    row,
    inputs.viewedDataTurn,
    inputs.turnUsernamesByPlayerId
  )
}

function viewpointsFromEligibleSet(
  perspectives: PerspectiveRow[],
  inputs: ShellContextInputs,
  eligiblePerspectives: number[]
): ShellViewpointRow[] {
  const allowed = new Set(eligiblePerspectives)
  const rows: ShellViewpointRow[] = []
  if (allowed.has(PSEUDO_VIEWPOINT_PERSPECTIVE)) {
    rows.push({
      ordinal: PSEUDO_VIEWPOINT_PERSPECTIVE,
      displayName: SPECTATOR_VIEWPOINT_NAME,
      raceName: null,
      disabled: false,
    })
  }
  rows.push(
    ...perspectives.map((row) => ({
      ordinal: row.ordinal,
      displayName: shellDisplayName(row, inputs),
      raceName: row.raceName,
      disabled: !allowed.has(row.ordinal),
    }))
  )
  return rows
}

export function deriveShellViewpoints(inputs: ShellContextInputs): ShellViewpointRow[] {
  const perspectives = inputs.gameInfoContext?.perspectives ?? []
  if (perspectives.length === 0) {
    return []
  }
  const loginTrimmed = inputs.loginName?.trim() ?? ''
  const storageSlots =
    inputs.storageOnlyLoad && loginTrimmed === ''
      ? new Set(inputs.storageAvailablePerspectives ?? [])
      : null
  if (storageSlots != null) {
    return viewpointsFromEligibleSet(perspectives, inputs, [...storageSlots])
  }
  if (inputs.eligiblePerspectives != null) {
    return viewpointsFromEligibleSet(perspectives, inputs, inputs.eligiblePerspectives)
  }
  return perspectives.map((row) => ({
    ordinal: row.ordinal,
    displayName: shellDisplayName(row, inputs),
    raceName: row.raceName,
    disabled: true,
  }))
}

export function deriveSelectedViewpointOrdinal(inputs: ViewpointResolutionInputs): number | null {
  const perspectives = inputs.gameInfoContext?.perspectives ?? []
  if (perspectives.length === 0) return null

  const loginTrimmed = inputs.loginName?.trim() ?? ''
  if (inputs.storageOnlyLoad && loginTrimmed === '') {
    const stored = inputs.storageAvailablePerspectives ?? []
    const preferred = inputs.perspectiveOverrideOrdinal
    if (preferred != null && stored.includes(preferred)) {
      return preferred
    }
    return stored[0] ?? null
  }

  if (inputs.eligiblePerspectives == null) {
    return null
  }

  const allowed = new Set(inputs.eligiblePerspectives)
  const preferred = inputs.perspectiveOverrideOrdinal
  if (preferred != null && allowed.has(preferred)) {
    return preferred
  }
  return deriveShellDefaultViewpointOrdinal(
    inputs.gameInfoContext,
    inputs.loginName,
    inputs.eligiblePerspectives
  )
}

export function deriveAnalyticScope(inputs: ShellContextInputs): AnalyticShellScope | null {
  if (!inputs.selectedGameId || inputs.selectedTurn == null) return null
  const ordinal = deriveSelectedViewpointOrdinal(inputs)
  if (ordinal == null) return null
  const { dataTurn } = deriveTurnView(
    inputs.selectedTurn,
    deriveShellTurnMax(inputs.gameInfoContext, ordinal)
  )
  if (dataTurn == null) return null
  const username = inputs.loginName?.trim() ?? ''
  return {
    gameId: inputs.selectedGameId,
    turn: dataTurn,
    perspective: ordinal,
    ...(username ? { username } : {}),
  }
}

export function deriveTurnEnsureEnabled(
  analyticScope: AnalyticShellScope | null,
  loginName: string | null,
  storageOnlyLoad: boolean
): boolean {
  const loginTrimmed = loginName?.trim() ?? ''
  return analyticScope != null && (loginTrimmed !== '' || storageOnlyLoad)
}

/** Prefix of every shell turn-ensure query key of one game. */
export function turnEnsureGameQueryKey(gameId: string) {
  return ['bff', 'turnData', gameId] as const
}

/** TanStack Query key for the shell turn-ensure query; readers of its cache must use the same key. */
export function turnEnsureQueryKey(
  analyticScope: AnalyticShellScope | null,
  loginName: string | null,
  credentialsRevision: number
) {
  return [
    ...turnEnsureGameQueryKey(analyticScope?.gameId ?? ''),
    analyticScope?.turn ?? 0,
    analyticScope?.perspective ?? 0,
    loginName?.trim() ?? '',
    credentialsRevision,
  ] as const
}

/** What the shell's turn-ensure query caches from one ensure answer. */
export type TurnEnsureResult = {
  turnUsernamesByPlayerId: Map<number, string>
  turnRelations: TurnRelationEdge[]
  /** Moves only when the stored turn content behind the answer changes. */
  turnContentFingerprint: string
}

export function turnEnsureResultFromResponse(response: TurnEnsureResponse): TurnEnsureResult {
  return {
    turnUsernamesByPlayerId: turnUsernamesByPlayerIdFromPayload(response),
    turnRelations: turnRelationsFromPayload(response),
    turnContentFingerprint: turnContentFingerprint(response),
  }
}

export function deriveTurnBlockedNoLogin(
  analyticScope: AnalyticShellScope | null,
  loginName: string | null,
  storageOnlyLoad: boolean
): boolean {
  const loginTrimmed = loginName?.trim() ?? ''
  return analyticScope != null && loginTrimmed === '' && !storageOnlyLoad
}

export function deriveTurnDataReady(turnEnsureEnabled: boolean, turnEnsureSuccess: boolean): boolean {
  return turnEnsureEnabled && turnEnsureSuccess
}

/** Whether an override is outside the BFF-eligible set and should be cleared. */
export function shouldClearInProgressPerspectiveOverride(
  eligiblePerspectives: number[] | null,
  perspectiveOverrideOrdinal: number | null
): boolean {
  if (eligiblePerspectives == null || perspectiveOverrideOrdinal == null) {
    return false
  }
  return !eligiblePerspectives.includes(perspectiveOverrideOrdinal)
}

export function isViewpointChangeAllowed(
  ordinal: number,
  loginName: string | null,
  storageOnlyLoad: boolean,
  storageAvailablePerspectives: number[] | null,
  eligiblePerspectives: number[] | null
): boolean {
  const loginTrimmed = loginName?.trim() ?? ''
  if (storageOnlyLoad && loginTrimmed === '') {
    return (storageAvailablePerspectives ?? []).includes(ordinal)
  }
  if (eligiblePerspectives != null) {
    return eligiblePerspectives.includes(ordinal)
  }
  return false
}
