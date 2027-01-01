/** Visibility region kind ids (match Core ``visibility_coverage`` wire kinds). */

export const VISIBILITY_REGION_KINDS = [
  'ship-scan',
  'active-sensor-sweep',
  'potential-sensor-sweep',
  'active-minefield-detect',
  'potential-minefield-detect',
  'wormhole-scan',
  'planet-scan',
] as const

export type VisibilityRegionKind = (typeof VISIBILITY_REGION_KINDS)[number]

/**
 * Kinds offered until Core's ``availableRegionKinds`` is known. Planets is the one
 * kind that only some games have.
 */
export const ALWAYS_AVAILABLE_VISIBILITY_REGION_KINDS: readonly VisibilityRegionKind[] =
  VISIBILITY_REGION_KINDS.filter((kind) => kind !== 'planet-scan')

/** Region kind of each overlay kind that ``visibility-history`` sends. */
const REGION_KIND_BY_CUMULATIVE_OVERLAY_KIND = {
  'wormhole-scan-cumulative': 'wormhole-scan',
  'planet-scan-cumulative': 'planet-scan',
} as const satisfies Record<string, VisibilityRegionKind>

type CumulativeOverlayKind = keyof typeof REGION_KIND_BY_CUMULATIVE_OVERLAY_KIND

/** Kinds that can show everywhere covered on any turn so far. */
export type CumulativeVisibilityRegionKind =
  (typeof REGION_KIND_BY_CUMULATIVE_OVERLAY_KIND)[CumulativeOverlayKind]

export const CUMULATIVE_VISIBILITY_REGION_KINDS: readonly CumulativeVisibilityRegionKind[] =
  Object.values(REGION_KIND_BY_CUMULATIVE_OVERLAY_KIND)

export function isCumulativeVisibilityRegionKind(
  kind: VisibilityRegionKind
): kind is CumulativeVisibilityRegionKind {
  return (CUMULATIVE_VISIBILITY_REGION_KINDS as readonly string[]).includes(kind)
}

/** The region kind a cumulative overlay belongs to; null for any other overlay kind. */
export function regionKindOfCumulativeOverlay(
  overlayKind: string
): CumulativeVisibilityRegionKind | null {
  return Object.hasOwn(REGION_KIND_BY_CUMULATIVE_OVERLAY_KIND, overlayKind)
    ? REGION_KIND_BY_CUMULATIVE_OVERLAY_KIND[overlayKind as CumulativeOverlayKind]
    : null
}

export type VisibilityKindPreference = {
  enabled: boolean
  fillColor: string
}

export type CumulativeVisibilityKindPreference = VisibilityKindPreference & {
  /** Show everywhere covered on any turn so far, not only this turn. */
  cumulative: boolean
}

export type VisibilityKindPreferences = {
  [Kind in VisibilityRegionKind]: Kind extends CumulativeVisibilityRegionKind
    ? CumulativeVisibilityKindPreference
    : VisibilityKindPreference
}

export const VISIBILITY_KIND_LABELS: Record<VisibilityRegionKind, string> = {
  'ship-scan': 'Ship scan',
  'active-sensor-sweep': 'Active Sensor Sweep',
  'potential-sensor-sweep': 'Potential Sensor Sweep',
  'active-minefield-detect': 'Active minefield detect',
  'potential-minefield-detect': 'Potential minefield detect',
  'wormhole-scan': 'Wormholes',
  'planet-scan': 'Planets',
}

/** Wire / fresh-install default base colors (distinct per kind and from ion storms). */
export const DEFAULT_VISIBILITY_KIND_COLORS: Record<VisibilityRegionKind, string> = {
  'ship-scan': '#38bdf8',
  'active-sensor-sweep': '#a78bfa',
  'potential-sensor-sweep': '#fbbf24',
  'active-minefield-detect': '#34d399',
  'potential-minefield-detect': '#fb7185',
  'wormhole-scan': '#ff00ff',
  'planet-scan': '#a3e635',
}

export function defaultVisibilityKindPreferences(): VisibilityKindPreferences {
  return {
    'ship-scan': { enabled: true, fillColor: DEFAULT_VISIBILITY_KIND_COLORS['ship-scan'] },
    'active-sensor-sweep': {
      enabled: true,
      fillColor: DEFAULT_VISIBILITY_KIND_COLORS['active-sensor-sweep'],
    },
    'potential-sensor-sweep': {
      enabled: true,
      fillColor: DEFAULT_VISIBILITY_KIND_COLORS['potential-sensor-sweep'],
    },
    'active-minefield-detect': {
      enabled: true,
      fillColor: DEFAULT_VISIBILITY_KIND_COLORS['active-minefield-detect'],
    },
    'potential-minefield-detect': {
      enabled: true,
      fillColor: DEFAULT_VISIBILITY_KIND_COLORS['potential-minefield-detect'],
    },
    'wormhole-scan': {
      enabled: true,
      fillColor: DEFAULT_VISIBILITY_KIND_COLORS['wormhole-scan'],
      cumulative: false,
    },
    'planet-scan': {
      enabled: true,
      fillColor: DEFAULT_VISIBILITY_KIND_COLORS['planet-scan'],
      cumulative: false,
    },
  }
}

export function isVisibilityRegionKind(kind: string): kind is VisibilityRegionKind {
  return (VISIBILITY_REGION_KINDS as readonly string[]).includes(kind)
}

export const VISIBILITY_EXCLUSIONS_HELP =
  'Ship scan, Sensor Sweep, Wormholes and Planets use nebula V(P) (plus Nebula Scanner floors). Wormholes covers ships on Sensor Sweep or Bioscan this turn. Minefield detect disks are not nebula-modulated. Coverage ignores cloak, Stealth Armor, Hide in Warp Well, and special detection abilities. Industry/defense-post and ion-storm gates affect reports inside regions, not disk shape.'

export const VISIBILITY_KIND_UNAVAILABLE_HINT = 'Only in games with limited planet visibility'

export const VISIBILITY_CUMULATIVE_HINT = 'Show everywhere covered on any turn up to this one'
