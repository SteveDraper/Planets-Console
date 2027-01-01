import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { AnalyticShellScope } from '../../api/bff'
import { sampleScope } from '../../lib/mapAnalyticQueryTestFixtures'
import { useVisibilityPreferencesStore } from '../../stores/visibilityPreferences'
import { fetchVisibilityMap, type VisibilityMapDataResponse } from './api'
import {
  ALWAYS_AVAILABLE_VISIBILITY_REGION_KINDS,
  defaultVisibilityKindPreferences,
  VISIBILITY_REGION_KINDS,
  type VisibilityRegionKind,
} from './kinds'
import { visibilityMapQueryKey } from './mapAnalytic'
import { VisibilityMapTile } from './VisibilityMapTile'

vi.mock('./api', () => ({ fetchVisibilityMap: vi.fn() }))

function mapResponse(
  availableRegionKinds: readonly VisibilityRegionKind[]
): VisibilityMapDataResponse {
  return {
    analyticId: 'visibility',
    nodes: [],
    edges: [],
    availableRegionKinds: [...availableRegionKinds],
  }
}

function renderTile({ enabled = true }: { enabled?: boolean } = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const tile = (analyticScope: AnalyticShellScope) => (
    <QueryClientProvider client={client}>
      <VisibilityMapTile
        name="Visibility"
        enabled={enabled}
        supportsMode
        depressed={enabled}
        onToggle={() => {}}
        analyticScope={analyticScope}
      />
    </QueryClientProvider>
  )
  const { rerender } = render(tile(sampleScope))
  return {
    showScope: (analyticScope: AnalyticShellScope) => rerender(tile(analyticScope)),
    /** Put a response in the cache, as the map layer's fetch does. */
    loadMap: async (kinds: readonly VisibilityRegionKind[]) => {
      await act(async () => {
        client.setQueryData(visibilityMapQueryKey(sampleScope), mapResponse(kinds))
      })
    },
  }
}

async function expandLayers() {
  await userEvent.click(screen.getByRole('button', { name: 'Expand Visibility layers' }))
}

describe('VisibilityMapTile', () => {
  beforeEach(() => {
    vi.mocked(fetchVisibilityMap).mockReset()
    useVisibilityPreferencesStore.setState({ kinds: defaultVisibilityKindPreferences() })
  })

  it.each([true, false])('requests nothing itself when enabled is %s', async (enabled) => {
    renderTile({ enabled })
    await act(async () => {})
    expect(fetchVisibilityMap).not.toHaveBeenCalled()
  })

  it('disables only Planets until the map layer says which kinds the game has', async () => {
    renderTile()
    await expandLayers()

    expect(screen.getByRole('checkbox', { name: 'Planets' })).toBeDisabled()
    expect(screen.getByLabelText('Planets color')).toBeDisabled()
    expect(screen.getByRole('checkbox', { name: 'Wormholes' })).toBeEnabled()
    expect(screen.getByRole('checkbox', { name: 'Ship scan' })).toBeEnabled()
  })

  it('enables Planets in a game that has it', async () => {
    const { loadMap } = renderTile()
    await expandLayers()
    await loadMap(VISIBILITY_REGION_KINDS)

    await userEvent.click(screen.getByRole('checkbox', { name: 'Planets' }))

    expect(screen.getByLabelText('Planets color')).toBeEnabled()
    expect(useVisibilityPreferencesStore.getState().kinds['planet-scan'].enabled).toBe(false)
  })

  it('keeps Planets disabled in a game without it', async () => {
    const { loadMap } = renderTile()
    await expandLayers()
    await loadMap(ALWAYS_AVAILABLE_VISIBILITY_REGION_KINDS)

    expect(screen.getByRole('checkbox', { name: 'Planets' })).toBeDisabled()
  })

  it('keeps the last answer while another turn loads, but not for another game', async () => {
    const { loadMap, showScope } = renderTile()
    await expandLayers()
    await loadMap(VISIBILITY_REGION_KINDS)

    showScope({ ...sampleScope, turn: sampleScope.turn + 1 })
    expect(screen.getByRole('checkbox', { name: 'Planets' })).toBeEnabled()

    showScope({ ...sampleScope, gameId: '999999' })
    expect(screen.getByRole('checkbox', { name: 'Planets' })).toBeDisabled()
  })
})
