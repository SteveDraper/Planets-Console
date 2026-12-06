import { useCallback, useMemo, useRef, useState, type ReactNode } from 'react'
import type { MapInteractionContributor } from './mapInteractionContributorTypes'
import {
  MapInteractionHitStateContext,
  MapInteractionRegistryContext,
  type MapInteractionHitState,
  type MapInteractionRegistryApi,
} from './mapInteractionRegistry'

type MapInteractionRegistryProviderProps = {
  children: ReactNode
  hit: MapInteractionHitState
}

export function MapInteractionRegistryProvider({
  children,
  hit,
}: MapInteractionRegistryProviderProps) {
  const contributorsRef = useRef(new Map<string, MapInteractionContributor>())
  const [version, setVersion] = useState(0)

  const register = useCallback((contributor: MapInteractionContributor) => {
    contributorsRef.current.set(contributor.id, contributor)
    setVersion((v) => v + 1)
  }, [])

  const unregister = useCallback((id: string) => {
    if (!contributorsRef.current.delete(id)) return
    setVersion((v) => v + 1)
  }, [])

  const list = useCallback(() => [...contributorsRef.current.values()], [])

  const api = useMemo<MapInteractionRegistryApi>(
    () => ({ register, unregister, list, version }),
    [register, unregister, list, version]
  )

  return (
    <MapInteractionRegistryContext.Provider value={api}>
      <MapInteractionHitStateContext.Provider value={hit}>
        {children}
      </MapInteractionHitStateContext.Provider>
    </MapInteractionRegistryContext.Provider>
  )
}
