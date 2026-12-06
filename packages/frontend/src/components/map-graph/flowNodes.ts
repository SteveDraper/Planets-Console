import type { Node } from '@xyflow/react'
import type { CombinedMapData } from '../../api/bff'
import {
  CELL_CENTER_OFFSET,
  NODE_SIZE_FLOW,
  gameMapYToFlowCenterY,
} from './geometry'
import { DotNode, type MapNodeData } from './nodes'

export const nodeTypes = { dot: DotNode }

/** Map coordinates (px, py) are cell indices; node geometry stays fixed and centered on the map cell. */
export function toFlowNodes(nodes: CombinedMapData['nodes']): Node<MapNodeData>[] {
  const half = NODE_SIZE_FLOW / 2
  return nodes.map((node, i) => {
    const x = Number(node.x)
    const y = Number(node.y)
    const px = Number.isFinite(x) ? x : 0
    const py = Number.isFinite(y) ? y : 0
    const cx = px + CELL_CENTER_OFFSET
    const cy = gameMapYToFlowCenterY(py)
    return {
      id: node.id,
      type: 'dot',
      position: { x: cx - half, y: cy - half },
      width: NODE_SIZE_FLOW,
      height: NODE_SIZE_FLOW,
      data: {
        label: node.label,
        ordinal: i + 1,
        x: px,
        y: py,
        planet: node.planet,
        ownerName: node.ownerName,
      },
    }
  })
}
