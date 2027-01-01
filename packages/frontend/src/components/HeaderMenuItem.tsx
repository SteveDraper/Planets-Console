import type { ReactNode } from 'react'
import { cn } from '../lib/utils'

type HeaderMenuItemProps = {
  onSelect: () => void
  disabled?: boolean
  children: ReactNode
}

export function HeaderMenuItem({ onSelect, disabled = false, children }: HeaderMenuItemProps) {
  return (
    <button
      type="button"
      disabled={disabled}
      className={cn(
        'w-full px-3 py-2 text-left text-xs text-slate-200 hover:bg-white/10',
        'disabled:cursor-not-allowed disabled:opacity-50'
      )}
      onClick={onSelect}
    >
      {children}
    </button>
  )
}
