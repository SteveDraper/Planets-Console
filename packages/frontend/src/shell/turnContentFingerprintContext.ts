import { createContext, useContext } from 'react'

/**
 * Fingerprint of the turn content behind the shell's analytic scope
 * (`ShellContext.turnContentFingerprint`, from the shell's own turn-ensure query). Null outside a
 * provider and until that ensure has answered.
 */
export const TurnContentFingerprintContext = createContext<string | null>(null)

/**
 * The provided turn content fingerprint. A refetch that returns the same content keeps it; a
 * re-stored turn moves it once the refetch has resolved.
 */
export function useTurnContentFingerprint(): string | null {
  return useContext(TurnContentFingerprintContext)
}
