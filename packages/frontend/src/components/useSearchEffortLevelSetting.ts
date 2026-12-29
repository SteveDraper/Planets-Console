import { SEARCH_EFFORT_LEVEL_SETTING, type SearchEffortLevel } from '../api/perGameSettingsClient'
import { usePerGameSettingEditor } from './usePerGameSetting'

/** Every search effort level with its label, in ascending order of effort. */
export const SEARCH_EFFORT_LEVEL_LABELS: Record<SearchEffortLevel, string> = {
  fast: 'Fast',
  balanced: 'Balanced',
  thorough: 'Thorough',
}

export function isSearchEffortLevel(value: string): value is SearchEffortLevel {
  return Object.hasOwn(SEARCH_EFFORT_LEVEL_LABELS, value)
}

/** The search effort level, for the control that changes it. */
export function useSearchEffortLevelSetting(gameId: string | null) {
  return usePerGameSettingEditor(SEARCH_EFFORT_LEVEL_SETTING, gameId)
}
