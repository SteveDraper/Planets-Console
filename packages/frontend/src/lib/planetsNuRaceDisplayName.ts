import raceCatalog from '../assets/planetsNuRaceNames.json'

const CATALOG_BY_ID: ReadonlyMap<number, string> = (() => {
  const m = new Map<number, string>()
  for (const row of raceCatalog.races) {
    if (typeof row.id === 'number' && Number.isFinite(row.id) && typeof row.name === 'string') {
      const t = row.name.trim()
      if (t) {
        m.set(row.id, t)
      }
    }
  }
  return m
})()

/**
 * Stable race display names for planets.nu (HOST `raceid`). The live API only ships the full
 * `races` table on turn RST; game `loadinfo` does not, so game-info consumers use this catalog.
 */
export function planetsNuRaceDisplayNameFromCatalog(raceId: number): string | null {
  if (!Number.isFinite(raceId)) {
    return null
  }
  return CATALOG_BY_ID.get(raceId) ?? null
}
