import { BACKFILL_EARLIER_TURNS_SETTING } from '../api/perGameSettingsClient'
import { usePerGameSetting, usePerGameSettingEditor } from './usePerGameSetting'

/** No value yet reads as off. */
function isBackfillOn(value: boolean | undefined): boolean {
  return value ?? false
}

/** Whether the game's saved Backfill earlier turns choice is on. */
export function useIsBackfillEarlierTurnsOn(gameId: string | null): boolean {
  return isBackfillOn(usePerGameSetting(BACKFILL_EARLIER_TURNS_SETTING, gameId).savedValue)
}

/** The Backfill earlier turns choice, for the control that changes it. */
export function useBackfillEarlierTurnsSetting(gameId: string | null) {
  const { shownValue, canEdit, error, save } = usePerGameSettingEditor(
    BACKFILL_EARLIER_TURNS_SETTING,
    gameId
  )
  return { isOn: isBackfillOn(shownValue), canEdit, error, setOn: save }
}
