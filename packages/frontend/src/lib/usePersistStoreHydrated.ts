import { useCallback, useSyncExternalStore } from 'react'

export type PersistHydratableStore = {
  persist: {
    hasHydrated: () => boolean
    onFinishHydration: (fn: () => void) => () => void
  }
}

/** Tracks Zustand persist rehydration so queries can wait for stored shell state. */
export function usePersistStoreHydrated(store: PersistHydratableStore): boolean {
  const subscribe = useCallback(
    (onHydrationFinished: () => void) => store.persist.onFinishHydration(onHydrationFinished),
    [store]
  )
  const getHasHydrated = useCallback(() => store.persist.hasHydrated(), [store])
  return useSyncExternalStore(subscribe, getHasHydrated, getHasHydrated)
}
