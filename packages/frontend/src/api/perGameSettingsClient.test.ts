import { afterEach, describe, expect, it, vi } from 'vitest'
import { BffHttpError } from './bffHttpError'
import { BACKFILL_EARLIER_TURNS_SETTING } from './perGameSettingsClient'

function stubFetch(status: number, body: unknown) {
  const fetchStub = vi.fn(async () => new Response(JSON.stringify(body), { status }))
  vi.stubGlobal('fetch', fetchStub)
  return fetchStub
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('BACKFILL_EARLIER_TURNS_SETTING', () => {
  const path = '/bff/games/a%2Fb/backfill-earlier-turns'

  it('fetches the bare value', async () => {
    const fetchStub = stubFetch(200, { backfillEarlierTurns: true })
    await expect(BACKFILL_EARLIER_TURNS_SETTING.fetch('a/b')).resolves.toBe(true)
    expect(fetchStub.mock.calls).toEqual([[path, undefined]])
  })

  it('saves a value and returns the stored one', async () => {
    const fetchStub = stubFetch(200, { backfillEarlierTurns: false })
    await expect(BACKFILL_EARLIER_TURNS_SETTING.save('a/b', false)).resolves.toBe(false)
    expect(fetchStub.mock.calls).toEqual([
      [
        path,
        {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: '{"backfillEarlierTurns":false}',
        },
      ],
    ])
  })

  it.each([
    ['fetch', () => BACKFILL_EARLIER_TURNS_SETTING.fetch('1')],
    ['save', () => BACKFILL_EARLIER_TURNS_SETTING.save('1', true)],
  ])('rejects with the BFF detail when a %s fails', async (_name, send) => {
    stubFetch(404, { detail: 'Game 1 is not stored.' })
    const failure = send()
    await expect(failure).rejects.toBeInstanceOf(BffHttpError)
    await expect(failure).rejects.toThrow('Game 1 is not stored.')
  })
})
