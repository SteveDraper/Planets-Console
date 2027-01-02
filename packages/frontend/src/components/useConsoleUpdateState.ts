import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { fetchConsoleUpdateState, type ConsoleUpdateState } from '../api/consoleUpdateClient'

const CONSOLE_UPDATE_STATE_KEY = ['console-update-state']
const POLL_INTERVAL_MS = 1000

/**
 * The server's one update, as every open tab sees it.
 *
 * Restarting is final: requests stop for good, because a console that answers later on this
 * address is the new one, and this page belongs to the old one.
 */
export function useConsoleUpdateState({
  isEnabled,
  isDialogOpen = false,
}: {
  isEnabled: boolean
  isDialogOpen?: boolean
}) {
  return useQuery({
    queryKey: CONSOLE_UPDATE_STATE_KEY,
    queryFn: fetchConsoleUpdateState,
    enabled: ({ state }) => isEnabled && state.data?.status !== 'restarting',
    refetchInterval: ({ state }) =>
      isDialogOpen || state.data?.status === 'downloading' || state.data?.status === 'preparing'
        ? POLL_INTERVAL_MS
        : false,
    retry: false,
    // The server is on this computer, so it answers even when the browser is offline.
    networkMode: 'always',
  })
}

/** Sends an update command, and shows the state that it returns. */
export function useConsoleUpdateCommand() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (sendCommand: () => Promise<ConsoleUpdateState>) => sendCommand(),
    networkMode: 'always',
    onSuccess: async (returnedState) => {
      // A poll that began before the command could still bring the state from before it.
      await queryClient.cancelQueries({ queryKey: CONSOLE_UPDATE_STATE_KEY })
      queryClient.setQueryData<ConsoleUpdateState>(CONSOLE_UPDATE_STATE_KEY, (knownState) =>
        knownState?.status === 'restarting' ? knownState : returnedState
      )
    },
  })
}
