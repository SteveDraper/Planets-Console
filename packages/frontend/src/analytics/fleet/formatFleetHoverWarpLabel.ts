/** Warp suffix for map hover ship lines: ``(w9)`` when known, ``(-)`` when motionless/unknown. */
export function formatFleetHoverWarpLabel(warp: number | null): string {
  return warp != null ? `(w${warp})` : '(-)'
}
