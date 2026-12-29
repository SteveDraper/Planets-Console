import { useQuery } from '@tanstack/react-query'
import type { AnalyticShellScope } from '../../api/bff'
import { SEARCH_EFFORT_LEVEL_SETTING } from '../../api/perGameSettingsClient'
import { usePerGameSetting } from '../../components/usePerGameSetting'
import { usePersistStoreHydrated } from '../../lib/usePersistStoreHydrated'
import { useScoresTablePreferencesStore } from '../../stores/scoresTablePreferences'
import { scoresAnalyticTableQueryOptions } from './scoresAnalyticTableQueryOptions'
import type { ScoresShellSession } from './scoresShellSession'
import { useGlobalInferencePause } from './useGlobalInferencePause'
import { useScoresInferenceByRow } from './useScoresInferenceByRow'

/**
 * Scoreboard inference session for an enabled scores row.
 * Build inference off leaves the session connected to nothing, including when
 * map mode greys the row and the table tile is unmounted.
 */
export function useScoresShellStream(
  analyticScope: AnalyticShellScope | null,
  enabled: boolean,
): ScoresShellSession {
  const scoresPreferencesHydrated = usePersistStoreHydrated(useScoresTablePreferencesStore)
  const scoresTableParams = useScoresTablePreferencesStore((state) => state.scoresTableParams)
  const streamEnabled =
    enabled && scoresPreferencesHydrated && scoresTableParams.includeBuildInference
  const { data } = useQuery({
    ...scoresAnalyticTableQueryOptions(analyticScope, scoresTableParams),
    enabled: streamEnabled && analyticScope != null,
  })
  const searchEffortLevel = usePerGameSetting(
    SEARCH_EFFORT_LEVEL_SETTING,
    streamEnabled && analyticScope != null ? analyticScope.gameId : null,
  )
  const inferenceEnabled = streamEnabled && data?.buildInferenceAvailable !== false
  const buildInferenceAvailable = data == null ? undefined : data.buildInferenceAvailable !== false
  const globalInferencePause = useGlobalInferencePause(
    analyticScope,
    streamEnabled && buildInferenceAvailable === true,
  )
  const { inferenceByRow } = useScoresInferenceByRow(
    data,
    analyticScope,
    inferenceEnabled,
    globalInferencePause,
    searchEffortLevel,
  )
  return { inferenceByRow, globalInferencePause }
}
