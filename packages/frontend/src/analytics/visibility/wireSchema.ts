/** Visibility map wire: runtime validation of the fields the shared map shape lacks. */

import { z } from 'zod'
import { VISIBILITY_REGION_KINDS } from './kinds'

export const visibilityMapWireSchema = z.object({
  /** Kinds that apply under the game's settings, including those that cover nothing. */
  availableRegionKinds: z.array(z.enum(VISIBILITY_REGION_KINDS)),
})

export type VisibilityMapWire = z.infer<typeof visibilityMapWireSchema>
