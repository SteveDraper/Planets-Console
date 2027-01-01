import { describe, expect, it, beforeEach } from 'vitest'
import { connectionsMapAnalytic, connectionsMapQueryKey } from './connections/mapAnalytic'
import { useConnectionsMapParamsStore } from './connections/connectionsMapParamsStore'
import { fleetMapAnalytic } from './fleet/mapAnalytic'
import { stellarCartographyMapAnalytic } from './stellar-cartography/mapAnalytic'
import {
  BASE_MAP_ANALYTIC_ID,
  CONNECTIONS_ANALYTIC_ID,
  FLEET_ANALYTIC_ID,
  HOMEWORLD_LOCATOR_ANALYTIC_ID,
  MINEFIELDS_ANALYTIC_ID,
  STELLAR_CARTOGRAPHY_ANALYTIC_ID,
  TEAM_INFORMATION_ANALYTIC_ID,
  VISIBILITY_ANALYTIC_ID,
} from './mapAnalyticIds'
import {
  defaultMapAnalyticRegistration,
  defaultMapAnalyticQuerySpec,
  defaultMapLayerMerger,
  mapAnalyticQuerySpecFor,
  mapAnalyticRegistrationFor,
  REGISTERED_MAP_ANALYTIC_IDS,
  isRegisteredMapAnalytic,
} from './mapAnalyticRegistry'
import { visibilityMapAnalytic, visibilityMapQueryKey } from './visibility/mapAnalytic'
import { homeworldLocatorMapAnalytic } from './homeworld-locator/mapAnalytic'
import { minefieldsMapAnalytic } from './minefields/mapAnalytic'
import { teamInformationMapAnalytic, teamInformationMapQueryKey } from './team-information/mapAnalytic'
import {
  defaultConnectionsParams,
  sampleScope,
} from '../lib/mapAnalyticQueryTestFixtures'

const queryContext = {
  analyticScope: sampleScope,
  analyticFetchEnabled: true,
}

