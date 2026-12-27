import { describe, it, expect, vi, afterEach } from 'vitest'
import {
  BffHttpError,
  fetchGames,
  fetchLoadAllTurnsStatus,
  fetchStellarCartographySample,
  fetchStellarCartographyTurnSummary,
  fetchStoredGameInfo,
  fetchStoredTurnPerspectives,
  fetchTerritoryMovie,
  isBffNotFoundError,
  isGenericServerErrorMessage,
  normalizeMapDataResponse,
  withEndpointIfGeneric,
} from './bff'
import { INCLUDE_DIAGNOSTICS_SESSION_KEY } from './bffSend'

describe('withEndpointIfGeneric', () => {
  it('appends endpoint for Internal Server Error', () => {
    expect(
      withEndpointIfGeneric('Internal Server Error', 'POST /bff/games/1/info')
    ).toBe('Internal Server Error (POST /bff/games/1/info)')
  })

  it('does not append for specific API messages', () => {
    expect(
      withEndpointIfGeneric('Login credentials are required.', 'POST /bff/games/1/info')
    ).toBe('Login credentials are required.')
  })

  it('appends for bare 500 status message', () => {
    expect(withEndpointIfGeneric('500', 'GET /bff/games')).toBe('500 (GET /bff/games)')
  })

  it('does not append for 404', () => {
    expect(withEndpointIfGeneric('404', 'GET /bff/games')).toBe('404')
  })

  it('does not duplicate endpoint if already present', () => {
    expect(
      withEndpointIfGeneric('500 (GET /bff/games)', 'GET /bff/games')
    ).toBe('500 (GET /bff/games)')
  })
})

describe('isBffNotFoundError', () => {
  it('is true for an HTTP 404, whatever its message says', () => {
    const label = 'GET /bff/games/1/info'
    expect(isBffNotFoundError(new BffHttpError(404, 'Stored data was not found.', label))).toBe(true)
  })

  it('is false for other statuses and for errors with no HTTP response', () => {
    const label = 'GET /bff/games/1/info'
    expect(isBffNotFoundError(new BffHttpError(500, 'Not Found', label))).toBe(false)
    expect(isBffNotFoundError(new Error('404 (GET /bff/games/1/info)'))).toBe(false)
  })
})

describe('isGenericServerErrorMessage', () => {
  it('treats empty as generic', () => {
    expect(isGenericServerErrorMessage('')).toBe(true)
  })
})

describe('bffRequest (network failure)', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    sessionStorage.removeItem(INCLUDE_DIAGNOSTICS_SESSION_KEY)
  })

  it('appends includeDiagnostics=true to /bff paths when session recording is on', async () => {
    sessionStorage.setItem(INCLUDE_DIAGNOSTICS_SESSION_KEY, '1')
    const fetchMock = vi.fn(() =>
      Promise.resolve(new Response(JSON.stringify({ games: [] }), { status: 200 }))
    )
    vi.stubGlobal('fetch', fetchMock)
    await fetchGames()
    expect(fetchMock).toHaveBeenCalledWith(
      '/bff/games?includeDiagnostics=true',
      undefined
    )
  })

  it('fetchGames throws an error that names the BFF path', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(() => Promise.reject(new TypeError('Failed to fetch')))
    )
    await expect(fetchGames()).rejects.toSatisfy((thrown: unknown) => {
      expect(thrown).toBeInstanceOf(Error)
      const m = (thrown as Error).message
      expect(m).toMatch(/GET \/bff\/games/)
      return true
    })
  })
})

describe('stored-data requests that fail', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it.each([
    ['stored game info', () => fetchStoredGameInfo('1')],
    ['stored turn perspectives', () => fetchStoredTurnPerspectives('1', 5)],
    ['load-all status', () => fetchLoadAllTurnsStatus('1', 'alice')],
  ])('%s keeps the HTTP status and the detail', async (_name, send) => {
    vi.stubGlobal(
      'fetch',
      vi.fn(() =>
        Promise.resolve(
          new Response(JSON.stringify({ detail: 'Stored data was not found.' }), { status: 404 })
        )
      )
    )
    const failure = await send().catch((err: unknown) => err)
    expect(isBffNotFoundError(failure)).toBe(true)
    expect((failure as Error).message).toBe('Stored data was not found.')
  })
})

describe('requests whose path holds a perspective', () => {
  const scope = { gameId: '1', turn: 5, perspective: 97 }

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it.each([
    ['territory movie', () => fetchTerritoryMovie('1', 97)],
    ['cartography sample', () => fetchStellarCartographySample(scope, 10, 20)],
    ['cartography summary', () => fetchStellarCartographyTurnSummary(scope)],
  ])('%s shows no perspective when the server or the network fails', async (_name, send) => {
    const fetchMock = vi.fn<typeof fetch>()
    vi.stubGlobal('fetch', fetchMock)

    fetchMock.mockResolvedValueOnce(new Response('', { status: 500 }))
    const serverFailure = await send().catch((err: unknown) => err)
    fetchMock.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    const networkFailure = await send().catch((err: unknown) => err)

    for (const failure of [serverFailure, networkFailure]) {
      expect((failure as Error).message).toContain('GET /bff/games/1/')
      expect((failure as Error).message).not.toContain('97')
    }
    expect(fetchMock.mock.calls[0]?.[0]).toContain('/97/')
  })
})

