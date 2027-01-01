import type { RefObject } from 'react'
import { getAppVersionDisplayString } from '../lib/appVersion'
import { ModalFrame } from './ModalFrame'

type AboutModalProps = {
  onClose: () => void
  returnFocusRef: RefObject<HTMLElement | null>
}

export function AboutModal({ onClose, returnFocusRef }: AboutModalProps) {
  return (
    <ModalFrame title="About" onClose={onClose} returnFocusRef={returnFocusRef}>
      <div className="flex flex-col gap-3 text-xs text-slate-300">
        <div>
          <p className="text-sm font-medium text-slate-200">Planets Console</p>
          <p className="mt-1 text-slate-400">
            <span className="text-slate-400">Author:</span>{' '}
            <span className="text-slate-200">Steve Draper</span>
          </p>
          <p className="mt-1 text-slate-400">
            <span className="text-slate-400">Version:</span>{' '}
            <span className="tabular-nums text-slate-200">{getAppVersionDisplayString()}</span>
          </p>
        </div>
        <div>
          <h3 className="text-xs font-medium text-slate-200">Inspired by</h3>
          <ul className="mt-1 list-disc pl-5 text-slate-300">
            <li>Psydev&apos;s many spreadsheets</li>
            <li>McNimble&apos;s many useful plugins</li>
          </ul>
        </div>
        <div>
          <h3 className="text-xs font-medium text-slate-200">Acknowledgments and Thanks</h3>
          <ul className="mt-1 list-disc pl-5 text-slate-300">
            <li>McNimble</li>
            <li>Stefan Reuther</li>
            <li>Psydev</li>
            <li>KJN</li>
          </ul>
        </div>
      </div>
    </ModalFrame>
  )
}
