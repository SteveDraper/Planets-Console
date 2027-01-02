import { afterEach, describe, expect, it, vi } from 'vitest'
import { BffHttpError } from './bffHttpError'
import {
  cancelConsoleUpdate,
  checkForConsoleUpdate,
  dismissConsoleUpdateFailure,
  fetchConsoleUpdateState,
  restartIntoConsoleUpdate,
  startConsoleUpdate,
} from './consoleUpdateClient'

function stubFetch(status: number, body: unknown) {
  const fetchStub = vi.fn(async () => new Response(JSON.stringify(body), { status }))
  vi.stubGlobal('fetch', fetchStub)
  return fetchStub
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('checkForConsoleUpdate', () => {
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

describe('the update state', () => {
  const state = { status: 'ready', version: '0.1.12' }

  it('is read without changing it', async () => {
    const fetchStub = stubFetch(200, state)
    await expect(fetchConsoleUpdateState()).resolves.toEqual(state)
    expect(fetchStub.mock.calls).toEqual([['/bff/console-update/state', undefined]])
  })

  it('is returned by starting an update to a version', async () => {
    const fetchStub = stubFetch(200, state)
    await expect(startConsoleUpdate('0.1.12')).resolves.toEqual(state)
    expect(fetchStub.mock.calls).toEqual([
      [
        '/bff/console-update/start',
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: '{"version":"0.1.12"}',
        },
      ],
    ])
  })

  it.each([
    ['cancel', cancelConsoleUpdate],
    ['dismiss', dismissConsoleUpdateFailure],
    ['restart', restartIntoConsoleUpdate],
  ])('is returned by the %s command', async (route, sendCommand) => {
    const fetchStub = stubFetch(200, state)
    await expect(sendCommand()).resolves.toEqual(state)
    expect(fetchStub.mock.calls).toEqual([[`/bff/console-update/${route}`, { method: 'POST' }]])
  })

  it('names the command in the error of a refused one', async () => {
    stubFetch(409, { detail: 'Check for updates again.' })
    await expect(startConsoleUpdate('0.1.9')).rejects.toMatchObject({
      status: 409,
      endpointLabel: 'POST /bff/console-update/start',
    })
  })
})
