import { render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { AnalyticShellScope } from '../../api/bff'
import { scoresTableResponse } from './scoresInferenceStreamTestFixtures'
import { ScoresAnalyticTableTile } from './ScoresAnalyticTableTile'
import { ScoresShellStreamProvider } from './ScoresShellStreamContext'
import { useScoresShellStream } from './useScoresShellStream'
import { useScoresTablePreferencesStore } from '../../stores/scoresTablePreferences'
import { BUILD_INFERENCE_COLUMN, SCORES_TABLE_DATA_COLUMNS } from './scoresTableColumns'

vi.mock('../../api/bff', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/bff')>()
  return {
    ...actual,
    fetchAnalyticTable: vi.fn(),
    fetchScoresTableInferenceStream: vi.fn(() => new Promise(() => {})),
  }
})

vi.mock('../../lib/usePersistStoreHydrated', () => ({
  usePersistStoreHydrated: vi.fn(() => true),
}))

vi.mock('../../api/perGameSettingsClient')

import { fetchAnalyticTable } from '../../api/bff'
import {
  BACKFILL_EARLIER_TURNS_SETTING,
  SEARCH_EFFORT_LEVEL_SETTING,
} from '../../api/perGameSettingsClient'
import { gameInfoShellContextFixture } from '../../lib/gameInfoShellContextTestFixtures'
import { perspectiveRow } from '../../lib/perspectiveRowTestFixtures'
import { useShellStore } from '../../stores/shell'

const sampleScope = { gameId: '628580', turn: 111, perspective: 1 }

function ShellStreamSession({
  analyticScope,
  children,
}: {
  analyticScope: AnalyticShellScope
  children: ReactNode
}) {
  const session = useScoresShellStream(analyticScope, true)
  return <ScoresShellStreamProvider {...session}>{children}</ScoresShellStreamProvider>
}

function renderTile(ui: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(ui, {
    wrapper: ({ children }) => (
      <QueryClientProvider client={client}>
        <ShellStreamSession analyticScope={sampleScope}>{children}</ShellStreamSession>
      </QueryClientProvider>
    ),
  })
}

describe('ScoresAnalyticTableTile', () => {
  beforeEach(() => {
    vi.mocked(BACKFILL_EARLIER_TURNS_SETTING.fetch).mockResolvedValue(false)
    vi.mocked(SEARCH_EFFORT_LEVEL_SETTING.fetch).mockResolvedValue('balanced')
    vi.mocked(fetchAnalyticTable).mockReset()
    vi.mocked(fetchAnalyticTable).mockResolvedValue(scoresTableResponse({ buildInferenceAvailable: true }))
    useShellStore.setState({
      gameInfoContext: gameInfoShellContextFixture({
        perspectives: [perspectiveRow(1, 'Fred', { raceAdjective: 'Lizard' })],
      }),
    })
    useScoresTablePreferencesStore.setState({
      scoresTableParams: { includeBuildInference: false },
    })
  })

  it('fetches the scores table for the scope', async () => {
    renderTile(
      <ScoresAnalyticTableTile
        analyticId="scores"
        analyticScope={sampleScope}
        fetchEnabled
      />
    )

    expect(await screen.findByRole('cell', { name: 'Fred (Lizard)' })).toBeInTheDocument()
    await waitFor(() => {
      expect(fetchAnalyticTable).toHaveBeenCalledTimes(1)
    })
    expect(fetchAnalyticTable).toHaveBeenCalledWith('scores', sampleScope)
  })

  it('renders the shared fallback grid from the same query without a second fetch', async () => {
    renderTile(
      <ScoresAnalyticTableTile
        analyticId="scores"
        analyticScope={sampleScope}
        fetchEnabled
      />
    )

    expect(await screen.findByRole('columnheader', { name: 'Player (race)' })).toBeInTheDocument()
    expect(screen.queryByLabelText('Build inference in progress')).toBeNull()
    await waitFor(() => {
      expect(fetchAnalyticTable).toHaveBeenCalledTimes(1)
    })
  })

  it('keeps the inference table when build inference is included', async () => {
    useScoresTablePreferencesStore.setState({
      scoresTableParams: { includeBuildInference: true },
    })
    vi.mocked(fetchAnalyticTable).mockResolvedValue(
      scoresTableResponse({
        columns: [...SCORES_TABLE_DATA_COLUMNS.slice(1), BUILD_INFERENCE_COLUMN],
        rowPlayerIds: [1],
        rows: [['12', '1', '44', '17', '9001', '3']],
        includeBuildInference: true,
        buildInferenceAvailable: true,
        inferenceByRow: [{ playerId: 1 }],
      })
    )

    renderTile(
      <ScoresAnalyticTableTile
        analyticId="scores"
        analyticScope={sampleScope}
        fetchEnabled
      />
    )

    expect(await screen.findByLabelText('Build inference in progress')).toBeInTheDocument()
    expect(screen.getByRole('cell', { name: 'Fred (Lizard)' })).toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: 'Planets' })).toBeInTheDocument()
    expect(screen.getByRole('cell', { name: '12' })).toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: 'War Ships' })).toBeInTheDocument()
    expect(screen.getByRole('cell', { name: '44' })).toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: 'Freighters' })).toBeInTheDocument()
    expect(screen.getByRole('cell', { name: '17' })).toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: 'Military' })).toBeInTheDocument()
    expect(screen.getByRole('cell', { name: '9001' })).toBeInTheDocument()
    expect(screen.queryByText('Turn load')).not.toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: /Build inference/ })).toBeInTheDocument()
    await waitFor(() => {
      expect(fetchAnalyticTable).toHaveBeenCalledTimes(1)
    })
    expect(fetchAnalyticTable).toHaveBeenCalledWith('scores', sampleScope)
  })

  it('requires the shell stream provider', () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => {})
    expect(() =>
      render(
        <QueryClientProvider client={client}>
          <ScoresAnalyticTableTile analyticId="scores" analyticScope={sampleScope} fetchEnabled />
        </QueryClientProvider>
      )
    ).toThrow('useScoresShellStreamSession must be used within ScoresShellStreamProvider')
    consoleError.mockRestore()
  })
})
