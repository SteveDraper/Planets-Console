import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, render, renderHook, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { ReactNode } from 'react'
import type { AnalyticShellScope } from '../../api/bff'
import * as bff from '../../api/bff'
import { useSearchEffortLevelSetting } from '../../components/useSearchEffortLevelSetting'
import {
  bumpScoresInferenceRevision,
  useScoresInferenceRevisionStore,
} from '../../stores/scoresInferenceRevision'
import { useComputeDiagnosticsStore } from '../../stores/computeDiagnostics'
import { useFleetPlayerVisibilityStore } from '../../stores/fleetPlayerVisibility'
import { useShellStore } from '../../stores/shell'
import { FleetAnalyticTableTile } from './FleetAnalyticTableTile'
import { FleetStreamPlayersProvider } from './FleetStreamPlayersProvider'
import { seedShellViewpoint } from './fleetTestShell'
import type { FleetTableRecord } from './fleetTableWireSchema'
import { useFleetTableStream } from './useFleetTableStream'

vi.mock('../../api/bff', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/bff')>()
  return {
    ...actual,
    fetchFleetComponentCatalog: vi.fn(),
    fetchFleetTableStream: vi.fn(),
  }
})

vi.mock('../../api/perGameSettingsClient')

import { fetchFleetComponentCatalog } from '../../api/bff'
import {
  BACKFILL_EARLIER_TURNS_SETTING,
  SEARCH_EFFORT_LEVEL_SETTING,
} from '../../api/perGameSettingsClient'

const scope: AnalyticShellScope = {
  gameId: '628580',
  turn: 111,
  perspective: 1,
}

const placeholderRecord: FleetTableRecord = {
  recordId: 'rec-active',
  disposition: 'active',
  qualifiers: {},
  fields: {
    shipId: { kind: 'bounded', operator: 'lte', value: 318 },
    hull: { kind: 'unknown' },
    engine: { kind: 'unknown' },
    beams: { kind: 'unknown' },
    launchers: { kind: 'unknown' },
    builtTurn: { kind: 'unknown' },
    location: { kind: 'unknown' },
  },
  buildOptionSets: [],
}

const refinedRecord: FleetTableRecord = {
  ...placeholderRecord,
  fields: {
    ...placeholderRecord.fields,
    hull: { kind: 'known', value: 13 },
    builtTurn: { kind: 'known', value: 4 },
  },
  buildOptionSets: [
    {
      comboId: 'combo_a',
      label: 'Option A',
      solutionRankWeight: 10,
      hullId: 13,
      engineId: 9,
      beamId: 3,
      beamCount: 8,
      launcherCount: 6,
      torpId: 6,
    },
  ],
}

/** Harness: stream session + tile projection (same wiring MainArea owns). */
function FleetTileWithOwnedStream({
  analyticScope,
  fetchEnabled,
}: {
  analyticScope: AnalyticShellScope
  fetchEnabled: boolean
}) {
  const { streamPlayersById } = useFleetTableStream(analyticScope, fetchEnabled)
  return (
    <FleetStreamPlayersProvider streamPlayersById={streamPlayersById}>
      <FleetAnalyticTableTile analyticScope={analyticScope} fetchEnabled={fetchEnabled} />
    </FleetStreamPlayersProvider>
  )
}

function createWrapper(client: QueryClient) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>
  }
}

