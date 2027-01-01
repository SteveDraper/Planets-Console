import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { describe, expect, it, vi } from 'vitest'
import type { ReactNode } from 'react'
import { AnalyticsBar } from './AnalyticsBar'
import type { AnalyticItem } from '../api/bff'

vi.mock('../api/bff', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/bff')>()
  return {
    ...actual,
    fetchAnalyticTable: vi.fn().mockResolvedValue({
      analyticId: 'scores',
      columns: ['Planets'],
      rows: [['12']],
      rowPlayerIds: [1],
      buildInferenceAvailable: true,
    }),
  }
})

const catalog: AnalyticItem[] = [
  { id: 'scores', name: 'Scores', supportsTable: true, supportsMap: false, type: 'selectable' },
  {
    id: 'unregistered-selectable',
    name: 'Mystery',
    supportsTable: true,
    supportsMap: false,
    type: 'selectable',
  },
  { id: 'base-map', name: 'Map', supportsTable: false, supportsMap: true, type: 'base' },
  {
    id: 'visibility-history',
    name: 'Visibility history',
    supportsTable: false,
    supportsMap: true,
    type: 'companion',
  },
]

function renderBar(
  viewMode: 'tabular' | 'map' = 'tabular',
  enabledIds: Set<string> = new Set()
) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <AnalyticsBar
      analytics={catalog}
      enabledIds={enabledIds}
      onToggle={() => {}}
      viewMode={viewMode}
      turnDataReady
      analyticScope={null}
      isFuture={false}
      reportShellError={() => {}}
    />,
    {
      wrapper: ({ children }: { children: ReactNode }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    }
  )
}

describe('AnalyticsBar shell registration', () => {
  it('mounts a registered custom tile in the matching view mode', async () => {
    const user = userEvent.setup()
    renderBar('tabular', new Set(['scores']))
    expect(screen.getByText('Scores')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Expand Scores options' }))
    expect(screen.getByLabelText('Include build inference')).toBeInTheDocument()
  })

  it('uses a generic checkbox for an unregistered selectable id', () => {
    renderBar('tabular')
    expect(screen.getByText('Mystery')).toBeInTheDocument()
    const mystery = screen.getByText('Mystery').closest('label')
    expect(mystery?.querySelector('input[type="checkbox"]')).not.toBeNull()
  })

  it.each(['tabular', 'map'] as const)('lists only selectable analytics in %s mode', (viewMode) => {
    renderBar(viewMode)
    expect(screen.getAllByRole('listitem')).toHaveLength(2)
    expect(screen.queryByText('Map')).not.toBeInTheDocument()
    expect(screen.queryByText('Visibility history')).not.toBeInTheDocument()
  })

  it('scrolls inside the bar so a tall list stays in the sidebar column', () => {
    const { container } = renderBar()
    const aside = container.querySelector('aside')
    expect(aside).toHaveClass(
      'h-full',
      'max-h-full',
      'min-h-0',
      'overflow-y-auto',
      'overflow-x-clip',
      'overscroll-contain'
    )
  })

  it('falls back to a generic checkbox when a registered factory returns null', () => {
    renderBar('map', new Set(['scores']))
    expect(screen.getByText('Scores')).toBeInTheDocument()
    expect(screen.queryByLabelText('Include build inference')).not.toBeInTheDocument()
  })
})
