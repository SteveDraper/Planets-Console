import { useId, useLayoutEffect, useRef, type ReactNode, type RefObject } from 'react'
import { useModalKeydownFocusTrap } from '../lib/modalKeydownFocusTrap'
import { restoreFocusToElementOrFallback } from '../lib/restoreFocus'
import { cn } from '../lib/utils'

type ModalFrameProps = {
  title: string
  onClose: () => void
  /** Element that gets focus when the dialog closes. */
  returnFocusRef: RefObject<HTMLElement | null>
  children: ReactNode
}

/** Overlay, title and Close button of a dialog. Mount it only while the dialog is open. */
export function ModalFrame({ title, onClose, returnFocusRef, children }: ModalFrameProps) {
  const titleId = useId()
  const dialogRef = useRef<HTMLDivElement>(null)
  const closeButtonRef = useRef<HTMLButtonElement>(null)

  function closeAndReturnFocus() {
    onClose()
    restoreFocusToElementOrFallback(() => returnFocusRef.current)
  }

  useLayoutEffect(() => {
    closeButtonRef.current?.focus()
  }, [])

  useModalKeydownFocusTrap(true, dialogRef, closeAndReturnFocus)

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60"
      onClick={(e) => {
        if (e.target === e.currentTarget) {
          closeAndReturnFocus()
        }
      }}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className={cn(
          'flex max-h-[min(90vh,36rem)] w-full max-w-lg flex-col gap-3 overflow-y-auto',
          'rounded border border-[#52575d] bg-[#40454a] p-4 shadow-lg',
          'focus:outline-none'
        )}
      >
        <div className="flex items-start justify-between gap-2">
          <h2 id={titleId} className="text-sm font-medium text-slate-200">
            {title}
          </h2>
          <button
            ref={closeButtonRef}
            type="button"
            onClick={closeAndReturnFocus}
            className="rounded px-2 py-1 text-xs text-slate-400 hover:bg-white/10 hover:text-slate-200"
          >
            Close
          </button>
        </div>
        {children}
      </div>
    </div>
  )
}
