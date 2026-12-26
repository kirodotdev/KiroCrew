import { useEffect, useMemo } from 'react'
import {
  PINNED_VIEWS, takePlainPanelShow,
  type usePanelTabs, type ViewKind,
} from '../../hooks/usePanelTabs'
import { pinnedEditionPanelTabs } from '../../hooks/panelTabRegistry'
import { isDefaultPinnedViewOrder, usePinnedViewOrder } from './pinnedViewOrder'
import './pinnedViews.css'

/** Summary, pinned ahead of the permanent block by Pin Summary. A module
 *  constant, so the reconcile effect sees the same array on every render. */
const SUMMARY_FIRST: readonly ViewKind[] = ['summary']
/** a conductor mode chat pins its Crew tab first. */
const CREW_FIRST: readonly ViewKind[] = ['workers']
const CREW_AND_SUMMARY_FIRST: readonly ViewKind[] = ['workers', 'summary']
const NONE_FIRST: readonly ViewKind[] = []

/**
 * The side panel's pinned block: Files / Artifacts / Changes are ALWAYS present
 * — pinned to the front, non-closable, and never in the + menu — whether or not
 * they currently have content. They sit in the order the person dragged them
 * into (`pinnedViewOrder.ts`), Changes / Artifacts / Files until then. Always
 * the WHOLE list, whatever the host withholds: a withdrawal (`hiddenViews`) is
 * a render-time filter over the
 * bucket (see `visibleTabs` in SidePanel), never a deletion from it — the bucket
 * is shared with the chat page, which must find the view again.
 *
 * Pin Summary (`dashboard.side_panel_pin_summary`) puts Summary ahead of the
 * block and lands a PLAIN show of the panel on it: the toggle, a chat switch, a
 * reload. A later automatic discovery open creates or updates its tab without
 * moving focus while that pinned Summary landing remains active. A show where
 * something asked for a tab (a file chip, a sub-agent card, an app render) keeps
 * that tab, and a remount lands nothing (see `takePlainPanelShow`). It needs
 * session summaries ON, read strictly where the + menu reads fail-open: a
 * pinned chip put up on an unknown flag would come down again when the read says
 * off. Until that read answers (a chat whose read is not cached, a reload), the
 * strip keeps the block it has, so a chip a known-on read pinned stays first
 * and not closable instead of dropping behind the block until the read lands.
 * A host that withholds Summary never pins it.
 */
export function usePinnedViews({ tabsCtl, slot, panelHidden, pinSummary, summaryOn, summaryWithheld, crewFirst = false }: {
  tabsCtl: Pick<ReturnType<typeof usePanelTabs>, 'tabs' | 'syncPinned' | 'openView'>
  slot: string
  panelHidden: boolean
  pinSummary: boolean
  /** Session summaries are on for this chat; `undefined` until the read answers. */
  summaryOn: boolean | undefined
  summaryWithheld: boolean
  /** a conductor mode chat (root or crew member): Crew pinned first. */
  crewFirst?: boolean
}): {
  pinnedViews: readonly string[]
  summaryPinned: boolean
  /** Store a drag of the permanent block's chips: the visible ids in their new order. */
  reorderPinned: (visibleNext: readonly string[]) => void
  /** The block is in a dragged order, so Reset tab order has something to undo. */
  pinnedOrderChanged: boolean
} {
  const { tabs, syncPinned, openView } = tabsCtl
  const [order, reorderPinned] = usePinnedViewOrder()
  const pinAllowed = pinSummary && !summaryWithheld
  // Summary ahead of the block is the shape only a reconcile that pinned it
  // leaves, so an unknown flag reads it as "still pinned" and writes nothing.
  // Any member of the block may follow it: the block is in the dragged order.
  const summaryHeld = (tabs[0]?.id === 'summary' && (PINNED_VIEWS as readonly string[]).includes(tabs[1]?.id ?? '')) || (tabs[0]?.id === 'workers' && tabs[1]?.id === 'summary')
  const summaryPinned = pinAllowed && (summaryOn ?? summaryHeld)
  const leading = useMemo<readonly ViewKind[]>(() => (crewFirst ? (summaryPinned ? CREW_AND_SUMMARY_FIRST : CREW_FIRST) : summaryPinned ? SUMMARY_FIRST : NONE_FIRST), [crewFirst, summaryPinned])
  useEffect(() => { syncPinned(order, leading) }, [syncPinned, order, leading])
  const shownSlot = panelHidden || !slot ? null : slot
  // Gated on a known-on flag, not on `summaryPinned`, so the landing is not
  // taken while the flag is still loading on a fresh show.
  const landsOnSummary = pinAllowed && summaryOn === true
  useEffect(() => {
    if (shownSlot && landsOnSummary && takePlainPanelShow(shownSlot)) openView('summary', { automatic: true })
  }, [shownSlot, landsOnSummary, openView])
  // Pinned edition tabs (`registerPanelTabs`) follow the block; `syncPinned` keeps them there.
  const pinnedViews = useMemo<readonly string[]>(
    () => [...leading, ...order, ...pinnedEditionPanelTabs().map(d => d.kind)],
    [leading, order],
  )
  return { pinnedViews, summaryPinned, reorderPinned, pinnedOrderChanged: !isDefaultPinnedViewOrder(order) }
}
