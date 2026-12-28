import type { ReactNode } from 'react'
import { confirmText } from './words'
import { useReading } from './useReading'

/** Turns the approve button destructive when the reading says the command cannot
 *  be undone. The button owns the style; this marker is what it selects on. */
export const CONFIRM_DANGER_CLASS = 'approval-confirm'

function Named({ id, scoped, children }: { id: string; scoped?: boolean; children: ReactNode }) {
  const text = confirmText(useReading(id))
  if (!text) return <>{children}</>
  // A button whose own words matter keeps them: a grant, or a name a warning uses.
  return scoped
    ? <span data-loss="">{children}</span>
    : <span data-loss="" data-testid="approval-confirm-named">{text}</span>
}

/** The approve button's words: what will be lost, else *children*. A *scoped* button
 *  keeps *children*: one that also allows later calls, or one beside the irreversible
 *  warning, which names it. */
export function ConfirmLabel({ id, scoped, children }: { id?: string; scoped?: boolean; children: ReactNode }) {
  return id ? <Named id={id} scoped={scoped}>{children}</Named> : <>{children}</>
}
