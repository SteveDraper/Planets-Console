import { useCallback, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  buildGameInfoShellContext,
  LOGIN_REQUIRED_FOR_GAME_SELECTION,
} from '../lib/gameInfoShell'
import { loadGameFromStorage, type StorageGameLoadResult } from '../lib/loadGameFromStorage'
import {
  fetchLoadAllTurnsStatus,
  fetchStoredGameInfo,
  loadAllTurnsWithProgress,
  refreshGameInfo,
  type GameInfoResponse,
  type LoadAllProgressUpdate,
  type LoadAllTurnsResponse,
} from '../api/bff'
import type { GameSelectionOptions } from '../components/GameControl'
import { useSessionStore } from '../stores/session'
import { useShellStore } from '../stores/shell'
import { formatFinalTurnLoadFailuresMessage } from './finalTurnLoadFailuresMessage'
import { invalidateShellGameQueries } from './invalidateShellGameQueries'
import {
  idleLoadAllActivity,
  isLoadAllActivityPending,
  loadAllProgressFromActivity,
  streamingLoadAllActivity,
  type LoadAllActivity,
} from './loadAllActivity'
import { reportCredentialSensitiveFailure } from './reportCredentialSensitiveFailure'

export type UseShellGameSelectionOptions = {
  reportShellError: (message: string) => void
}

export type LoadAllTurnsVars = {
  gameId: string
  username: string
}

function reportLoadAllFailure(
  result: LoadAllTurnsResponse,
  reportShellError: (message: string) => void
): void {
  const failures = result.final_turn_load_failures ?? []
  if (failures.length === 0) {
    return
  }
  const perspectives = useShellStore.getState().gameInfoContext?.perspectives ?? []
  reportShellError(formatFinalTurnLoadFailuresMessage(failures, perspectives))
}

