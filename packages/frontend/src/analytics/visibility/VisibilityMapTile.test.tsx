import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { AnalyticShellScope } from '../../api/bff'
import { sampleScope } from '../../lib/mapAnalyticQueryTestFixtures'
import { useVisibilityPreferencesStore } from '../../stores/visibilityPreferences'
import { fetchVisibilityHistoryMap, fetchVisibilityMap } from './api'
import {
  ALWAYS_AVAILABLE_VISIBILITY_REGION_KINDS,
  defaultVisibilityKindPreferences,
  VISIBILITY_REGION_KINDS,
  type VisibilityRegionKind,
} from './kinds'
import { visibilityMapQueryKey } from './mapAnalytic'
import { visibilityShellAnalytic } from './shell'
import {
  settleQueries,
  visibilityHistoryResponse,
  visibilityMapResponse,
} from './visibilityHistoryTestFixtures'
import { VisibilityMapTile } from './VisibilityMapTile'

vi.mock('./api', () => ({ fetchVisibilityMap: vi.fn(), fetchVisibilityHistoryMap: vi.fn() }))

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
      await settleQueries(() => {
        client.setQueryData(visibilityMapQueryKey(sampleScope), visibilityMapResponse(kinds))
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
    vi.mocked(fetchVisibilityHistoryMap).mockReset()
    useVisibilityPreferencesStore.setState({ kinds: defaultVisibilityKindPreferences() })
  })

  it.each([true, false])('requests nothing itself when enabled is %s', async (enabled) => {
    renderTile({ enabled })
    await settleQueries()
    expect(fetchVisibilityMap).not.toHaveBeenCalled()
    expect(fetchVisibilityHistoryMap).not.toHaveBeenCalled()
  })

  it('has no tile, and so requests nothing, in tabular mode', () => {
    const tile = visibilityShellAnalytic.renderSidebar?.({
      viewMode: 'tabular',
      catalogItem: {
        id: 'visibility',
        name: 'Visibility',
        supportsTable: false,
        supportsMap: true,
        type: 'selectable',
      },
      enabled: true,
      onToggle: () => {},
      turnDataReady: true,
      analyticScope: sampleScope,
      isFuture: false,
      reportShellError: () => {},
    })
    expect(tile).toBeNull()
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

  describe('cumulative', () => {
    const wormholes = { name: 'Wormholes cumulative' }
    const planets = { name: 'Planets cumulative' }

    it('is offered for Wormholes and Planets only, off at first', async () => {
      const { loadMap } = renderTile()
      await expandLayers()
      await loadMap(VISIBILITY_REGION_KINDS)

      expect(screen.getAllByRole('checkbox', { name: /cumulative$/ })).toHaveLength(2)
      expect(screen.getByRole('checkbox', wormholes)).not.toBeChecked()
      expect(screen.getByRole('checkbox', planets)).not.toBeChecked()
    })

    it('can be set only for a layer that is available and on', async () => {
      const { loadMap } = renderTile()
      await expandLayers()
      await loadMap(ALWAYS_AVAILABLE_VISIBILITY_REGION_KINDS)
      expect(screen.getByRole('checkbox', planets)).toBeDisabled()
      expect(screen.getByRole('checkbox', wormholes)).toBeEnabled()

      await userEvent.click(screen.getByRole('checkbox', { name: 'Wormholes' }))

      expect(screen.getByRole('checkbox', wormholes)).toBeDisabled()
    })

    it('says that the area is being calculated until it is loaded', async () => {
      let finish = () => {}
      vi.mocked(fetchVisibilityHistoryMap).mockImplementation(
        (scope) =>
          new Promise((resolve) => {
            finish = () => resolve(visibilityHistoryResponse(scope))
          })
      )
      const { loadMap } = renderTile()
      await expandLayers()
      await loadMap(VISIBILITY_REGION_KINDS)
      expect(screen.queryByRole('status')).not.toBeInTheDocument()

      await userEvent.click(screen.getByRole('checkbox', wormholes))
      expect(screen.getByRole('status')).toHaveTextContent('Calculating cumulative area')
      expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument()

      await settleQueries(() => finish())
      await waitFor(() => expect(screen.queryByRole('status')).not.toBeInTheDocument())
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument()
    })

    it('names the missing turn when the area cannot be calculated', async () => {
      vi.mocked(fetchVisibilityHistoryMap).mockRejectedValue(
        new Error('Turn 3 is not stored. Log in to Planets.nu to load it.')
      )
      const { loadMap } = renderTile()
      await expandLayers()
      await loadMap(VISIBILITY_REGION_KINDS)

      await userEvent.click(screen.getByRole('checkbox', wormholes))

      expect(await screen.findByRole('alert')).toHaveTextContent(
        'Cumulative area could not be calculated. Turn 3 is not stored. Log in to Planets.nu to load it.'
      )
      await userEvent.click(screen.getByRole('checkbox', wormholes))
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument()
    })

    it('offers Retry after each failure, until the area is loaded', async () => {
      vi.mocked(fetchVisibilityHistoryMap)
        .mockRejectedValueOnce(new Error('Turn 3 is not stored.'))
        .mockRejectedValueOnce(new Error('Turn 4 is not stored.'))
        .mockImplementation(async (scope) => visibilityHistoryResponse(scope))
      const { loadMap } = renderTile()
      await expandLayers()
      await loadMap(VISIBILITY_REGION_KINDS)
      await userEvent.click(screen.getByRole('checkbox', wormholes))
      expect(await screen.findByRole('alert')).toHaveTextContent('Turn 3 is not stored.')

      await userEvent.click(screen.getByRole('button', { name: 'Retry' }))
      await waitFor(() =>
        expect(screen.getByRole('alert')).toHaveTextContent('Turn 4 is not stored.')
      )

      await userEvent.click(screen.getByRole('button', { name: 'Retry' }))
      await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
      await waitFor(() => expect(screen.queryByRole('status')).not.toBeInTheDocument())
      expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument()
      expect(fetchVisibilityHistoryMap).toHaveBeenCalledTimes(3)
    })
  })
})
