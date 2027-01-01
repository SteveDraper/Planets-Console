import { create } from 'zustand'
import { createJSONStorage, persist } from 'zustand/middleware'
import { createLocalStorageOrMemoryStateStorage } from '../lib/browserPersistStorage'
import {
  CUMULATIVE_VISIBILITY_REGION_KINDS,
  defaultVisibilityKindPreferences,
  isVisibilityRegionKind,
  VISIBILITY_REGION_KINDS,
  type CumulativeVisibilityRegionKind,
  type VisibilityKindPreferences,
  type VisibilityRegionKind,
} from '../analytics/visibility/kinds'

const visibilityPreferencesPersistStorage = createLocalStorageOrMemoryStateStorage()

export const VISIBILITY_PREFERENCES_STORAGE_KEY = 'planets-console-visibility-preferences'

const PERSIST_VERSION = 4

type VisibilityPreferencesState = {
  kinds: VisibilityKindPreferences
  isKindEnabled: (kind: VisibilityRegionKind) => boolean
  setKindEnabled: (kind: VisibilityRegionKind, enabled: boolean) => void
  setKindFillColor: (kind: VisibilityRegionKind, fillColor: string) => void
  setKindCumulative: (kind: CumulativeVisibilityRegionKind, cumulative: boolean) => void
}

type VisibilityPreferencesPersisted = Pick<VisibilityPreferencesState, 'kinds'>

/** Saved choices over the defaults, which fill in whatever an older version did not save. */
function migratePersistedState(persisted: unknown): VisibilityPreferencesPersisted {
  const saved = persisted as {
    kinds?: { [Kind in VisibilityRegionKind]?: Partial<VisibilityKindPreferences[Kind]> }
  }
  const savedKinds = saved.kinds ?? {}
  const kinds = defaultVisibilityKindPreferences()
  for (const kind of VISIBILITY_REGION_KINDS) {
    const preference = kinds[kind]
    const { enabled, fillColor } = savedKinds[kind] ?? {}
    preference.enabled = enabled ?? preference.enabled
    if (typeof fillColor === 'string' && fillColor.length > 0) preference.fillColor = fillColor
  }
  for (const kind of CUMULATIVE_VISIBILITY_REGION_KINDS) {
    kinds[kind].cumulative = savedKinds[kind]?.cumulative ?? kinds[kind].cumulative
  }
  return { kinds }
}

export const useVisibilityPreferencesStore = create<VisibilityPreferencesState>()(
  persist(
    (set, get) => ({
      kinds: defaultVisibilityKindPreferences(),
      isKindEnabled: (kind) => get().kinds[kind]?.enabled ?? true,
      setKindEnabled: (kind, enabled) =>
        set((state) => ({
          kinds: {
            ...state.kinds,
            [kind]: { ...state.kinds[kind], enabled },
          },
        })),
      setKindFillColor: (kind, fillColor) => {
        if (!isVisibilityRegionKind(kind)) return
        set((state) => ({
          kinds: {
            ...state.kinds,
            [kind]: { ...state.kinds[kind], fillColor },
          },
        }))
      },
      setKindCumulative: (kind, cumulative) =>
        set((state) => ({
          kinds: {
            ...state.kinds,
            [kind]: { ...state.kinds[kind], cumulative },
          },
        })),
    }),
    {
      name: VISIBILITY_PREFERENCES_STORAGE_KEY,
      version: PERSIST_VERSION,
      storage: createJSONStorage(() => visibilityPreferencesPersistStorage),
      partialize: (state) => ({ kinds: state.kinds }),
      migrate: migratePersistedState,
    }
  )
)
