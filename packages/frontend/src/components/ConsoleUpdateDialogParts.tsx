import type { ReactNode } from 'react'

const actionClassName =
  'rounded border border-[#52575d] bg-[#52575d] px-3 py-1.5 font-medium text-slate-200 hover:bg-[#5e6369]'

export function ActionButton({ onClick, children }: { onClick: () => void; children: ReactNode }) {
  return (
    <button type="button" onClick={onClick} className={actionClassName}>
      {children}
    </button>
  )
}

export function ReleasePageLink({ url, children }: { url: string; children: ReactNode }) {
  return (
    <a href={url} target="_blank" rel="noopener noreferrer" className={actionClassName}>
      {children}
    </a>
  )
}

export function FailedCheck({
  onTryAgain,
  children,
}: {
  onTryAgain: () => void
  children: ReactNode
}) {
  return (
    <>
      <p>{children}</p>
      <ActionButton onClick={onTryAgain}>Try again</ActionButton>
    </>
  )
}

/** For a request that this computer's own server refused or did not answer. */
export function RequestFailedText() {
  return (
    <>
      Planets Console did not complete the request. If the app is no longer running, open it again.
    </>
  )
}
