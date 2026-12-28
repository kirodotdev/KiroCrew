import type { ReactNode } from 'react'
import { confirmText } from './words'
import { useReading } from './useReading'

/** Turns the approve button destructive when the reading says the command cannot
 *  be undone. The button owns the style; this marker is what it selects on. */
export const CONFIRM_DANGER_CLASS =
  'has-[[data-loss]]:!bg-danger has-[[data-loss]]:!border-danger has-[[data-loss]]:!text-white'

function Named({ id, children }: { id: string; children: ReactNode }) {
  const text = confirmText(useReading(id))
  return text ? <span data-loss="" data-testid="approval-confirm-named">{text}</span> : <>{children}</>
}

/** The approve button's words: what will be lost, else *children*. */
export function ConfirmLabel({ id, children }: { id?: string; children: ReactNode }) {
  return id ? <Named id={id}>{children}</Named> : <>{children}</>
}
