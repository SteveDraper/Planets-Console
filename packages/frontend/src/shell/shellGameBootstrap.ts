import type { QueryClient } from '@tanstack/react-query'
import { buildGameInfoShellContext } from '../lib/gameInfoShell'
import { loadGameFromStorage, type StorageGameLoadResult } from '../lib/loadGameFromStorage'
import { fetchStoredGameInfo, type GameInfoResponse } from '../api/bff'
import type { ApplyGameInfoRefreshOptions } from '../stores/shell'
import { useShellStore } from '../stores/shell'
import { invalidateShellGameQueries } from './invalidateShellGameQueries'

export type ShellGameBootstrapResult =
  | { kind: 'stored-info'; data: GameInfoResponse }
  | { kind: 'storage-only'; data: StorageGameLoadResult }

export async function fetchShellGameBootstrap(
  gameId: string,
  loginName: string
): Promise<ShellGameBootstrapResult> {
  if (loginName.trim()) {
    return {
      kind: 'stored-info',
      data: await fetchStoredGameInfo(gameId),
    }
  }
  return {
    kind: 'storage-only',
    data: await loadGameFromStorage(gameId),
  }
}

export type ApplyShellGameBootstrapOptions = {
  /** When true, storage-only bootstrap sets viewpoint from stored turn data instead of keeping shell override. */
  storageOnlyUseDefaultViewpoint?: boolean
}

function storageOnlyRefreshOptions(
  loaded: StorageGameLoadResult,
  options: ApplyShellGameBootstrapOptions | undefined
): ApplyGameInfoRefreshOptions {
  const refreshOptions: ApplyGameInfoRefreshOptions = {
    storageOnlyLoad: true,
    storageAvailablePerspectives: loaded.storedPerspectives,
  }
  if (options?.storageOnlyUseDefaultViewpoint) {
    refreshOptions.perspectiveOverrideOrdinal = loaded.defaultViewpointOrdinal
  }
  return refreshOptions
}

export function applyShellGameBootstrapResult(
  queryClient: QueryClient,
  gameId: string,
  result: ShellGameBootstrapResult,
  options?: ApplyShellGameBootstrapOptions
): void {
  const applyGameInfoRefresh = useShellStore.getState().applyGameInfoRefresh
  const change =
    result.kind === 'storage-only'
      ? applyGameInfoRefresh(
          gameId,
          buildGameInfoShellContext(result.data.gameInfo),
          storageOnlyRefreshOptions(result.data, options)
        )
      : applyGameInfoRefresh(gameId, buildGameInfoShellContext(result.data))
  void invalidateShellGameQueries(queryClient, gameId, change)
}
