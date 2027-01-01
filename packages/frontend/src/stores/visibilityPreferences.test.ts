import { beforeEach, describe, expect, it } from 'vitest'
import {
  useVisibilityPreferencesStore,
  VISIBILITY_PREFERENCES_STORAGE_KEY,
} from './visibilityPreferences'
import { defaultVisibilityKindPreferences, VISIBILITY_REGION_KINDS } from '../analytics/visibility/kinds'

describe('visibilityPreferences store', () => {
  beforeEach(() => {
    localStorage.removeItem(VISIBILITY_PREFERENCES_STORAGE_KEY)
    useVisibilityPreferencesStore.setState({
      kinds: defaultVisibilityKindPreferences(),
    })
  })

  it('defaults all kinds on with distinct colors', () => {
    const kinds = useVisibilityPreferencesStore.getState().kinds
    expect(Object.keys(kinds)).toEqual([...VISIBILITY_REGION_KINDS])
    expect(Object.values(kinds).every((kind) => kind.enabled)).toBe(true)
    const colors = new Set(Object.values(kinds).map((k) => k.fillColor))
    expect(colors.size).toBe(VISIBILITY_REGION_KINDS.length)
  })

  it('persists kind toggles and colors', () => {
    useVisibilityPreferencesStore.getState().setKindEnabled('ship-scan', false)
    useVisibilityPreferencesStore.getState().setKindFillColor('active-sensor-sweep', '#abcdef')
    const raw = localStorage.getItem(VISIBILITY_PREFERENCES_STORAGE_KEY)
    expect(raw).toBeTruthy()
    expect(raw).toContain('ship-scan')
    expect(raw).toContain('#abcdef')
  })

  it('keeps saved choices and fills in kinds saved preferences lack', async () => {
    const defaults = defaultVisibilityKindPreferences()
    const savedKinds: Partial<typeof defaults> = {
      ...defaults,
      'ship-scan': { enabled: false, fillColor: '#abcdef' },
    }
    delete savedKinds['wormhole-scan']
    delete savedKinds['planet-scan']
    localStorage.setItem(
      VISIBILITY_PREFERENCES_STORAGE_KEY,
      JSON.stringify({ state: { kinds: savedKinds }, version: 2 })
    )

    await useVisibilityPreferencesStore.persist.rehydrate()

    expect(useVisibilityPreferencesStore.getState().kinds).toEqual({
      ...defaults,
      'ship-scan': { enabled: false, fillColor: '#abcdef' },
    })
  })
})
