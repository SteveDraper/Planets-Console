import { afterEach, describe, expect, it, vi } from 'vitest'
import { BffHttpError } from './bffHttpError'
import {
  BACKFILL_EARLIER_TURNS_SETTING,
  SEARCH_EFFORT_LEVEL_SETTING,
  type PerGameSettingSpec,
} from './perGameSettingsClient'

function stubFetch(status: number, body: unknown) {
  const fetchStub = vi.fn(async () => new Response(JSON.stringify(body), { status }))
  vi.stubGlobal('fetch', fetchStub)
  return fetchStub
}

afterEach(() => {
  vi.unstubAllGlobals()
})

function describeSetting<T>(
  name: string,
  setting: PerGameSettingSpec<T>,
  { path, field, value }: { path: string; field: string; value: T }
) {
  describe(name, () => {
    it('fetches the bare value', async () => {
      const fetchStub = stubFetch(200, { [field]: value })
      await expect(setting.fetch('a/b')).resolves.toBe(value)
      expect(fetchStub.mock.calls).toEqual([[path, undefined]])
    })

    it('saves a value and returns the stored one', async () => {
      const fetchStub = stubFetch(200, { [field]: value })
      await expect(setting.save('a/b', value)).resolves.toBe(value)
      expect(fetchStub.mock.calls).toEqual([
        [
          path,
          {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ [field]: value }),
          },
        ],
      ])
    })

    it.each([
      ['fetch', () => setting.fetch('1')],
      ['save', () => setting.save('1', value)],
    ])('rejects with the BFF detail when a %s fails', async (_name, send) => {
      stubFetch(404, { detail: 'Game 1 is not stored.' })
      const failure = send()
      await expect(failure).rejects.toBeInstanceOf(BffHttpError)
      await expect(failure).rejects.toThrow('Game 1 is not stored.')
    })
  })
}

describeSetting('BACKFILL_EARLIER_TURNS_SETTING', BACKFILL_EARLIER_TURNS_SETTING, {
  path: '/bff/games/a%2Fb/backfill-earlier-turns',
  field: 'backfillEarlierTurns',
  value: true,
})

describeSetting('SEARCH_EFFORT_LEVEL_SETTING', SEARCH_EFFORT_LEVEL_SETTING, {
  path: '/bff/games/a%2Fb/search-effort-level',
  field: 'searchEffortLevel',
  value: 'thorough',
})
