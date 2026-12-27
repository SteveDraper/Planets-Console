import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { DiagnosticsScoresTab } from './DiagnosticsScoresTab'

describe('DiagnosticsScoresTab', () => {
  it('heads each player with the name and shows no player number', () => {
    render(
      <DiagnosticsScoresTab
        snapshot={{
          scope: { gameId: '628580', turn: 111, perspective: 1 },
          capturedAt: '2026-01-01T00:00:00.000Z',
          includeBuildInference: true,
          players: [
            {
              playerId: 8,
              playerLabel: 'Fred (Lizard)',
              status: 'exact',
              summary: 'Best: no actions',
              turn: 111,
              diagnostics: {},
            },
          ],
        }}
        onCopy={vi.fn()}
      />
    )

    expect(screen.getByRole('heading', { name: 'Fred (Lizard)' })).toBeInTheDocument()
    expect(screen.getByText('Turn 111 · exact')).toBeInTheDocument()
    expect(screen.queryByText(/Player 8/)).toBeNull()
  })
})
