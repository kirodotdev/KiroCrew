/** A part of the sidebar that is drawn again only when something it shows changed.
 *
 *  The sidebar body renders on every slots frame, because its lists come from the
 *  whole session list, and a frame is about one session. A part that draws a fixed
 *  set of values (a folder's header row with its two menus) costs more than working
 *  those values out, so the body works them out and this boundary compares them. */
import { memo, type ReactNode } from 'react'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'

interface SteadyPartProps {
  /** Every value *draw* draws with, always the same number in the same order. */
  reads: readonly unknown[]
  /** The body's own closure. A part that is not drawn again keeps the handlers of its
   *  last draw, so a handler may call only functions that never change or that forward
   *  to the latest one (`useStableCallbackProps`). */
  draw: () => ReactNode
}

export const SteadyPart = memo(function SteadyPart({ draw }: SteadyPartProps) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  return <>{draw()}</>
}, (a, b) => a.reads.every((value, i) => Object.is(value, b.reads[i])))
