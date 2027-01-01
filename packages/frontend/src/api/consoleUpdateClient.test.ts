import { afterEach, describe, expect, it, vi } from 'vitest'
import { BffHttpError } from './bffHttpError'
import { checkForConsoleUpdate } from './consoleUpdateClient'

function stubFetch(status: number, body: unknown) {
  const fetchStub = vi.fn(async () => new Response(JSON.stringify(body), { status }))
  vi.stubGlobal('fetch', fetchStub)
  return fetchStub
}

describe('checkForConsoleUpdate', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('returns the outcome of the check', async () => {
    const outcome = { status: 'up_to_date', installedVersion: '0.1.12' }
    const fetchStub = stubFetch(200, outcome)
    await expect(checkForConsoleUpdate()).resolves.toEqual(outcome)
    expect(fetchStub.mock.calls).toEqual([['/bff/console-update/check', undefined]])
  })

  it('throws the status and detail of an error response', async () => {
    stubFetch(404, { detail: 'Not an installed app.' })
    const failure = await checkForConsoleUpdate().catch((error: unknown) => error)
    expect(failure).toBeInstanceOf(BffHttpError)
    expect(failure).toMatchObject({ status: 404, detail: 'Not an installed app.' })
  })
})