/** Game refresh, load-all (header or on commit), and a single activity model for the shell. */
export function useShellGameSelection({
  reportShellError,
}: UseShellGameSelectionOptions) {
  const queryClient = useQueryClient()
  const loginName = useSessionStore((s) => s.name)
  const selectedGameId = useShellStore((s) => s.selectedGameId)
  const gameInfoContext = useShellStore((s) => s.gameInfoContext)
  const applyGameInfoRefresh = useShellStore((s) => s.applyGameInfoRefresh)
  const clearStorageOnlyLoad = useShellStore((s) => s.clearStorageOnlyLoad)

  const [loadAllActivity, setLoadAllActivity] = useState<LoadAllActivity>(idleLoadAllActivity)

  const loadAllTurnsMutation = useMutation({
    mutationFn: async (vars: LoadAllTurnsVars): Promise<LoadAllTurnsResponse> => {
      setLoadAllActivity(streamingLoadAllActivity())
      try {
        const result = await loadAllTurnsWithProgress(
          vars.gameId,
          { username: vars.username },
          (progress: LoadAllProgressUpdate) => {
            setLoadAllActivity({ phase: 'streaming', progress })
          }
        )
        reportLoadAllFailure(result, reportShellError)
        return result
      } finally {
        setLoadAllActivity(idleLoadAllActivity)
      }
    },
    retry: false,
    // A load-all stores turns and may rewrite game info, so the context is always rebuilt from
    // stored info. Refresh-with-load-all runs load-all from its own onSuccess, so this is the
    // last context write.
    onSuccess: async (_data, vars) => {
      clearStorageOnlyLoad()
      const storedGameInfo = await fetchStoredGameInfo(vars.gameId)
      applyGameInfoRefresh(vars.gameId, buildGameInfoShellContext(storedGameInfo))
      await invalidateShellGameQueries(queryClient, vars.gameId, 'turns-loaded')
    },
    onError: (err) => {
      if (reportCredentialSensitiveFailure(err)) {
        return
      }
      const message =
        err instanceof Error
          ? err.message
          : typeof err === 'string'
            ? err
            : 'Load all turns failed'
      reportShellError(message)
    },
  })

  const executeLoadAllTurns = useCallback(
    (vars: LoadAllTurnsVars) => loadAllTurnsMutation.mutateAsync(vars),
    [loadAllTurnsMutation]
  )

  const refreshGameMutation = useMutation({
    mutationFn: async (vars: {
      gameId: string
      username: string
      loadAllTurns?: boolean
    }): Promise<
      | { source: 'refresh'; gameInfo: GameInfoResponse }
      | { source: 'storage'; load: StorageGameLoadResult }
    > => {
      const username = vars.username.trim()
      if (username) {
        const gameInfo = await refreshGameInfo(vars.gameId, {
          username,
        })
        return { source: 'refresh', gameInfo }
      }
      return { source: 'storage', load: await loadGameFromStorage(vars.gameId) }
    },
    retry: false,
    onSuccess: async (data, vars) => {
      if (data.source === 'storage') {
        const { load } = data
        const change = applyGameInfoRefresh(
          vars.gameId,
          buildGameInfoShellContext(load.gameInfo),
          {
            storageOnlyLoad: true,
            storageAvailablePerspectives: load.storedPerspectives,
            perspectiveOverrideOrdinal: load.defaultViewpointOrdinal,
          }
        )
        void invalidateShellGameQueries(queryClient, vars.gameId, change)
        return
      }
      clearStorageOnlyLoad()
      const change = applyGameInfoRefresh(vars.gameId, buildGameInfoShellContext(data.gameInfo))
      void invalidateShellGameQueries(queryClient, vars.gameId, change)
      if (vars.loadAllTurns) {
        // Awaited so the refresh stays pending through the load-all and its context rebuild.
        await executeLoadAllTurns({ gameId: vars.gameId, username: vars.username.trim() })
      }
    },
    onError: (err) => {
      if (reportCredentialSensitiveFailure(err)) {
        return
      }
      const message =
        err instanceof Error ? err.message : typeof err === 'string' ? err : 'Game refresh failed'
      reportShellError(message)
    },
    onSettled: () => {
      setLoadAllActivity((current) =>
        current.phase === 'awaiting-refresh' ? idleLoadAllActivity : current
      )
    },
  })

  const { data: loadAllTurnsStatus } = useQuery({
    queryKey: ['bff', 'games', selectedGameId, 'load-all-status', loginName?.trim() ?? ''],
    queryFn: () => fetchLoadAllTurnsStatus(selectedGameId!, loginName!.trim()),
    enabled: Boolean(selectedGameId && loginName?.trim() && gameInfoContext != null),
    staleTime: 30_000,
  })

  const handleCommitGameSelection = useCallback(
    (gameId: string, options?: GameSelectionOptions) => {
      const { name } = useSessionStore.getState()
      if (options?.loadAllTurns) {
        setLoadAllActivity({ phase: 'awaiting-refresh' })
      }
      refreshGameMutation.mutate({
        gameId,
        username: name?.trim() ?? '',
        loadAllTurns: options?.loadAllTurns,
      })
    },
    [refreshGameMutation]
  )

  const handleLoadAllTurns = useCallback(() => {
    if (!selectedGameId) return
    const { name } = useSessionStore.getState()
    const username = name?.trim() ?? ''
    if (!username) {
      reportShellError(LOGIN_REQUIRED_FOR_GAME_SELECTION)
      return
    }
    loadAllTurnsMutation.mutate({
      gameId: selectedGameId,
      username,
    })
  }, [selectedGameId, loadAllTurnsMutation, reportShellError])

  /** After silent restore or login exchange: refresh unfinished selected game (no turn auto-advance). */
  const refreshUnfinishedSelectedGame = useCallback(() => {
    const { name } = useSessionStore.getState()
    const username = name?.trim() ?? ''
    if (!username) return
    const { selectedGameId: gameId, gameInfoContext: ctx } = useShellStore.getState()
    if (!gameId || ctx == null || ctx.isGameFinished) return
    refreshGameMutation.mutate({ gameId, username })
  }, [refreshGameMutation])

  const isLoadAllTurnsDisabled =
    !loginName?.trim() ||
    loadAllTurnsStatus?.complete === true ||
    gameInfoContext == null

  const loadAllProgress = loadAllProgressFromActivity(loadAllActivity)
  const isLoadAllTurnsPending = isLoadAllActivityPending(loadAllActivity)

  return {
    loadAllProgress,
    loadAllTurnsStatus,
    handleCommitGameSelection,
    handleLoadAllTurns,
    refreshUnfinishedSelectedGame,
    isGameRefreshPending: refreshGameMutation.isPending,
    isLoadAllTurnsDisabled,
    isLoadAllTurnsPending,
  }
}