describe('map analytic registry', () => {
  beforeEach(() => {
    useConnectionsMapParamsStore.setState({
      connectionsMapParams: defaultConnectionsParams,
    })
  })
  it('registers every canonical map analytic id explicitly', () => {
    expect(REGISTERED_MAP_ANALYTIC_IDS).toEqual([
      BASE_MAP_ANALYTIC_ID,
      CONNECTIONS_ANALYTIC_ID,
      STELLAR_CARTOGRAPHY_ANALYTIC_ID,
      FLEET_ANALYTIC_ID,
      VISIBILITY_ANALYTIC_ID,
      HOMEWORLD_LOCATOR_ANALYTIC_ID,
      MINEFIELDS_ANALYTIC_ID,
      TEAM_INFORMATION_ANALYTIC_ID,
    ])
    for (const analyticId of REGISTERED_MAP_ANALYTIC_IDS) {
      expect(isRegisteredMapAnalytic(analyticId)).toBe(true)
    }
    expect(mapAnalyticRegistrationFor(BASE_MAP_ANALYTIC_ID)).toBe(defaultMapAnalyticRegistration)
    expect(mapAnalyticRegistrationFor(CONNECTIONS_ANALYTIC_ID)).toBe(connectionsMapAnalytic)
    expect(mapAnalyticRegistrationFor(STELLAR_CARTOGRAPHY_ANALYTIC_ID)).toBe(
      stellarCartographyMapAnalytic
    )
    expect(mapAnalyticRegistrationFor(FLEET_ANALYTIC_ID)).toBe(fleetMapAnalytic)
    expect(mapAnalyticRegistrationFor(VISIBILITY_ANALYTIC_ID)).toBe(visibilityMapAnalytic)
    expect(mapAnalyticRegistrationFor(HOMEWORLD_LOCATOR_ANALYTIC_ID)).toBe(
      homeworldLocatorMapAnalytic
    )
    expect(mapAnalyticRegistrationFor(MINEFIELDS_ANALYTIC_ID)).toBe(minefieldsMapAnalytic)
    expect(mapAnalyticRegistrationFor(TEAM_INFORMATION_ANALYTIC_ID)).toBe(
      teamInformationMapAnalytic
    )
  })

  it('throws for unregistered map analytics', () => {
    expect(isRegisteredMapAnalytic('unknown-analytic')).toBe(false)
    expect(() => mapAnalyticRegistrationFor('unknown-analytic')).toThrow(
      'Unregistered map analytic: unknown-analytic'
    )
  })

  it('wires base map to the default query spec and prefix merger', () => {
    const registration = mapAnalyticRegistrationFor(BASE_MAP_ANALYTIC_ID)
    expect(registration.buildQuerySpec).toBeUndefined()
    expect(registration.mergeLayer).toBe(defaultMapLayerMerger)

    const spec = mapAnalyticQuerySpecFor(BASE_MAP_ANALYTIC_ID, queryContext)
    expect(spec.queryKey).toEqual([
      'analytic',
      sampleScope.gameId,
      BASE_MAP_ANALYTIC_ID,
      'map',
      sampleScope,
      'planet-v2',
    ])
    expect(spec.enabled).toBe(true)
  })

  it('wires connections to a parametric query spec and custom merger', () => {
    const registration = mapAnalyticRegistrationFor(CONNECTIONS_ANALYTIC_ID)
    expect(registration).toBe(connectionsMapAnalytic)
    expect(registration.buildQuerySpec).toBeDefined()
    expect(registration.mergeLayer).not.toBe(defaultMapLayerMerger)

    const spec = mapAnalyticQuerySpecFor(CONNECTIONS_ANALYTIC_ID, queryContext)
    expect(spec.queryKey).toEqual(
      connectionsMapQueryKey(sampleScope, defaultConnectionsParams)
    )
    expect(spec.enabled).toBe(true)
  })

  it('wires stellar cartography to the default query spec and custom merger', () => {
    const registration = mapAnalyticRegistrationFor(STELLAR_CARTOGRAPHY_ANALYTIC_ID)
    expect(registration).toBe(stellarCartographyMapAnalytic)
    expect(registration.buildQuerySpec).toBeUndefined()
    expect(registration.mergeLayer).not.toBe(defaultMapLayerMerger)

    const spec = mapAnalyticQuerySpecFor(STELLAR_CARTOGRAPHY_ANALYTIC_ID, queryContext)
    expect(spec.queryKey).toEqual([
      'analytic',
      sampleScope.gameId,
      STELLAR_CARTOGRAPHY_ANALYTIC_ID,
      'map',
      sampleScope,
      'planet-v2',
    ])
  })

  it('wires fleet to an enabled empty map query; rings paint from the stream overlay', () => {
    const registration = mapAnalyticRegistrationFor(FLEET_ANALYTIC_ID)
    expect(registration).toBe(fleetMapAnalytic)
    expect(registration.buildQuerySpec).toBeDefined()
    expect(registration.mergeLayer).not.toBe(defaultMapLayerMerger)

    const spec = mapAnalyticQuerySpecFor(FLEET_ANALYTIC_ID, queryContext)
    expect(spec.queryKey).toEqual([
      'analytic',
      sampleScope.gameId,
      FLEET_ANALYTIC_ID,
      'map',
      sampleScope,
      'stream-rings-v1',
    ])
    expect(spec.enabled).toBe(true)
  })

  it('wires homeworld locator to a markers query spec and custom merger', () => {
    const registration = mapAnalyticRegistrationFor(HOMEWORLD_LOCATOR_ANALYTIC_ID)
    expect(registration).toBe(homeworldLocatorMapAnalytic)
    expect(registration.buildQuerySpec).toBeDefined()
    expect(registration.mergeLayer).not.toBe(defaultMapLayerMerger)

    const spec = mapAnalyticQuerySpecFor(HOMEWORLD_LOCATOR_ANALYTIC_ID, queryContext)
    expect(spec.queryKey).toEqual([
      'analytic',
      sampleScope.gameId,
      HOMEWORLD_LOCATOR_ANALYTIC_ID,
      'map',
      sampleScope,
      'sectors-v7',
    ])
    expect(spec.enabled).toBe(true)
  })

  it('wires visibility to the query its tile reads and a custom merger', () => {
    const registration = mapAnalyticRegistrationFor(VISIBILITY_ANALYTIC_ID)
    expect(registration.mergeLayer).not.toBe(defaultMapLayerMerger)

    const spec = mapAnalyticQuerySpecFor(VISIBILITY_ANALYTIC_ID, queryContext)
    expect(spec.queryKey).toEqual(visibilityMapQueryKey(sampleScope))
    expect(spec.enabled).toBe(true)
  })

  it('wires minefields to the default query spec and custom merger', () => {
    const registration = mapAnalyticRegistrationFor(MINEFIELDS_ANALYTIC_ID)
    expect(registration).toBe(minefieldsMapAnalytic)
    expect(registration.buildQuerySpec).toBeUndefined()
    expect(registration.mergeLayer).not.toBe(defaultMapLayerMerger)

    const spec = mapAnalyticQuerySpecFor(MINEFIELDS_ANALYTIC_ID, queryContext)
    expect(spec.queryKey).toEqual([
      'analytic',
      sampleScope.gameId,
      MINEFIELDS_ANALYTIC_ID,
      'map',
      sampleScope,
      'planet-v2',
    ])
    expect(spec.enabled).toBe(true)
  })

  it('wires team information to a territory query spec and custom merger', () => {
    const registration = mapAnalyticRegistrationFor(TEAM_INFORMATION_ANALYTIC_ID)
    expect(registration).toBe(teamInformationMapAnalytic)
    expect(registration.buildQuerySpec).toBeDefined()
    expect(registration.mergeLayer).not.toBe(defaultMapLayerMerger)

    const spec = mapAnalyticQuerySpecFor(TEAM_INFORMATION_ANALYTIC_ID, queryContext)
    expect(spec.queryKey).toEqual(teamInformationMapQueryKey(sampleScope))
    expect(spec.queryKey).toEqual([
      'analytic',
      sampleScope.gameId,
      TEAM_INFORMATION_ANALYTIC_ID,
      'map',
      sampleScope,
      'territory-v3',
    ])
    expect(spec.enabled).toBe(true)
  })
})

describe('defaultMapAnalyticQuerySpec', () => {
  it('does not enable the query when scope is null', () => {
    const spec = defaultMapAnalyticQuerySpec(BASE_MAP_ANALYTIC_ID, null, true)

    expect(spec.enabled).toBe(false)
  })
})
