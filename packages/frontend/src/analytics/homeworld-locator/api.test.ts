import { afterEach, describe, expect, it, vi } from 'vitest'
import { sampleScope } from '../../lib/mapAnalyticQueryTestFixtures'
import { fetchHomeworldLocatorMap, fetchHomeworldLocatorTable } from './api'

describe.each([
  ['map', fetchHomeworldLocatorMap],
  ['table', fetchHomeworldLocatorTable],
] as const)('homeworld locator %s request', (view, fetchPayload) => {
  const path = `/bff/analytics/homeworld-locator/${view}`

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('asks for its own view of the scope, uncached, and rejects an invalid payload', async () => {
    const fetchMock = vi.fn().mockResolvedValue(Response.json({ unexpected: true }))
    vi.stubGlobal('fetch', fetchMock)

    await expect(fetchPayload(sampleScope)).rejects.toThrow(
      `GET ${path}: invalid homeworld locator payload`
    )

    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url, init] = fetchMock.mock.calls[0]
    const requested = new URL(String(url), 'http://localhost')
    expect(requested.pathname).toBe(path)
    expect(requested.searchParams.get('gameId')).toBe(sampleScope.gameId)
    expect(requested.searchParams.get('turn')).toBe(String(sampleScope.turn))
    expect(requested.searchParams.get('perspective')).toBe(String(sampleScope.perspective))
    expect(init).toMatchObject({ cache: 'no-store' })
  })

  it('reports the server error text', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(Response.json({ detail: 'Turn 4 is not stored.' }, { status: 422 }))
    )

    await expect(fetchPayload(sampleScope)).rejects.toThrow('Turn 4 is not stored.')
  })
})
