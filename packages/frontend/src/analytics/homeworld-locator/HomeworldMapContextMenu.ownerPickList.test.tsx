import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { describe, expect, it, vi } from 'vitest'
import type { MapRegionOverlay } from '../../api/mapRegionOverlayTypes'
import { flowCenterFromMapNode } from '../../lib/mapFlowGeometry'
import { perspectiveRow } from '../../lib/perspectiveRowTestFixtures'
import { playerNamesFrom } from '../../lib/playerNames'
import { HomeworldMapContextMenu } from './HomeworldMapContextMenu'
import { HOMEWORLD_SECTOR_KIND } from './homeworldSectorIndex'

const flowStore = vi.hoisted(() => ({
  domNode: null as HTMLElement | null,
  transform: [0, 0, 1],
}))

vi.mock('@xyflow/react', () => ({
  useStore: (selector: (state: typeof flowStore) => unknown) => selector(flowStore),
}))

const sector: MapRegionOverlay = {
  kind: HOMEWORLD_SECTOR_KIND,
  id: 'homeworld-sector-1',
  fillColor: '#f97316',
  fillOpacity: 0,
  geometry: {
    type: 'boundary',
    vertices: [
      { x: 0, y: 0 },
      { x: 100, y: 0 },
      { x: 100, y: 100 },
      { x: 0, y: 100 },
    ],
    edges: [{ type: 'line' }, { type: 'line' }, { type: 'line' }, { type: 'line' }],
  },
}

describe('HomeworldMapContextMenu owner pick list', () => {
  it('lists players by full name at the viewed turn', async () => {
    const user = userEvent.setup()
    const pane = document.createElement('div')
    flowStore.domNode = pane
    const roster = [
      perspectiveRow(1, 'alice', { playerId: 2, raceAdjective: 'Fed' }),
      perspectiveRow(2, 'dead', { playerId: 847, raceAdjective: 'Lizard', eliminationTurn: 40 }),
    ]

    render(
      <QueryClientProvider client={new QueryClient()}>
        <HomeworldMapContextMenu
          analyticScope={{ gameId: '628580', turn: 5, perspective: 1, username: 'alice' }}
          enabled
          ownershipRegionOverlays={[sector]}
          homeworldMarkers={[]}
          planetGrid={null}
          planetMapNodes={[]}
          roster={roster}
          playerNames={playerNamesFrom(roster, 5, new Map([[847, 'bob']]))}
        />
      </QueryClientProvider>
    )

    const { cx, cy } = flowCenterFromMapNode({ x: 50, y: 50 })
    fireEvent.contextMenu(pane, { clientX: cx, clientY: cy })
    await user.click(screen.getByRole('menuitem', { name: /owner/i }))

    expect(screen.getAllByRole('menuitem').map((item) => item.textContent)).toEqual([
      'Owner›',
      'Unknown',
      'alice (Fed)',
      'bob (Lizard)',
    ])
  })
})
