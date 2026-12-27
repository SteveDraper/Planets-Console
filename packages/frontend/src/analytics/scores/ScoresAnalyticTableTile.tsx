import { useEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import type {
  AnalyticShellScope,
  ScoresInferenceRowDetail,
  ScoresTableWithInferenceData,
  TableDataResponse,
} from '../../api/bff'
import { useBackfillEarlierTurnsSetting } from '../../components/useBackfillEarlierTurnsSetting'
import { usePersistStoreHydrated } from '../../lib/usePersistStoreHydrated'
import { usePlayerNames } from '../../shell/usePlayerNames'
import { useAnalyticDiagnosticsStore } from '../../stores/analyticDiagnostics'
import { useScoresTablePreferencesStore } from '../../stores/scoresTablePreferences'
import { AnalyticTableGrid } from '../AnalyticTableGrid'
import type { ShellAnalyticTableViewProps } from '../shellAnalyticRegistry'
import { scoresDiagnosticsFromTable } from './diagnosticsFromTable'
import { ScoresTableView } from './ScoresTableView'
import { scoresAnalyticTableQueryOptions } from './scoresAnalyticTableQueryOptions'
import { withPlayerColumn } from './scoresTableData'
import { useScoresShellStreamSession } from './scoresShellSession'

function buildScoresTableWithInference(
  data: TableDataResponse,
  inferenceByRow: ScoresInferenceRowDetail[]
): ScoresTableWithInferenceData {
  return {
    analyticId: data.analyticId,
    columns: data.columns,
    rows: data.rows,
    includeBuildInference: true,
    inferenceByRow,
  }
}

function ScoresAnalyticTableBody({
  analyticScope,
  fetchEnabled,
}: {
  analyticScope: AnalyticShellScope
  fetchEnabled: boolean
}) {
  const scoresTableParams = useScoresTablePreferencesStore((s) => s.scoresTableParams)
  const setScoresDiagnostics = useAnalyticDiagnosticsStore((state) => state.setScoresDiagnostics)
  const { data: scoresTable, isPending, error } = useQuery({
    ...scoresAnalyticTableQueryOptions(analyticScope, scoresTableParams),
    enabled: fetchEnabled,
  })
  const playerNames = usePlayerNames(analyticScope)
  const data = scoresTable != null ? withPlayerColumn(scoresTable, playerNames) : undefined
  const { inferenceByRow, globalInferencePause } = useScoresShellStreamSession()
  const { isOn: isBackfillOn } = useBackfillEarlierTurnsSetting(analyticScope.gameId)
  const scoresTableWithInference =
    data != null && inferenceByRow != null
      ? buildScoresTableWithInference(data, inferenceByRow)
      : null

  useEffect(() => {
    if (scoresTableWithInference != null) {
      setScoresDiagnostics(
        scoresDiagnosticsFromTable(scoresTableWithInference, analyticScope, playerNames)
      )
      return
    }
    setScoresDiagnostics(null)
  }, [analyticScope, playerNames, scoresTableWithInference, setScoresDiagnostics])

  if (scoresTableWithInference != null) {
    return (
      <ScoresTableView
        data={scoresTableWithInference}
        analyticScope={analyticScope}
        playerNames={playerNames}
        globalInferencePause={globalInferencePause}
        isBackfillOn={isBackfillOn}
      />
    )
  }
  return <AnalyticTableGrid isPending={isPending} error={error} data={data} />
}

/** Scores table body. The shell-lived stream owns the inference session. */
export function ScoresAnalyticTableTile({
  analyticScope,
  fetchEnabled,
}: ShellAnalyticTableViewProps) {
  const scoresPreferencesHydrated = usePersistStoreHydrated(useScoresTablePreferencesStore)
  const scoresFetchEnabled = fetchEnabled && scoresPreferencesHydrated

  if (analyticScope == null) {
    return (
      <div className="p-4 text-sm text-gray-400">
        Load game info and choose a turn and viewpoint to load this analytic.
      </div>
    )
  }

  return (
    <ScoresAnalyticTableBody
      analyticScope={analyticScope}
      fetchEnabled={scoresFetchEnabled}
    />
  )
}
