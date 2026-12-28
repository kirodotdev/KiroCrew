import type { ReactNode } from 'react'
import { confirmText } from './words'
import { useReading } from './useReading'

/** Turns the approve button destructive when the reading says the command cannot
 *  be undone. The button owns the style; this marker is what it selects on. */
export const CONFIRM_DANGER_CLASS =
  'has-[[data-loss]]:!bg-danger has-[[data-loss]]:!border-danger has-[[data-loss]]:!text-white'

function Named({ id, scoped, children }: { id: string; scoped?: boolean; children: ReactNode }) {
  const text = confirmText(useReading(id))
  if (!text) return <>{children}</>
  // A button that grants more than this one call keeps saying so.
  return scoped
    ? <span data-loss="">{children}</span>
    : <span data-loss="" data-testid="approval-confirm-named">{text}</span>
}

/** The approve button's words: what will be lost, else *children*. A *scoped* button
 *  (one that also allows later calls) keeps *children*. */
export function ConfirmLabel({ id, scoped, children }: { id?: string; scoped?: boolean; children: ReactNode }) {
  return id ? <Named id={id} scoped={scoped}>{children}</Named> : <>{children}</>
}
