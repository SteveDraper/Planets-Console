import { useCallback, useEffect, useRef } from 'react'
import { useStoreApi } from '@xyflow/react'
import {
  MAP_ZOOM_KEYBOARD_REPEAT_INTERVAL_MS,
  MAP_ZOOM_KEYBOARD_REPEAT_START_MS,
  mapZoomKeyboardStepsPerRepeatTick,
  stepMapZoomBySliderSteps,
  viewportZoomFromTransform,
} from '../../lib/mapZoom'
import { useCenteredViewportZoom } from './useCenteredViewportZoom'
import { useWindowKeydown } from '../../lib/keyboardShortcuts'

function isMapZoomInKey(e: KeyboardEvent): boolean {
  return e.key === '+' || e.key === '=' || e.code === 'NumpadAdd'
}

function isMapZoomOutKey(e: KeyboardEvent): boolean {
  return e.key === '-' || e.code === 'NumpadSubtract'
}

function zoomDirectionForKey(e: KeyboardEvent): -1 | 1 | null {
  if (isMapZoomOutKey(e)) return -1
  if (isMapZoomInKey(e)) return 1
  return null
}

type ActiveMapZoomHold = {
  direction: -1 | 1
  pressStartedAt: number
  repeatStartTimeoutId: number
  repeatIntervalId: number | null
}

/** +/- and = zoom in map mode; tap = one step, hold ramps up every 250ms. */
export function MapZoomKeyboardShortcuts({
  onMapZoomChange,
}: {
  onMapZoomChange: (z: number) => void
}) {
  const setZoom = useCenteredViewportZoom(onMapZoomChange)
  const storeApi = useStoreApi()
  const activeHoldRef = useRef<ActiveMapZoomHold | null>(null)

  const applyZoomSteps = useCallback(
    (direction: -1 | 1, deltaSteps: number) => {
      const current = viewportZoomFromTransform(storeApi.getState().transform)
      setZoom(stepMapZoomBySliderSteps(current, direction * deltaSteps))
    },
    [setZoom, storeApi]
  )

  const stopHold = useCallback(() => {
    const active = activeHoldRef.current
    if (active == null) return
    window.clearTimeout(active.repeatStartTimeoutId)
    if (active.repeatIntervalId != null) {
      window.clearInterval(active.repeatIntervalId)
    }
    activeHoldRef.current = null
  }, [])

  const startHold = useCallback(
    (direction: -1 | 1) => {
      stopHold()
      const pressStartedAt = performance.now()
      applyZoomSteps(direction, 1)

      const repeatStartTimeoutId = window.setTimeout(() => {
        const active = activeHoldRef.current
        if (active == null || active.direction !== direction) return

        const tick = () => {
          const holdMs = performance.now() - pressStartedAt
          applyZoomSteps(direction, mapZoomKeyboardStepsPerRepeatTick(holdMs))
        }

        tick()
        active.repeatIntervalId = window.setInterval(tick, MAP_ZOOM_KEYBOARD_REPEAT_INTERVAL_MS)
      }, MAP_ZOOM_KEYBOARD_REPEAT_START_MS)

      activeHoldRef.current = {
        direction,
        pressStartedAt,
        repeatStartTimeoutId,
        repeatIntervalId: null,
      }
    },
    [applyZoomSteps, stopHold]
  )

  useWindowKeydown(
    useCallback(
      (e: KeyboardEvent) => {
        const direction = zoomDirectionForKey(e)
        if (direction == null) return
        e.preventDefault()
        if (e.repeat) return
        startHold(direction)
      },
      [startHold]
    )
  )

  useEffect(() => {
    const onKeyUp = (e: KeyboardEvent) => {
      if (zoomDirectionForKey(e) == null) return
      stopHold()
    }

    const onBlur = () => stopHold()

    window.addEventListener('keyup', onKeyUp)
    window.addEventListener('blur', onBlur)
    return () => {
      stopHold()
      window.removeEventListener('keyup', onKeyUp)
      window.removeEventListener('blur', onBlur)
    }
  }, [stopHold])

  return null
}
