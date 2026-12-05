import { useCallback, useMemo } from 'react'
import { playerIdForPerspectiveOrdinal } from '../../lib/gameInfoShell'
import { deriveSelectedViewpointOrdinal } from '../../shell/shellContext'
import { useEligiblePerspectives } from '../../shell/useEligiblePerspectives'
import { useSessionStore } from '../../stores/session'
import { useShellStore } from '../../stores/shell'
import { useFleetPlayerVisibilityStore } from '../../stores/fleetPlayerVisibility'
import {
  orderFleetSidebarPlayers,
  resolveFleetPlayerVisible,
} from './fleetPlayerVisibilityPolicy'

type UseOrderedFleetPlayersOptions = {
  /** When true, only players with fleet visibility enabled are returned. */
  visibleOnly?: boolean
}

export function useOrderedFleetPlayers(options: UseOrderedFleetPlayersOptions = {}) {
  const { visibleOnly = false } = options
  const gameInfoContext = useShellStore((s) => s.gameInfoContext)
  const perspectiveOverrideOrdinal = useShellStore((s) => s.perspectiveOverrideOrdinal)
  const storageOnlyLoad = useShellStore((s) => s.storageOnlyLoad)
  const storageAvailablePerspectives = useShellStore((s) => s.storageAvailablePerspectives)
  const loginName = useSessionStore((s) => s.name)
  const eligiblePerspectives = useEligiblePerspectives()
  const visibilityOverrides = useFleetPlayerVisibilityStore((state) => state.overrides)

  const shellPlayers = gameInfoContext?.perspectives ?? []
  const viewpointPlayerId = useMemo(() => {
    const selectedOrdinal = deriveSelectedViewpointOrdinal({
      gameInfoContext,
      perspectiveOverrideOrdinal,
      loginName,
      storageOnlyLoad,
      storageAvailablePerspectives,
      eligiblePerspectives,
    })
    return playerIdForPerspectiveOrdinal(shellPlayers, selectedOrdinal)
  }, [
    gameInfoContext,
    perspectiveOverrideOrdinal,
    loginName,
    storageOnlyLoad,
    storageAvailablePerspectives,
    eligiblePerspectives,
    shellPlayers,
  ])

  const orderedPlayers = useMemo(
    () => orderFleetSidebarPlayers(shellPlayers, viewpointPlayerId),
    [shellPlayers, viewpointPlayerId]
  )

  const players = useMemo(() => {
    if (!visibleOnly) {
      return orderedPlayers
    }
    return orderedPlayers.filter((player) =>
      resolveFleetPlayerVisible(player.playerId, viewpointPlayerId, visibilityOverrides)
    )
  }, [orderedPlayers, visibleOnly, viewpointPlayerId, visibilityOverrides])

  const isPlayerVisible = useCallback(
    (playerId: number) =>
      resolveFleetPlayerVisible(playerId, viewpointPlayerId, visibilityOverrides),
    [viewpointPlayerId, visibilityOverrides]
  )

  return {
    players,
    viewpointPlayerId,
    isPlayerVisible,
  }
}
