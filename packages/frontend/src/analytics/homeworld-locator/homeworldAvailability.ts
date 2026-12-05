import type { GameSettings } from '../../api/bff'
import {
  INACTIVE_REASON_NO_HOMEWORLD,
  INACTIVE_REASON_SCENARIO_OVERRIDE,
  INACTIVE_REASON_WANDERING_TRIBES,
} from './constants'

/** Mirror of Core ``HW_DISTRIBUTION_ONE_VS_CIRCLE`` (Ashes recipe signal). */
const HW_DISTRIBUTION_ONE_VS_CIRCLE = 4

/**
 * Mirror Core ``homeworld_locator_inactive_reason`` from GameInfo settings.
 * Catalog greying uses this so the sidebar can hint before the analytic is enabled.
 *
 * Scenario recipes have no name field -- detect Ashes via ``hwdistribution === 4``,
 * Crazy Intermix / Disunited Kingdoms via ``extraplanets > 0``.
 */
export function homeworldLocatorInactiveReasonFromGameSettings(
  settings: GameSettings
): string | null {
  if (settings.nohomeworld) {
    return INACTIVE_REASON_NO_HOMEWORLD
  }
  if (settings.wanderingtribescount > 0) {
    return INACTIVE_REASON_WANDERING_TRIBES
  }
  if (
    settings.hwdistribution === HW_DISTRIBUTION_ONE_VS_CIRCLE ||
    settings.extraplanets > 0
  ) {
    return INACTIVE_REASON_SCENARIO_OVERRIDE
  }
  return null
}
