import type { Edge } from '@xyflow/react'
import type { CombinedMapData } from '../../api/bff'
import { PolylineEdgeOnePixel, StraightEdgeOnePixel, type MapEdgeData } from './edges'
import {
  WormholeEdgeOnePixel,
  type WormholeEdgeData,
} from './stellarCartographyWormholeEdge'

export const edgeTypes = {
  straight: StraightEdgeOnePixel,
  polyline: PolylineEdgeOnePixel,
  wormhole: WormholeEdgeOnePixel,
}

export function toEdges(edges: CombinedMapData['edges']): Edge[] {
  return edges.map((e, i) => {
    if (e.layer === 'wormholes') {
      return {
        id: `e-${e.source}-${e.target}-${i}`,
        source: e.source,
        target: e.target,
        sourceHandle: 's',
        targetHandle: 't',
        type: 'wormhole',
        data: {
          isBidirectional: e.isBidirectional,
          sourceGameX: e.sourceGameX,
          sourceGameY: e.sourceGameY,
          targetGameX: e.targetGameX,
          targetGameY: e.targetGameY,
          wormholeExitOnly: e.wormholeExitOnly,
        } satisfies WormholeEdgeData,
      }
    }
    const wps = e.waypointsInGame
    const hasPoly = Array.isArray(wps) && wps.length > 0
    return {
      id: `e-${e.source}-${e.target}-${i}`,
      source: e.source,
      target: e.target,
      sourceHandle: 's',
      targetHandle: 't',
      type: hasPoly ? 'polyline' : 'straight',
      data: {
        viaFlare: e.viaFlare === true,
        ...(hasPoly ? { waypointsInGame: wps } : {}),
      } satisfies MapEdgeData,
    }
  })
}
