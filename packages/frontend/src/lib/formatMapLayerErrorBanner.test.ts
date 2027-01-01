import { describe, expect, it } from 'vitest'
import { BffHttpError } from '../api/bffHttpError'
import { formatMapLayerErrorBanner } from './formatMapLayerErrorBanner'

describe('formatMapLayerErrorBanner', () => {
  it('names the analytic and includes the failure detail', () => {
    const text = formatMapLayerErrorBanner([
      {
        analyticId: 'homeworld-locator',
        analyticName: 'Homeworld locator',
        error: new BffHttpError(
          422,
          'Turn 59 is not stored. Log in to Planets.nu to load it.',
          'GET /bff/analytics/homeworld-locator/map'
        ),
      },
    ])
    expect(text).toBe(
      'Homeworld locator: Turn 59 is not stored. Log in to Planets.nu to load it.'
    )
  })

  it('does not repeat the name when the detail starts with it', () => {
    expect(
      formatMapLayerErrorBanner([
        {
          analyticId: 'homeworld-locator',
          analyticName: 'Homeworld locator',
          error: new Error('homeworld locator is not available'),
        },
      ])
    ).toBe('homeworld locator is not available')
  })

  it('prefixes catalog name when detail does not already name it', () => {
    expect(
      formatMapLayerErrorBanner([
        {
          analyticId: 'connections',
          analyticName: 'Connections',
          error: new Error('warpSpeed must be between 1 and 9.'),
        },
      ])
    ).toBe('Connections: warpSpeed must be between 1 and 9.')
  })

  it('joins multiple layer failures', () => {
    const text = formatMapLayerErrorBanner([
      {
        analyticId: 'homeworld-locator',
        analyticName: 'Homeworld locator',
        error: new Error('turn 59 is not stored'),
      },
      {
        analyticId: 'fleet',
        analyticName: 'Fleet',
        error: new Error('gap fill timed out'),
      },
    ])
    expect(text).toContain('Homeworld locator: turn 59 is not stored')
    expect(text).toContain('Fleet: gap fill timed out')
  })
})
