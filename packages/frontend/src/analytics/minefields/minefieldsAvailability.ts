import type { GameSettings } from '../../api/bff'

export const INACTIVE_REASON_NO_MINEFIELDS = 'nominefields'

export const MINEFIELDS_INACTIVE_HINT = 'This game has no minefields'

/**
 * Mirror GameSettings.nominefields so the sidebar can grey before the analytic is enabled.
 */
export function minefieldsInactiveReasonFromGameSettings(settings: GameSettings): string | null {
  return settings.nominefields ? INACTIVE_REASON_NO_MINEFIELDS : null
}

export function minefieldsInactiveHint(reason: string | null | undefined): string {
  if (reason === INACTIVE_REASON_NO_MINEFIELDS || reason == null || reason === '') {
    return MINEFIELDS_INACTIVE_HINT
  }
  return `Minefields unavailable (${reason})`
}
