import { useCallback, useEffect, useMemo, useRef } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  ensureTurnData,
  fetchStoredTurnPerspectives,
  type AnalyticShellScope,
} from '../api/bff'
import {
  LOGIN_REQUIRED_FOR_GAME_SELECTION,
  playerIdForPerspectiveOrdinal,
} from '../lib/gameInfoShell'
import { inboundRelationFromByPlayerId } from '../lib/turnRelations'
import { useSessionStore } from '../stores/session'
import { useShellStore } from '../stores/shell'
import {
  clearPlayerColorPaintContext,
  usePlayerColorsStore,
} from '../stores/playerColors'
import {
  deriveAnalyticScope,
  deriveSelectedViewpointOrdinal,
  deriveShellTurnMax,
  deriveShellViewpoints,
  deriveStoredPerspectivesTurn,
  deriveTurnBlockedNoLogin,
  deriveTurnControlMax,
  deriveTurnDataReady,
  deriveTurnEnsureEnabled,
  deriveTurnView,
  isViewpointChangeAllowed,
  nextSelectedTurn,
  shouldClearInProgressPerspectiveOverride,
  turnEnsureQueryKey,
  turnEnsureResultFromResponse,
  type ResolvedViewpoint,
  type ShellViewpointRow,
} from './shellContext'
import { useEligiblePerspectives } from './useEligiblePerspectives'

export type UseShellContextOptions = {
  reportShellError: (message: string) => void
}

export type ShellContext = {
  analyticScope: AnalyticShellScope | null
  turnEnsureEnabled: boolean
  turnEnsurePending: boolean
  turnEnsureIsError: boolean
  turnEnsureError: unknown
  turnDataReady: boolean
  /** Fingerprint of the current ensure answer's turn content; null until it has answered. */
  turnContentFingerprint: string | null
  turnBlockedNoLogin: boolean
  shellViewpoints: ShellViewpointRow[]
  selectedViewpointOrdinal: number | null
  onViewpointChange: (ordinal: number) => void
  /** Upper bound of the turn controls; null disables them (see `deriveTurnControlMax`). */
  turnControlMax: number | null
  selectedTurn: number | null
  isFuture: boolean
  futureTurnOffset: number
  setTurn: (turn: number) => void
  stepTurn: (delta: number) => void
}

