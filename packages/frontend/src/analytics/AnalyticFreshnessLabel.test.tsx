import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { AnalyticFreshnessLabel } from './AnalyticFreshnessLabel'

const BEHIND = 'Earlier fleet history may have changed since this was saved.'
const THIS_TURN = "This turn's scoreboard result is not included yet."
const PRIOR = 'Built on a previous-turn fleet that is missing or not final.'
const BACKFILL = 'Turn on Backfill earlier turns to fill this in.'

describe('AnalyticFreshnessLabel', () => {
  it('shows turn load in slate with no title', () => {
    render(
      <AnalyticFreshnessLabel freshness={{ label: 'turn-load', gaps: [] }} isBackfillOn={false} />
    )

    const label = screen.getByText('Turn load')
    expect(label.className).toContain('text-xs')
    expect(label.className).toContain('text-slate-400')
    expect(label).not.toHaveAttribute('title')
  })

  it.each([
    ['fleet_history_behind_mark', BEHIND],
    ['this_turn_scoreboard', THIS_TURN],
    ['prior_fleet_incomplete', PRIOR],
  ] as const)('shows Provisional in amber naming %s and that it is updating', (kind, copy) => {
    render(
      <AnalyticFreshnessLabel freshness={{ label: 'provisional', gaps: [kind] }} isBackfillOn={false} />
    )

    const label = screen.getByText('Provisional')
    expect(label.className).toContain('text-amber-300')
    expect(label).toHaveAttribute('title', `${copy} Updating.`)
  })

  it('names every gap in the order painted', () => {
    render(
      <AnalyticFreshnessLabel
        freshness={{ label: 'provisional', gaps: ['fleet_history_behind_mark', 'prior_fleet_incomplete'] }}
        isBackfillOn
      />
    )

    expect(screen.getByText('Provisional')).toHaveAttribute(
      'title',
      `${BEHIND} ${PRIOR} Updating.`
    )
  })

  it('suggests Backfill on Partial when it is off and the prior fleet is missing', () => {
    render(
      <AnalyticFreshnessLabel
        freshness={{ label: 'partial', gaps: ['prior_fleet_incomplete'] }}
        isBackfillOn={false}
      />
    )

    const label = screen.getByText('Partial')
    expect(label.className).toContain('text-sky-300')
    expect(label).toHaveAttribute('title', `${PRIOR} ${BACKFILL}`)
  })

  it('does not suggest Backfill on Partial when it is already on', () => {
    render(
      <AnalyticFreshnessLabel freshness={{ label: 'partial', gaps: ['prior_fleet_incomplete'] }} isBackfillOn />
    )

    expect(screen.getByText('Partial')).toHaveAttribute('title', PRIOR)
  })

  it('does not suggest Backfill on Partial for a gap Backfill does not fill', () => {
    render(
      <AnalyticFreshnessLabel
        freshness={{ label: 'partial', gaps: ['fleet_history_behind_mark'] }}
        isBackfillOn={false}
      />
    )

    expect(screen.getByText('Partial')).toHaveAttribute('title', BEHIND)
  })

  it('does not suggest Backfill while Provisional', () => {
    render(
      <AnalyticFreshnessLabel
        freshness={{ label: 'provisional', gaps: ['prior_fleet_incomplete'] }}
        isBackfillOn={false}
      />
    )

    expect(screen.getByText('Provisional')).toHaveAttribute('title', `${PRIOR} Updating.`)
  })

  it('renders nothing without a label', () => {
    const { container } = render(<AnalyticFreshnessLabel freshness={null} isBackfillOn={false} />)

    expect(container).toBeEmptyDOMElement()
  })

  it('adds placement classes without dropping the tone', () => {
    render(
      <AnalyticFreshnessLabel
        freshness={{ label: 'turn-load', gaps: [] }}
        isBackfillOn={false}
        className="ml-2 font-normal"
      />
    )

    const label = screen.getByText('Turn load')
    expect(label.className).toContain('ml-2')
    expect(label.className).toContain('font-normal')
    expect(label.className).toContain('text-slate-400')
  })
})
