import type { CombinedMapData, MapPlanetSnapshot } from '../../api/bff'

/** Label text uses map payload (planet name, etc.). React Flow's internal node store does not reliably retain custom `data` fields. */
export type MapNodeLabelSource = {
  planet?: MapPlanetSnapshot
  ownerName?: string | null
  mapX: number
  mapY: number
}

export function buildLabelSourceByNodeId(nodes: CombinedMapData['nodes']): Map<string, MapNodeLabelSource> {
  const m = new Map<string, MapNodeLabelSource>()
  for (const n of nodes) {
    const payload: MapNodeLabelSource = {
      planet: n.planet,
      ownerName: n.ownerName ?? null,
      mapX: Number(n.x),
      mapY: Number(n.y),
    }
    m.set(n.id, payload)
  }
  return m
}