describe('FleetAnalyticTableTile stream integration', () => {
  beforeEach(() => {
    vi.mocked(BACKFILL_EARLIER_TURNS_SETTING.fetch).mockResolvedValue(false)
    useScoresInferenceRevisionStore.getState().resetRevisions()
    useFleetPlayerVisibilityStore.setState({ overrides: {} })
    useShellStore.setState({
      selectedGameId: null,
      gameInfoContext: null,
      selectedTurn: null,
      perspectiveOverrideOrdinal: null,
      storageOnlyLoad: false,
      storageAvailablePerspectives: null,
    })
    seedShellViewpoint(1)
    vi.mocked(fetchFleetComponentCatalog).mockResolvedValue({
      hulls: { '13': 'Cruiser A' },
      engines: {},
      beams: {},
      torpedoes: {},
    })
  })

  it('shows all tiles in pending state before any stream event', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })

    vi.mocked(bff.fetchFleetTableStream).mockImplementation(
      async () => new Promise(() => {})
    )

    render(<FleetTileWithOwnedStream analyticScope={scope} fetchEnabled />, {
      wrapper: createWrapper(client),
    })

    expect(await screen.findByRole('region', { name: 'Alice fleet table' })).toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'Bob fleet table' })).toBeInTheDocument()
    expect(screen.queryByText('Turn load')).not.toBeInTheDocument()
    expect(screen.queryByText('Fleet materialization in progress')).not.toBeInTheDocument()
  })

  it('updates only the targeted player tile from stream events without REST refetch', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })

    vi.mocked(bff.fetchFleetTableStream).mockImplementation(
      async (_scope, _playerIds, handlers) => {
        handlers.onEvent({
          type: 'ledger_updated',
          playerId: 9,
          replacesTurnLoad: true,
          evidenceGaps: [],
          ledger: {
            playerId: 9,
            records: [refinedRecord],
          },
        })
        handlers.onEvent({
          type: 'complete',
          playerId: 9,
          isFinal: true,
          summary: 'Bob refined',
        })
      }
    )

    render(<FleetTileWithOwnedStream analyticScope={scope} fetchEnabled />, {
      wrapper: createWrapper(client),
    })

    const bobTile = await screen.findByRole('region', { name: 'Bob fleet table' })
    await waitFor(() => {
      expect(within(bobTile).getByText('Cruiser A')).toBeInTheDocument()
    })

    const aliceTile = screen.getByRole('region', { name: 'Alice fleet table' })
    expect(within(aliceTile).queryByText('Cruiser A')).not.toBeInTheDocument()
    expect(fetchFleetComponentCatalog).toHaveBeenCalled()
  })

  it('shows partial completion for one player while another remains pending', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })

    vi.mocked(bff.fetchFleetTableStream).mockImplementation(
      async (_scope, _playerIds, handlers) => {
        handlers.onEvent({
          type: 'ledger_updated',
          playerId: 8,
          replacesTurnLoad: true,
          evidenceGaps: [],
          ledger: {
            playerId: 8,
            records: [placeholderRecord],
          },
        })
        await new Promise(() => {})
      }
    )

    render(<FleetTileWithOwnedStream analyticScope={scope} fetchEnabled />, {
      wrapper: createWrapper(client),
    })

    const aliceTile = await screen.findByRole('region', { name: 'Alice fleet table' })
    await waitFor(() => {
      expect(within(aliceTile).getByText('<= 318')).toBeInTheDocument()
    })

    const bobTile = screen.getByRole('region', { name: 'Bob fleet table' })
    expect(within(bobTile).queryByText('Turn load')).not.toBeInTheDocument()
    expect(within(bobTile).queryByText('Fleet materialization in progress')).not.toBeInTheDocument()
  })

  it('under compute diagnostics freeze, subscribes every player and drops Turn load on accept', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    useComputeDiagnosticsStore.setState({
      enabled: true,
      freezeStatus: { shell: scope, freezeArmed: true, allowlistedPlayerIds: [] },
    })
    const sightingsFor = (playerId: number, playerName: string) => ({
      type: 'roster_paint' as const,
      playerId,
      paint: 'sightings' as const,
      ledger: { playerId, playerName, records: [placeholderRecord] },
    })
    let acceptAll: () => void = () => {}
    vi.mocked(bff.fetchFleetTableStream).mockImplementation(
      async (_scope, playerIds, handlers) => {
        handlers.onEvent(sightingsFor(8, 'Alice'))
        handlers.onEvent(sightingsFor(9, 'Bob'))
        acceptAll = () => {
          for (const playerId of playerIds) {
            handlers.onEvent({ type: 'work_accepted', playerId })
          }
        }
        await new Promise(() => {})
      }
    )

    try {
      render(<FleetTileWithOwnedStream analyticScope={scope} fetchEnabled />, {
        wrapper: createWrapper(client),
      })

      const aliceTile = await screen.findByRole('region', { name: 'Alice fleet table' })
      await waitFor(() => {
        expect(within(aliceTile).getByText('Turn load')).toBeInTheDocument()
      })
      const [, subscribedPlayerIds] = vi.mocked(bff.fetchFleetTableStream).mock.calls[0]
      expect(subscribedPlayerIds).toEqual([8, 9])

      act(() => acceptAll())

      await waitFor(() => {
        expect(screen.queryByText('Turn load')).not.toBeInTheDocument()
      })
    } finally {
      useComputeDiagnosticsStore.setState({ enabled: false, freezeStatus: null })
    }
  })

  it('shows error on one tile without hiding others', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })

    vi.mocked(bff.fetchFleetTableStream).mockImplementation(
      async (_scope, _playerIds, handlers) => {
        handlers.onEvent({
          type: 'error',
          playerId: 9,
          detail: 'Player 9 materialization failed',
        })
        handlers.onEvent({
          type: 'complete',
          playerId: 8,
          isFinal: true,
          summary: 'Alice ok',
        })
      }
    )

    render(<FleetTileWithOwnedStream analyticScope={scope} fetchEnabled />, {
      wrapper: createWrapper(client),
    })

    const bobTile = await screen.findByRole('region', { name: 'Bob fleet table' })
    expect(within(bobTile).getByText('Player 9 materialization failed')).toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'Alice fleet table' })).toBeInTheDocument()
  })

  it('stays open when the search effort level changes', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.mocked(SEARCH_EFFORT_LEVEL_SETTING.fetch).mockResolvedValue('balanced')
    vi.mocked(SEARCH_EFFORT_LEVEL_SETTING.save).mockResolvedValue('thorough')
    const fetchStream = vi.mocked(bff.fetchFleetTableStream)
    fetchStream.mockReset().mockImplementation(() => new Promise(() => {}))

    const { result } = renderHook(
      () => {
        useFleetTableStream(scope, true)
        return useSearchEffortLevelSetting(scope.gameId)
      },
      { wrapper: createWrapper(client) }
    )
    await waitFor(() => expect(result.current.canEdit).toBe(true))
    expect(fetchStream).toHaveBeenCalledTimes(1)

    act(() => result.current.save('thorough'))
    await waitFor(() => expect(result.current.savedValue).toBe('thorough'))
    expect(fetchStream).toHaveBeenCalledTimes(1)
  })

  it('does not refetch catalog when scores inference revision bumps', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })

    vi.mocked(bff.fetchFleetTableStream).mockImplementation(
      async (_scope, _playerIds, handlers) => {
        handlers.onEvent({
          type: 'complete',
          playerId: 8,
          isFinal: true,
          summary: 'ok',
        })
        handlers.onEvent({
          type: 'complete',
          playerId: 9,
          isFinal: true,
          summary: 'ok',
        })
      }
    )

    render(<FleetTileWithOwnedStream analyticScope={scope} fetchEnabled />, {
      wrapper: createWrapper(client),
    })

    await screen.findByRole('region', { name: 'Alice fleet table' })

    const callsAfterInitialLoad = vi.mocked(fetchFleetComponentCatalog).mock.calls.length

    act(() => {
      bumpScoresInferenceRevision(scope)
    })

    await waitFor(() => {
      expect(vi.mocked(fetchFleetComponentCatalog).mock.calls.length).toBe(callsAfterInitialLoad)
    })
  })
})
