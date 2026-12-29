import { useState } from 'react'

/**
 * The first index of the page the DRAWN rows begin at.
 *
 * The rows on screen draw a deferred snapshot of the list, which trails the
 * list while a landed page waits to render. The newest prompt above the rows
 * (`usePromptAbove`) is looked up by their first index, so the lookup has to
 * name the page the drawn rows begin at, not the one the list already begins
 * at: with the live index the lookup answers for rows that are not drawn yet,
 * finds no prompt above them, and the pinned card goes empty until they draw.
 * While the rows trail the list this returns the index of the last settled
 * render, in the same chat; otherwise it returns `pageStart`.
 */
export function useDrawnPageStart(slot: string | null | undefined, pageStart: number | null, rowsTrailList: boolean): number | null {
  const [settled, setSettled] = useState({ slot, pageStart })
  if (!rowsTrailList && (settled.slot !== slot || settled.pageStart !== pageStart)) setSettled({ slot, pageStart })
  return rowsTrailList && settled.slot === slot ? settled.pageStart : pageStart
}
