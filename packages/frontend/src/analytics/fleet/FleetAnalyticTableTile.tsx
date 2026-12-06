import { FleetTableView } from './FleetTableView'
import type { AnalyticShellScope } from '../../api/bff'
import { useBackfillEarlierTurnsSetting } from '../../components/useBackfillEarlierTurnsSetting'
import { useTurnRacePlayerLabels } from '../../lib/turnRacePlayerLabels'
import { useFleetStreamPlayersById } from './fleetStreamPlayersContext'
import { useFleetComponentCatalogQuery } from './useFleetComponentCatalogQuery'

type FleetAnalyticTableTileProps = {
  analyticScope: AnalyticShellScope | null
  fetchEnabled: boolean
}

export function FleetAnalyticTableTile({
  analyticScope,
  fetchEnabled,
}: FleetAnalyticTableTileProps) {
  const streamPlayersById = useFleetStreamPlayersById()
  const catalogEnabled = fetchEnabled && analyticScope != null
  const componentCatalog = useFleetComponentCatalogQuery(analyticScope, catalogEnabled)
  const racePlayerLabels = useTurnRacePlayerLabels(analyticScope, catalogEnabled)
  const { isOn: isBackfillOn } = useBackfillEarlierTurnsSetting(analyticScope?.gameId ?? null)

  if (analyticScope == null) {
    return (
      <div className="p-4 text-sm text-gray-400">
        Load game info and choose a turn and viewpoint to load this analytic.
      </div>
    )
  }

  return (
    <FleetTableView
      componentCatalog={componentCatalog}
      streamPlayersById={streamPlayersById}
      racePlayerLabels={racePlayerLabels}
      isBackfillOn={isBackfillOn}
    />
  )
}
