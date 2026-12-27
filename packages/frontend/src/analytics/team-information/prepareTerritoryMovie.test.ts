import { gzipSync } from 'node:zlib'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  discardTerritoryMoviePage,
  ensureTurnData,
  fetchTerritoryMovie,
  publishTerritoryMoviePage,
} from '../../api/bff'
import { turnEnsureResponseFixture } from '../../lib/gameInfoTestFixtures'
import { perspectiveRow } from '../../lib/perspectiveRowTestFixtures'
import { playerNamesFrom } from '../../lib/playerNames'
import {
  closeTerritoryMovieWindow,
  prepareTerritoryMovie,
  reserveTerritoryMovieWindow,
  showTerritoryMovieDocument,
} from './prepareTerritoryMovie'

vi.mock('../../api/bff', () => ({
  ensureTurnData: vi.fn(),
  fetchTerritoryMovie: vi.fn(),
  publishTerritoryMoviePage: vi.fn(),
  discardTerritoryMoviePage: vi.fn(),
}))

function gzipBase64(bytes: Uint8Array): string {
  return gzipSync(bytes).toString('base64')
}

/** Four sections, `turnCount` frames, every component count zero. */
function emptyRingsBase64(turnCount: number): string {
  return gzipBase64(new Uint8Array(4 * turnCount * 2))
}

const emptyRings = emptyRingsBase64(3)

const payload = {
  turn: 3,
  rectangle: { left: 0, bottom: 0, width: 10, height: 10 },
  rings: emptyRings,
  planets: 'PLANETSBLOB',
  players: [{ id: 1, name: 'Ada' }],
  teams: [{ id: 4, name: null }],
}

const names = playerNamesFrom(
  [
    perspectiveRow(1, 'Shell name', { playerId: 1 }),
    perspectiveRow(2, 'dead', { playerId: 2, raceAdjective: 'Lizard' }),
  ],
  null,
  null
)

describe('prepareTerritoryMovie', () => {
  afterEach(() => {
    vi.mocked(ensureTurnData).mockReset()
    vi.mocked(fetchTerritoryMovie).mockReset()
  })

  it('ensures every host turn through the game turn, then returns one document', async () => {
    vi.mocked(ensureTurnData).mockResolvedValue(turnEnsureResponseFixture())
    vi.mocked(fetchTerritoryMovie).mockResolvedValue(payload)
    const html = await prepareTerritoryMovie({
      gameId: '628580',
      perspective: 2,
      gameTurn: 3,
      username: ' ada ',
      names,
    })
    expect(vi.mocked(ensureTurnData).mock.calls.map((call) => call[1])).toEqual([
      { turn: 1, perspective: 2, username: 'ada' },
      { turn: 2, perspective: 2, username: 'ada' },
      { turn: 3, perspective: 2, username: 'ada' },
    ])
    expect(ensureTurnData).toHaveBeenCalledTimes(3)
    expect(fetchTerritoryMovie).toHaveBeenCalledWith('628580', 2)
    expect(html).toContain(emptyRings)
    expect(html).toContain('PLANETSBLOB')
    expect(html).toContain('Back to turn 1')
    expect(html).toContain('#8fff00')
    expect(html).toContain('#fff48f')
    expect(html).toContain('#ab8700')
  })

  it('names a player the stored turns could not name, and leaves teams alone', async () => {
    vi.mocked(ensureTurnData).mockResolvedValue(turnEnsureResponseFixture())
    vi.mocked(fetchTerritoryMovie).mockResolvedValue({
      ...payload,
      players: [
        { id: 1, name: 'Ada' },
        { id: 2, name: null },
      ],
    })
    const html = await prepareTerritoryMovie({
      gameId: '628580',
      perspective: 1,
      gameTurn: 3,
      username: 'ada',
      names,
    })
    expect(html).toContain('"players":[{"id":1,"name":"Ada"},{"id":2,"name":"dead (Lizard)"}]')
    expect(html).toContain('"teams":[{"id":4,"name":null}]')
  })

  it('stops before the payload when an ensure fails', async () => {
    vi.mocked(ensureTurnData)
      .mockResolvedValueOnce(turnEnsureResponseFixture())
      .mockRejectedValueOnce(new Error('missing turn 2'))
    await expect(
      prepareTerritoryMovie({
        gameId: '628580',
        perspective: 1,
        gameTurn: 4,
        username: 'ada',
        names,
      })
    ).rejects.toThrow('missing turn 2')
    expect(fetchTerritoryMovie).not.toHaveBeenCalled()
    expect(ensureTurnData).toHaveBeenCalledTimes(2)
  })

  it('does not build a document when the payload fails', async () => {
    vi.mocked(ensureTurnData).mockResolvedValue(turnEnsureResponseFixture())
    vi.mocked(fetchTerritoryMovie).mockRejectedValue(new Error('payload failed'))
    await expect(
      prepareTerritoryMovie({
        gameId: '628580',
        perspective: 1,
        gameTurn: 1,
        username: 'ada',
        names,
      })
    ).rejects.toThrow('payload failed')
  })

  it.each([
    ['truncated', gzipBase64(Uint8Array.of(1, 0))],
    ['not decodable', 'RINGSBLOB'],
  ])(
    'does not build a document when the ring blob is %s',
    async (_kind, rings) => {
      vi.mocked(ensureTurnData).mockResolvedValue(turnEnsureResponseFixture())
      vi.mocked(fetchTerritoryMovie).mockResolvedValue({ ...payload, rings })
      vi.mocked(publishTerritoryMoviePage).mockClear()
      await expect(
        prepareTerritoryMovie({
          gameId: '628580',
          perspective: 1,
          gameTurn: 3,
          username: 'ada',
          names,
        })
      ).rejects.toThrow('The Territory movie could not be read.')
      expect(publishTerritoryMoviePage).not.toHaveBeenCalled()
    }
  )

  it('rejects a missing game turn before ensuring', async () => {
    await expect(
      prepareTerritoryMovie({
        gameId: '628580',
        perspective: 1,
        gameTurn: 0,
        username: 'ada',
        names,
      })
    ).rejects.toThrow(/current turn/)
    expect(ensureTurnData).not.toHaveBeenCalled()
  })
})

