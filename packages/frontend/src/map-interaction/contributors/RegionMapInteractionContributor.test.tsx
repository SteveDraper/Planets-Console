import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { MapRegionOverlay } from '../../api/mapRegionOverlayTypes'
import { flowCenterFromMapNode } from '../../lib/mapFlowGeometry'
import { perspectiveRow } from '../../lib/perspectiveRowTestFixtures'
import { playerNamesFrom, type PlayerNames } from '../../lib/playerNames'
import { MapInteractionRegistryProvider } from '../MapInteractionRegistryProvider'
import type { MapHitContext } from '../mapInteractionContributorTypes'
import {
  useMapInteractionRegistry,
  type MapInteractionRegistryApi,
} from '../mapInteractionRegistry'
import { RegionMapInteractionContributor } from './RegionMapInteractionContributor'

const center = flowCenterFromMapNode({ x: 50, y: 50 })
const HIT: MapHitContext = {
  clientPos: { x: center.cx, y: center.cy },
  hitEpoch: 1,
  domNode: document.createElement('div'),
  transform: [0, 0, 1],
}

const pinnedSector: MapRegionOverlay = {
  kind: 'homeworld-sector',
  id: 'homeworld-sector-0',
  fillColor: '#f97316',
  fillOpacity: 0,
  isPinned: true,
  candidateCount: 1,
  possibleOwners: [{ ownerSlot: 2, provenanceKinds: ['asserted'] }],
  geometry: { type: 'boundary', vertices: [], edges: [], disks: [{ x: 50, y: 50, radius: 10 }] },
}
const overlays = [pinnedSector]
const roster = [perspectiveRow(2, 'dead', { playerId: 7, raceAdjective: 'Lizard' })]
const gameInfoNames = playerNamesFrom(roster, null, null)

function RegistryProbe({ registries }: { registries: MapInteractionRegistryApi[] }) {
  registries.push(useMapInteractionRegistry())
  return null
}

function renderContributor() {
  const registries: MapInteractionRegistryApi[] = []
  const surface = (regionOverlays: readonly MapRegionOverlay[], playerNames: PlayerNames) => (
    <MapInteractionRegistryProvider hit={HIT}>
      <RegionMapInteractionContributor
        regionOverlays={regionOverlays}
        roster={roster}
        playerNames={playerNames}
      />
      <RegistryProbe registries={registries} />
    </MapInteractionRegistryProvider>
  )
  const { rerender } = render(surface(overlays, gameInfoNames))
  return {
    update: (regionOverlays: readonly MapRegionOverlay[], playerNames: PlayerNames) =>
      rerender(surface(regionOverlays, playerNames)),
    version: () => registries.at(-1)!.version,
    hoverBlocks: () => registries.at(-1)!.list()[0]!.hitTest(HIT)?.blocks,
  }
}

describe('RegionMapInteractionContributor', () => {
  it('names the sector owner and refreshes an open hover when names change', () => {
    const { update, version, hoverBlocks } = renderContributor()
    expect(hoverBlocks()).toEqual([
      { type: 'lines', lines: ['player: dead (Lizard) · asserted · 1 candidate homeworld'] },
    ])
    const versionBefore = version()

    update(overlays, playerNamesFrom(roster, 5, new Map([[7, 'koshling']])))
    expect(version()).toBeGreaterThan(versionBefore)
    expect(hoverBlocks()).toEqual([
      { type: 'lines', lines: ['player: koshling (Lizard) · asserted · 1 candidate homeworld'] },
    ])
  })

  it('refreshes an open hover when only the overlays change', () => {
    const { update, version, hoverBlocks } = renderContributor()
    const versionBefore = version()

    update([{ ...pinnedSector, isPinned: false, possibleOwners: [] }], gameInfoNames)
    expect(version()).toBeGreaterThan(versionBefore)
    expect(hoverBlocks()).toEqual([{ type: 'lines', lines: ['1 candidate homeworld'] }])
  })

  it('does not re-register when its inputs are unchanged', () => {
    const { update, version } = renderContributor()
    const versionBefore = version()

    update(overlays, gameInfoNames)
    expect(version()).toBe(versionBefore)
  })
})
