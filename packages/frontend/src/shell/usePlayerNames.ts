import { useMemo } from 'react'
import type { AnalyticShellScope } from '../api/bff'
import { playerNamesFrom, type PlayerNames } from '../lib/playerNames'
import { useShellStore } from '../stores/shell'
import { useTurnRosterUsernames } from './useTurnRosterUsernames'

/** Player names of the open game at the scope's turn. */
export function usePlayerNames(analyticScope: AnalyticShellScope | null): PlayerNames {
  const perspectives = useShellStore((s) => s.gameInfoContext?.perspectives)
  const turnUsernames = useTurnRosterUsernames(analyticScope)
  const turn = analyticScope?.turn ?? null
  return useMemo(
    () => playerNamesFrom(perspectives ?? [], turn, turnUsernames),
    [perspectives, turn, turnUsernames]
  )
}