describe('territory movie window', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    vi.useRealTimers()
  })

  it('opens the blank window during the click', () => {
    const opened = {
      closed: false,
      document: { title: '', body: { textContent: '' } },
    }
    const open = vi.spyOn(window, 'open').mockReturnValue(opened as unknown as Window)
    expect(reserveTerritoryMovieWindow()).toBe(opened)
    expect(open).toHaveBeenCalledWith('about:blank', '_blank')
    expect(opened.document.title).toBe('Territory movie')
    expect(opened.document.body.textContent).toBe('Building the Territory movie…')
  })

  it('reports a blocked window before the page is published', () => {
    vi.spyOn(window, 'open').mockReturnValue(null)
    expect(() => reserveTerritoryMovieWindow()).toThrow(/blocked/)
    expect(publishTerritoryMoviePage).not.toHaveBeenCalled()
  })

  it('navigates the reserved window to the console address and drops the page when it closes', async () => {
    vi.useFakeTimers()
    vi.mocked(publishTerritoryMoviePage).mockResolvedValue({
      id: 'abc',
      path: '/bff/territory-movie-pages/abc',
    })
    const opened = { closed: false, location: { href: 'about:blank' } }
    await showTerritoryMovieDocument(opened as unknown as Window, '<html></html>')
    expect(opened.location.href).toBe(`${window.location.origin}/bff/territory-movie-pages/abc`)
    expect(discardTerritoryMoviePage).not.toHaveBeenCalled()
    opened.closed = true
    vi.advanceTimersByTime(1000)
    expect(discardTerritoryMoviePage).toHaveBeenCalledWith('abc')
  })

  it('closes a window that is still open', () => {
    const close = vi.fn()
    closeTerritoryMovieWindow({ closed: false, close } as unknown as Window)
    closeTerritoryMovieWindow({ closed: true, close } as unknown as Window)
    expect(close).toHaveBeenCalledTimes(1)
  })
})
