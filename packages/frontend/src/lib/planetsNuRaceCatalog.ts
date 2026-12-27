import raceCatalog from '../assets/planetsNuRaceNames.json'

export type PlanetsNuRace = (typeof raceCatalog.races)[number]

const RACES_BY_ID: ReadonlyMap<number, PlanetsNuRace> = new Map(
  raceCatalog.races.map((race) => [race.id, race])
)

/**
 * Stable race names for planets.nu (HOST `raceid`). The live API only ships the full
 * `races` table on turn RST; game `loadinfo` does not, so game-info consumers use this catalog.
 * Null for race id 0 (no race) and for ids the catalog does not know.
 */
export function planetsNuRaceFromCatalog(raceId: number): PlanetsNuRace | null {
  return RACES_BY_ID.get(raceId) ?? null
}
