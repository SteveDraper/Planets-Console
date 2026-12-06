import type { CSSProperties } from 'react'
import { Handle, Position } from '@xyflow/react'
import type { MapPlanetSnapshot } from '../../api/bff'
import { NODE_SIZE_FLOW } from './geometry'

export type MapNodeData = {
  label?: string
  ordinal: number
  x: number
  y: number
  planet?: MapPlanetSnapshot
  ownerName?: string | null
}

/** Invisible handle at node center so edges connect to dot center. */
const centerHandleStyle: CSSProperties = {
  position: 'absolute',
  top: '50%',
  left: '50%',
  transform: 'translate(-50%, -50%)',
  opacity: 0,
  width: 12,
  height: 12,
  minWidth: 12,
  minHeight: 12,
  border: 'none',
  padding: 0,
  background: 'transparent',
  pointerEvents: 'none',
}

/** Invisible routing node; visible dot is drawn by the overlay. */
export function DotNode() {
  return (
    <div
      className="relative"
      style={{
        width: NODE_SIZE_FLOW,
        height: NODE_SIZE_FLOW,
        minWidth: NODE_SIZE_FLOW,
        minHeight: NODE_SIZE_FLOW,
      }}
    >
      <Handle type="target" position={Position.Left} id="t" style={centerHandleStyle} />
      <Handle type="source" position={Position.Left} id="s" style={centerHandleStyle} />
      {/* Planet labels are rendered in a separate overlay to keep pixel-stable positioning. */}
    </div>
  )
}