export function useShellContext({ reportShellError }: UseShellContextOptions): ShellContext {
  const loginName = useSessionStore((s) => s.name)
  const credentialsRevision = useSessionStore((s) => s.credentialsRevision)

  const selectedGameId = useShellStore((s) => s.selectedGameId)
  const gameInfoContext = useShellStore((s) => s.gameInfoContext)
  const selectedTurn = useShellStore((s) => s.selectedTurn)
  const perspectiveOverrideOrdinal = useShellStore((s) => s.perspectiveOverrideOrdinal)
  const storageOnlyLoad = useShellStore((s) => s.storageOnlyLoad)
  const storageAvailablePerspectives = useShellStore((s) => s.storageAvailablePerspectives)
  const setSelectedTurn = useShellStore((s) => s.setSelectedTurn)
  const setPerspectiveOverrideOrdinal = useShellStore((s) => s.setPerspectiveOverrideOrdinal)
  const setStorageAvailablePerspectives = useShellStore((s) => s.setStorageAvailablePerspectives)

  const loginTrimmed = loginName?.trim() ?? ''
  const eligiblePerspectives = useEligiblePerspectives()

  const selectedViewpointOrdinal = useMemo(
    () =>
      deriveSelectedViewpointOrdinal({
        gameInfoContext,
        perspectiveOverrideOrdinal,
        loginName,
        storageOnlyLoad,
        storageAvailablePerspectives,
        eligiblePerspectives,
      }),
    [
      gameInfoContext,
      perspectiveOverrideOrdinal,
      loginName,
      storageOnlyLoad,
      storageAvailablePerspectives,
      eligiblePerspectives,
    ]
  )

  const shellTurnMax = useMemo(
    () => deriveShellTurnMax(gameInfoContext, selectedViewpointOrdinal),
    [gameInfoContext, selectedViewpointOrdinal]
  )

  const turnControlMax = useMemo(
    () => deriveTurnControlMax(gameInfoContext, selectedViewpointOrdinal),
    [gameInfoContext, selectedViewpointOrdinal]
  )

  const turnView = useMemo(
    () => deriveTurnView(selectedTurn, shellTurnMax),
    [selectedTurn, shellTurnMax]
  )

  const { dataTurn, futureOffset: futureTurnOffset, isFuture } = turnView

  const resolvedViewpoint = useMemo<ResolvedViewpoint | null>(
    () =>
      selectedViewpointOrdinal != null && shellTurnMax != null
        ? { ordinal: selectedViewpointOrdinal, turnMax: shellTurnMax }
        : null,
    [selectedViewpointOrdinal, shellTurnMax]
  )

  // Last resolved viewpoint of the selected game, so a pass through "unresolved" still clamps.
  const lastResolvedViewpoint = useRef<{
    gameId: string | null
    viewpoint: ResolvedViewpoint | null
  }>({ gameId: selectedGameId, viewpoint: null })
  useEffect(() => {
    const last = lastResolvedViewpoint.current
    const previousViewpoint = last.gameId === selectedGameId ? last.viewpoint : null
    lastResolvedViewpoint.current = {
      gameId: selectedGameId,
      viewpoint: resolvedViewpoint ?? previousViewpoint,
    }
    // Game switches reset the turn in the store; here only the viewpoint moves.
    const nextTurn = nextSelectedTurn(selectedTurn, {
      isGameSwitch: false,
      previousViewpoint,
      viewpoint: resolvedViewpoint,
    })
    if (nextTurn !== selectedTurn) {
      setSelectedTurn(nextTurn)
    }
  }, [selectedGameId, resolvedViewpoint, selectedTurn, setSelectedTurn])

  const scopeInputs = useMemo(
    () => ({
      selectedGameId,
      gameInfoContext,
      selectedTurn,
      perspectiveOverrideOrdinal,
      loginName,
      storageOnlyLoad,
      storageAvailablePerspectives,
      eligiblePerspectives,
      viewedDataTurn: dataTurn,
      turnUsernamesByPlayerId: null as ReadonlyMap<number, string> | null,
    }),
    [
      selectedGameId,
      gameInfoContext,
      selectedTurn,
      perspectiveOverrideOrdinal,
      loginName,
      storageOnlyLoad,
      storageAvailablePerspectives,
      eligiblePerspectives,
      dataTurn,
    ]
  )

  const analyticScopeForEnsure = useMemo(
    () => deriveAnalyticScope(scopeInputs),
    [scopeInputs]
  )

  const turnEnsureEnabled = deriveTurnEnsureEnabled(
    analyticScopeForEnsure,
    loginName,
    storageOnlyLoad
  )

  const {
    data: turnEnsureData,
    isSuccess: turnEnsureSuccess,
    isPending: turnEnsurePending,
    isError: turnEnsureIsError,
    error: turnEnsureError,
  } = useQuery({
    queryKey: turnEnsureQueryKey(analyticScopeForEnsure, loginName, credentialsRevision),
    queryFn: async () => {
      const { name } = useSessionStore.getState()
      const user = name?.trim() ?? ''
      if (!analyticScopeForEnsure) {
        throw new Error('Missing shell scope')
      }
      const response = await ensureTurnData(analyticScopeForEnsure.gameId, {
        turn: analyticScopeForEnsure.turn,
        perspective: analyticScopeForEnsure.perspective,
        username: user,
      })
      return turnEnsureResultFromResponse(response)
    },
    enabled: turnEnsureEnabled,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  })

  const turnUsernamesByPlayerId = turnEnsureData?.turnUsernamesByPlayerId ?? null
  const turnRelations = turnEnsureData?.turnRelations ?? null
  const turnContentFingerprint = turnEnsureData?.turnContentFingerprint ?? null

  const shellInputs = useMemo(
    () => ({
      selectedGameId,
      gameInfoContext,
      selectedTurn,
      perspectiveOverrideOrdinal,
      loginName,
      storageOnlyLoad,
      storageAvailablePerspectives,
      eligiblePerspectives,
      viewedDataTurn: dataTurn,
      turnUsernamesByPlayerId,
    }),
    [
      selectedGameId,
      gameInfoContext,
      selectedTurn,
      perspectiveOverrideOrdinal,
      loginName,
      storageOnlyLoad,
      storageAvailablePerspectives,
      eligiblePerspectives,
      dataTurn,
      turnUsernamesByPlayerId,
    ]
  )

  useEffect(() => {
    if (selectedTurn != null && selectedTurn < 1) {
      setSelectedTurn(1)
    }
  }, [selectedTurn, setSelectedTurn])

  const shellViewpoints = useMemo(() => deriveShellViewpoints(shellInputs), [shellInputs])

  useEffect(() => {
    if (!turnEnsureSuccess || turnRelations == null || gameInfoContext == null) {
      clearPlayerColorPaintContext()
      return
    }
    const viewpointPlayerId = playerIdForPerspectiveOrdinal(
      gameInfoContext.perspectives,
      selectedViewpointOrdinal
    )
    if (viewpointPlayerId == null) {
      clearPlayerColorPaintContext()
      return
    }
    usePlayerColorsStore.getState().setPaintContext({
      viewpointPlayerId,
      inboundRelationFromByPlayerId: inboundRelationFromByPlayerId(
        turnRelations,
        viewpointPlayerId
      ),
      rosterPlayerIds: gameInfoContext.perspectives.map((p) => p.playerId),
    })
  }, [
    turnEnsureSuccess,
    turnRelations,
    gameInfoContext,
    selectedViewpointOrdinal,
  ])

  useEffect(() => {
    if (
      shouldClearInProgressPerspectiveOverride(
        eligiblePerspectives,
        perspectiveOverrideOrdinal
      )
    ) {
      setPerspectiveOverrideOrdinal(null)
    }
  }, [
    eligiblePerspectives,
    perspectiveOverrideOrdinal,
    setPerspectiveOverrideOrdinal,
  ])

  const onViewpointChange = useCallback(
    (ordinal: number) => {
      if (
        !isViewpointChangeAllowed(
          ordinal,
          loginName,
          storageOnlyLoad,
          storageAvailablePerspectives,
          eligiblePerspectives
        )
      ) {
        return
      }
      setPerspectiveOverrideOrdinal(ordinal)
    },
    [
      loginName,
      setPerspectiveOverrideOrdinal,
      storageOnlyLoad,
      storageAvailablePerspectives,
      eligiblePerspectives,
    ]
  )

  const setTurn = useCallback(
    (absolute: number) => {
      if (turnControlMax == null) return
      setSelectedTurn(Math.max(1, Math.round(absolute)))
    },
    [turnControlMax, setSelectedTurn]
  )

  const stepTurn = useCallback(
    (delta: number) => {
      if (turnControlMax == null || selectedTurn == null) return
      setTurn(selectedTurn + delta)
    },
    [turnControlMax, selectedTurn, setTurn]
  )

  const analyticScope = useMemo(() => deriveAnalyticScope(shellInputs), [shellInputs])

  const turnEnsureFailureSeen = useRef(false)
  useEffect(() => {
    if (turnEnsureIsError && turnEnsureError) {
      if (!turnEnsureFailureSeen.current) {
        turnEnsureFailureSeen.current = true
        reportShellError(
          turnEnsureError instanceof Error
            ? turnEnsureError.message
            : 'Failed to load turn data'
        )
      }
    } else {
      turnEnsureFailureSeen.current = false
    }
  }, [turnEnsureIsError, turnEnsureError, reportShellError])

  const storedPerspectivesTurn = deriveStoredPerspectivesTurn(selectedTurn, turnControlMax)
  const storageTurnResyncSeen = useRef<{ gameId: string; turn: number } | null>(null)
  useEffect(() => {
    if (!storageOnlyLoad || loginTrimmed || !selectedGameId || storedPerspectivesTurn == null) {
      storageTurnResyncSeen.current = null
      return
    }
    const seen = storageTurnResyncSeen.current
    if (seen?.gameId === selectedGameId && seen.turn === storedPerspectivesTurn) {
      return
    }

    let cancelled = false
    const resyncKey = { gameId: selectedGameId, turn: storedPerspectivesTurn }
    void fetchStoredTurnPerspectives(selectedGameId, storedPerspectivesTurn)
      .then(({ perspectives }) => {
        if (cancelled) return
        if (perspectives.length === 0) {
          setStorageAvailablePerspectives([])
          reportShellError(LOGIN_REQUIRED_FOR_GAME_SELECTION)
          return
        }
        setStorageAvailablePerspectives(perspectives)
        const currentOrdinal = useShellStore.getState().perspectiveOverrideOrdinal
        if (currentOrdinal != null && perspectives.includes(currentOrdinal)) {
          return
        }
        const nextOrdinal = perspectives[0]
        if (nextOrdinal != null) {
          setPerspectiveOverrideOrdinal(nextOrdinal)
        }
      })
      .catch((err: unknown) => {
        if (cancelled) return
        reportShellError(
          err instanceof Error ? err.message : LOGIN_REQUIRED_FOR_GAME_SELECTION
        )
      })
      .finally(() => {
        if (!cancelled) {
          storageTurnResyncSeen.current = resyncKey
        }
      })

    return () => {
      cancelled = true
    }
  }, [
    storageOnlyLoad,
    loginTrimmed,
    selectedGameId,
    storedPerspectivesTurn,
    setStorageAvailablePerspectives,
    setPerspectiveOverrideOrdinal,
    reportShellError,
  ])

  const turnBlockedNoLogin = deriveTurnBlockedNoLogin(analyticScope, loginName, storageOnlyLoad)
  const turnDataReady = deriveTurnDataReady(turnEnsureEnabled, turnEnsureSuccess)

  return {
    analyticScope,
    turnEnsureEnabled,
    turnEnsurePending,
    turnEnsureIsError,
    turnEnsureError,
    turnDataReady,
    turnContentFingerprint,
    turnBlockedNoLogin,
    shellViewpoints,
    selectedViewpointOrdinal,
    onViewpointChange,
    turnControlMax,
    selectedTurn,
    isFuture,
    futureTurnOffset,
    setTurn,
    stepTurn,
  }
}
