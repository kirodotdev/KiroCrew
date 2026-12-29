import type { ReactNode } from 'react'
import { confirmText } from './words'
import { useReading } from './useReading'

/** Turns the approve button destructive when the reading says the command cannot
 *  be undone. The button owns the style; this marker is what it selects on. */
export const CONFIRM_DANGER_CLASS = 'approval-confirm'

function Named({ id, scoped, clip, children }: { id: string; scoped?: boolean; clip?: boolean; children: ReactNode }) {
  const text = confirmText(useReading(id))
  if (!text) return <>{children}</>
  // A button that also allows later calls, or one beside the irreversible
  // warning, keeps its words alone.
  if (scoped) return <span data-loss="">{children}</span>
  const words = <span data-loss="" data-testid="approval-confirm-named">{children} · {text}</span>
  if (!clip) return words
  // One line: where the loss does not fit, it wraps out of view and the button
  // keeps its own words; the reading above the button still names the loss.
  return (
    <span data-loss="" data-testid="approval-confirm-named" className="inline-flex h-[1lh] min-w-0 max-w-full flex-wrap justify-center overflow-hidden">
      <span className="whitespace-nowrap">{children}</span>
      <span className="whitespace-pre"> · {text}</span>
    </span>
  )
}

/** The approve button's words: *children*, then what will be lost. A *scoped* button
 *  keeps *children* alone: one that also allows later calls, or one beside the
 *  irreversible warning, which names it. *clip* is for a button under the drawn
 *  reading, whose red lines name the loss too; elsewhere the words wrap. */
export function ConfirmLabel({ id, scoped, clip, children }: { id?: string; scoped?: boolean; clip?: boolean; children: ReactNode }) {
  return id ? <Named id={id} scoped={scoped} clip={clip}>{children}</Named> : <>{children}</>
}
