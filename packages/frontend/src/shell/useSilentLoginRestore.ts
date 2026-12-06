import { useEffect, useRef, useState } from 'react'
import { probeCredentials } from '../api/credentialsClient'
import { readRememberedLoginUsername } from '../lib/rememberedLoginUsername'
import { useSessionStore } from '../stores/session'

export type SilentLoginRestoreStatus = 'pending' | 'restored' | 'failed' | 'skipped'

type CredentialProbeStatus = Exclude<SilentLoginRestoreStatus, 'skipped'>

/**
 * After shell hydration: credential probe for remembered username.
 * On success adopts the name (silent login restore). On failure signals the login modal.
 */
export function useSilentLoginRestore(enabled: boolean): {
  status: SilentLoginRestoreStatus
  shouldOpenLoginModal: boolean
  clearShouldOpenLoginModal: () => void
} {
  const adoptLoginName = useSessionStore((s) => s.adoptLoginName)
  const [rememberedUsername] = useState(readRememberedLoginUsername)
  const [probeStatus, setProbeStatus] = useState<CredentialProbeStatus>('pending')
  const [shouldOpenLoginModal, setShouldOpenLoginModal] = useState(false)
  const startedRef = useRef(false)

  useEffect(() => {
    if (!enabled || !rememberedUsername || startedRef.current) return
    startedRef.current = true

    let cancelled = false
    void (async () => {
      try {
        const present = await probeCredentials(rememberedUsername)
        if (cancelled) return
        if (present) {
          adoptLoginName(rememberedUsername)
          setProbeStatus('restored')
        } else {
          setProbeStatus('failed')
          setShouldOpenLoginModal(true)
        }
      } catch {
        if (cancelled) return
        setProbeStatus('failed')
        setShouldOpenLoginModal(true)
      }
    })()

    return () => {
      cancelled = true
    }
  }, [enabled, rememberedUsername, adoptLoginName])

  const status: SilentLoginRestoreStatus =
    enabled && !rememberedUsername ? 'skipped' : probeStatus

  return {
    status,
    shouldOpenLoginModal,
    clearShouldOpenLoginModal: () => setShouldOpenLoginModal(false),
  }
}
