/** Ask the conductor Board panel to show its Workers list instead of Status.
 *  The panel keeps that choice in its own state, so a caller outside it (the
 *  status line under a conductor's reply) leaves the request here: a panel
 *  already on screen hears it as an event, and one that mounts later takes it
 *  as its first view. */
import { useCallback, useState } from 'react'
import { safeGetSessionItem, safeSetSessionItem } from '../../../utils/safeStorage'
import { registerModuleStateReset } from '../../../lib/moduleStateReset'

export type CrewPanelView = 'status' | 'list'

export const CREW_PANEL_VIEW_EVENT = 'mc-crew-panel-view'

const pending = new Map<string, CrewPanelView>()
/** Test seam: no view requested, as at load. */
function __resetCrewPanelRequestsForTests(): void {
  pending.clear()
}
registerModuleStateReset(__resetCrewPanelRequestsForTests)

/** Show *root*'s Workers list the next time its Board panel is on screen. */
export function requestCrewPanelList(root: string): void {
  pending.set(root, 'list')
  window.dispatchEvent(new CustomEvent<string>(CREW_PANEL_VIEW_EVENT, { detail: root }))
}

/** The view *root*'s panel was asked to show, once: the request is consumed. */
export function takeCrewPanelView(root: string): CrewPanelView | undefined {
  const view = pending.get(root)
  pending.delete(root)
  return view
}

/** Where a root's chosen view is kept for this browser tab: opening a worker
 *  switches the chat and remounts the Board, and the person keeps their view. */
export const crewPanelViewKey = (root: string) => `mc-crew-panel-view:${root}`

/** The view *root*'s Board shows, Status until the person picks another. */
export function useCrewPanelView(root: string): [CrewPanelView, (view: CrewPanelView) => void] {
  const [chosen, setChosen] = useState(() => ({ root, view: storedView(root) }))
  // A panel handed another root shows that root's view, not the last one's.
  const view = chosen.root === root ? chosen.view : storedView(root)
  const set = useCallback((next: CrewPanelView) => {
    setChosen({ root, view: next })
    // Storage off: the view lives as long as the panel.
    safeSetSessionItem(crewPanelViewKey(root), next)
  }, [root])
  return [view, set]
}

function storedView(root: string): CrewPanelView {
  return safeGetSessionItem(crewPanelViewKey(root)) === 'list' ? 'list' : 'status'
}
