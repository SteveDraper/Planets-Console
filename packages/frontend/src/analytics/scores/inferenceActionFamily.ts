import type { DepartureReceiver } from '../../api/inferenceStreamEventSchema'

/** Sort/display families for inference solution line action ids. */
export type InferenceActionFamily =
  | 'combo'
  | 'starbase_defense_total'
  | 'planet_defense_total'
  | 'fighter'
  | 'torps_loaded'
  | 'other'

export function isComboActionId(actionId: string): boolean {
  return actionId.startsWith('combo_')
}

export function isStarbaseDefenseTotalActionId(actionId: string): boolean {
  return actionId === 'starbase_defense_posts_added_total'
}

export function isPlanetDefenseTotalActionId(actionId: string): boolean {
  return actionId === 'planet_defense_posts_added_total'
}

export function isFighterActionId(actionId: string): boolean {
  return actionId.includes('fighter') || actionId.startsWith('fighters_')
}

export function isTorpsLoadedActionId(actionId: string): boolean {
  return actionId.startsWith('ship_torps_loaded_')
}

/** Class of the ships a ``ship_departure:<class>:<military>`` action departs; null for other actions. */
export function shipDepartureClass(actionId: string): DepartureReceiver['shipClass'] | null {
  const [family, shipClass] = actionId.split(':')
  if (family !== 'ship_departure') {
    return null
  }
  return shipClass === 'warship' || shipClass === 'freighter' ? shipClass : null
}

/** How an action moves ships between the row's player and one other player. */
export type CounterpartyTransfer = {
  kind: 'trade' | 'same_class_swap' | 'acquired'
  shipClass: DepartureReceiver['shipClass']
}

/**
 * The transfer a ``trade:<class>:with:<player>:<military>`` or
 * ``acquired:<class>:from:<player>`` action describes; null for other actions.
 */
export function counterpartyTransfer(actionId: string): CounterpartyTransfer | null {
  const [family, shipClass, , , militaryKind] = actionId.split(':')
  if (shipClass !== 'warship' && shipClass !== 'freighter') {
    return null
  }
  if (family === 'trade') {
    return { kind: militaryKind === 'swap' ? 'same_class_swap' : 'trade', shipClass }
  }
  return family === 'acquired' ? { kind: 'acquired', shipClass } : null
}

/** Broader than sort defense totals; used for aggregate Shield icons. */
export function isDefenseRelatedActionId(actionId: string): boolean {
  return actionId.includes('defense')
}

const DISPLAY_RANK_BY_FAMILY: Record<InferenceActionFamily, number> = {
  combo: 0,
  starbase_defense_total: 1,
  planet_defense_total: 2,
  fighter: 3,
  torps_loaded: 4,
  other: 5,
}

export function classifyInferenceActionFamily(
  actionId: string
): InferenceActionFamily {
  if (isComboActionId(actionId)) {
    return 'combo'
  }
  if (isStarbaseDefenseTotalActionId(actionId)) {
    return 'starbase_defense_total'
  }
  if (isPlanetDefenseTotalActionId(actionId)) {
    return 'planet_defense_total'
  }
  if (isFighterActionId(actionId)) {
    return 'fighter'
  }
  if (isTorpsLoadedActionId(actionId)) {
    return 'torps_loaded'
  }
  return 'other'
}

export function inferenceActionDisplayRank(actionId: string): number {
  return DISPLAY_RANK_BY_FAMILY[classifyInferenceActionFamily(actionId)]
}

/** Icon kinds for aggregate (non-hull) solution lines. */
export type InferenceActionAggregateIconKind = 'torps' | 'fighter' | 'defense' | 'unknown'

/** Torps and fighters take precedence over the broader defense match. */
export function inferenceActionAggregateIconKind(
  actionId: string
): InferenceActionAggregateIconKind {
  if (isTorpsLoadedActionId(actionId)) {
    return 'torps'
  }
  if (isFighterActionId(actionId)) {
    return 'fighter'
  }
  if (isDefenseRelatedActionId(actionId)) {
    return 'defense'
  }
  return 'unknown'
}