describe('normalizeMapDataResponse', () => {
  it('copies planet onto each node as a plain object', () => {
    const raw = {
      analyticId: 'base-map',
      nodes: [
        {
          id: 'p1',
          label: 'p1',
          x: 10,
          y: 20,
          planet: { id: 1, name: 'Homeworld' },
        },
      ],
      edges: [],
    }
    const out = normalizeMapDataResponse(raw)
    expect(out.nodes[0].planet).toEqual({ id: 1, name: 'Homeworld' })
    expect(out.nodes[0].planet).not.toBe((raw.nodes[0] as { planet: object }).planet)
  })

  it('keeps nodes only when x and y parse as finite numbers (no boolean coercion)', () => {
    const raw = {
      analyticId: 'base-map',
      nodes: [
        { id: 'a', label: 'a', x: true, y: false },
        { id: 'b', label: 'b', x: '12', y: '-3' },
        { id: 'c', label: 'c', x: null, y: '' },
        { id: 'd', label: 'd' },
      ],
      edges: [],
    }
    const out = normalizeMapDataResponse(raw)
    expect(out.nodes).toHaveLength(1)
    expect(out.nodes[0]).toMatchObject({ id: 'b', x: 12, y: -3 })
  })

  it('preserves normalWellCells on base-map nodes', () => {
    const cells = [{ x: 10, y: 20 }, { x: 11, y: 20 }]
    const raw = {
      analyticId: 'base-map',
      nodes: [
        {
          id: 'p1',
          label: 'p1',
          x: 10,
          y: 20,
          planet: { id: 1 },
          normalWellCells: cells,
        },
      ],
      edges: [],
    }
    const out = normalizeMapDataResponse(raw)
    expect(out.nodes[0].normalWellCells).toEqual(cells)
  })

  it('drops normalWellCells with non-integer or coercible-invalid coordinates', () => {
    const raw = {
      analyticId: 'base-map',
      nodes: [
        {
          id: 'p1',
          label: 'p1',
          x: 10,
          y: 20,
          normalWellCells: [
            { x: 10, y: 20 },
            { x: null, y: 0 },
            { x: true, y: 0 },
            { x: '', y: 0 },
            { x: 10.5, y: 20 },
            { x: '11', y: '20' },
            { x: 12, y: 21 },
          ],
        },
      ],
      edges: [],
    }
    const out = normalizeMapDataResponse(raw)
    expect(out.nodes[0].normalWellCells).toEqual([
      { x: 10, y: 20 },
      { x: 11, y: 20 },
      { x: 12, y: 21 },
    ])
  })

  it('reads nested snapshot from Planet key when planet is absent', () => {
    const raw = {
      analyticId: 'base-map',
      nodes: [{ id: 'p2', label: 'p2', x: 0, y: 0, Planet: { id: 2, name: 'Alt' } }],
      edges: [],
    }
    const out = normalizeMapDataResponse(raw)
    expect(out.nodes[0].planet?.name).toBe('Alt')
  })

  it('keeps ion storm overlay class only when Core sends it on the wire', () => {
    const raw = {
      analyticId: 'stellar-cartography',
      nodes: [],
      edges: [],
      overlayCircles: [
        {
          layer: 'ion-storms',
          id: 'is-1',
          x: 10,
          y: 20,
          radius: 30,
          voltage: 120,
          class: 3,
        },
        {
          layer: 'ion-storms',
          id: 'is-2',
          x: 40,
          y: 50,
          radius: 60,
          voltage: 220,
        },
      ],
    }

    const out = normalizeMapDataResponse(raw)
    expect(out.overlayCircles).toEqual([
      {
        layer: 'ion-storms',
        id: 'is-1',
        x: 10,
        y: 20,
        radius: 30,
        voltage: 120,
        class: 3,
      },
    ])
  })

  it('drops planet pair routes when planet ids are null, empty string, or non-integer', () => {
    const raw = {
      analyticId: 'connections',
      nodes: [],
      edges: [],
      routes: [
        { fromPlanetId: null, toPlanetId: 2, viaFlare: false },
        { fromPlanetId: 1, toPlanetId: '', viaFlare: false },
        { fromPlanetId: 1.5, toPlanetId: 2, viaFlare: false },
        { fromPlanetId: '3', toPlanetId: '4', viaFlare: false },
      ],
    }
    const out = normalizeMapDataResponse(raw)
    expect(out.routes).toEqual([{ fromPlanetId: 3, toPlanetId: 4, viaFlare: false }])
  })

  it('keeps flare illustrativeRoute waypointOffset and arrivalOffset when valid', () => {
    const raw = {
      analyticId: 'connections',
      nodes: [],
      edges: [],
      routes: [
        {
          fromPlanetId: 1,
          toPlanetId: 2,
          viaFlare: true,
          illustrativeRoute: [
            { kind: 'normal', to: { x: 0, y: 0 } },
            {
              kind: 'flare',
              to: { x: 3, y: 4 },
              waypointOffset: [10, 20],
              arrivalOffset: [5, -1],
            },
          ],
        },
      ],
    }
    const out = normalizeMapDataResponse(raw)
    const flare = out.routes![0].illustrativeRoute![1]
    expect(flare.waypointOffset).toEqual([10, 20])
    expect(flare.arrivalOffset).toEqual([5, -1])
  })

  it('drops illustrative steps when to.x / to.y are not finite numbers (e.g. null, empty string)', () => {
    const raw = {
      analyticId: 'connections',
      nodes: [],
      edges: [],
      routes: [
        {
          fromPlanetId: 1,
          toPlanetId: 2,
          viaFlare: true,
          illustrativeRoute: [
            { kind: 'normal', to: { x: null, y: 0 } },
            { kind: 'normal', to: { x: 5, y: 6 } },
            { kind: 'normal', to: { x: '', y: 7 } },
          ],
        },
      ],
    }
    const out = normalizeMapDataResponse(raw)
    expect(out.routes![0].illustrativeRoute).toEqual([
      { kind: 'normal', to: { x: 5, y: 6 } },
    ])
  })

  it('omits waypoint/arrival offset pairs when an element is null, empty string, or non-numeric (no coercion to 0)', () => {
    const raw: unknown = JSON.parse(
      `{
        "analyticId": "connections",
        "nodes": [],
        "edges": [],
        "routes": [
          {
            "fromPlanetId": 1,
            "toPlanetId": 2,
            "viaFlare": true,
            "illustrativeRoute": [
              {
                "kind": "flare",
                "to": { "x": 0, "y": 0 },
                "waypointOffset": [null, 1],
                "arrivalOffset": ["", 2]
              },
              { "kind": "normal", "to": { "x": 1, "y": 1 } }
            ]
          }
        ]
      }`
    )
    const out = normalizeMapDataResponse(raw)
    const step = out.routes![0].illustrativeRoute![0]
    expect(step.waypointOffset).toBeUndefined()
    expect(step.arrivalOffset).toBeUndefined()
  })

  it('accepts snake_case offset keys and omits invalid offset tuples', () => {
    const raw = {
      analyticId: 'connections',
      nodes: [],
      edges: [],
      routes: [
        {
          fromPlanetId: 1,
          toPlanetId: 2,
          viaFlare: true,
          illustrativeRoute: [
            {
              kind: 'flare',
              to: { x: 0, y: 0 },
              waypoint_offset: [1, 2],
              arrival_offset: [3, 4],
            },
            {
              kind: 'flare',
              to: { x: 1, y: 1 },
              waypointOffset: [0, Number.NaN],
            },
            {
              kind: 'normal',
              to: { x: 2, y: 2 },
            },
          ],
        },
      ],
    }
    const out = normalizeMapDataResponse(raw)
    const steps = out.routes![0].illustrativeRoute!
    expect(steps[0].waypointOffset).toEqual([1, 2])
    expect(steps[0].arrivalOffset).toEqual([3, 4])
    expect(steps[1].waypointOffset).toBeUndefined()
    expect(steps[2].waypointOffset).toBeUndefined()
  })

  it('parses stellar cartography meta counts and nuIonStorms flag', () => {
    const out = normalizeMapDataResponse({
      analyticId: 'stellar-cartography',
      nodes: [],
      edges: [],
      meta: {
        nebulae: '3',
        ion_storms: 2,
        nuionstorms: true,
        star_clusters: 4,
        neutronClusters: 1,
        black_holes: 2,
        wormholes: 5,
        wormhole_edges: 10,
      },
    })
    expect(out.meta).toEqual({
      nebulae: 3,
      ionStorms: 2,
      nuIonStorms: true,
      starClusters: 4,
      neutronClusters: 1,
      blackHoles: 2,
      wormholes: 5,
      wormholeEdges: 10,
    })
  })

  it('parses minefields facts and drops invalid entries', () => {
    const out = normalizeMapDataResponse({
      analyticId: 'minefields',
      nodes: [],
      edges: [],
      minefields: [
        {
          id: 18,
          ownerId: 2,
          isWeb: false,
          isHidden: false,
          x: 2131,
          y: 1417,
          units: 85,
          infoTurn: 111,
          friendlyCode: '???',
          preRadius: 9,
          postRadius: 8,
        },
        { id: 'bad' },
      ],
    })
    expect(out.minefields).toEqual([
      {
        id: 18,
        ownerId: 2,
        isWeb: false,
        isHidden: false,
        x: 2131,
        y: 1417,
        units: 85,
        infoTurn: 111,
        friendlyCode: '???',
        preRadius: 9,
        postRadius: 8,
      },
    ])
  })

  it('omits meta when wire payload has no recognized fields', () => {
    const out = normalizeMapDataResponse({
      analyticId: 'stellar-cartography',
      nodes: [],
      edges: [],
      meta: { unknownField: 1, nebulae: null },
    })
    expect(out.meta).toBeUndefined()
  })
})
