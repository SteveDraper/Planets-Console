import { useCallback } from 'react'
import { useReactFlow, useStoreApi } from '@xyflow/react'
import { MAP_ZOOM_MIN, clampMapZoom } from '../../lib/mapZoom'

export function useCenteredViewportZoom(onMapZoomChange: (z: number) => void) {
  const { getViewport, setViewport } = useReactFlow()
  const storeApi = useStoreApi()

  return useCallback(
    (targetZoom: number) => {
      const z = clampMapZoom(Number(targetZoom) || MAP_ZOOM_MIN)
      const apply = () => {
        const domNode = storeApi.getState().domNode
        if (!domNode || domNode.getBoundingClientRect().width <= 0) return false
        const vp = getViewport()
        const rect = domNode.getBoundingClientRect()
        const w = Math.max(rect.width, 1)
        const h = Math.max(rect.height, 1)
        const vz = Math.max(Number(vp.zoom) || MAP_ZOOM_MIN, MAP_ZOOM_MIN)
        const vx = Number.isFinite(vp.x) ? vp.x : 0
        const vy = Number.isFinite(vp.y) ? vp.y : 0
        const cx = (w / 2 - vx) / vz
        const cy = (h / 2 - vy) / vz
        const nx = w / 2 - cx * z
        const ny = h / 2 - cy * z
        if (!Number.isFinite(nx) || !Number.isFinite(ny)) return false
        setViewport({ x: nx, y: ny, zoom: z })
        onMapZoomChange(z)
        return true
      }
      if (apply()) return
      let n = 0
      const tick = () => {
        if (apply()) return
        if (++n >= 30) return
        requestAnimationFrame(tick)
      }
      requestAnimationFrame(tick)
    },
    [getViewport, setViewport, storeApi, onMapZoomChange]
  )
}
