/**
 * Relay Crews as tabs in this window: the desktop shell shows the Crew as a
 * native pane over <main>, under the local top bar, instead of in a window of
 * its own. Only the endpoint ID, the pane's rect, on/off flags and the bell's own
 * requests (`inbox`: what waits on the person there, and their answers) cross the
 * bridge; the Crew's own page has no preload and sends nothing. The shell reads
 * two things from it, each narrowed in main to a fixed value: its dark or light
 * mode, and whether it drew its own header. A shell without the pane calls
 * still opens a window.
 *
 * The shell creates every pane hidden; only RelayCrewPaneHost shows the active
 * one, so what fills <main> is decided here, in the instances slice, alone.
 */
import { useCallback } from 'react'
import { useAppDispatch, useAppSelector, type AppDispatch, type RootState } from '../store'
import { relayOpenEnded, relayOpenStarted, relayPaneOpened, type RelayTab } from '../store/instancesSlice'
import { OVERLAY_SELECTOR } from '../hooks/useNativeBrowser'
import { noteCrewOpened, relayCrewKey } from './crewWarmSet'

/** The most relay panes kept loaded, whatever the warm-set cap; the least recent hidden one closes past it.
 *  Which ones stay is the shared warm set's call (hooks/useCrewWarmKeeper.ts), so this bounds only an
 *  explicit `instances.warm_set_cap` above it. */
export const RELAY_PANE_WARM_CAP = 10
/** What every pane open tells the shell: this dashboard's top bar keeps to its tab strip above
 *  a pane whose page drew its own header (`relayHeaderInFront`), so the page may draw one. */
export const PANE_OWN_HEADER = true
/** The Preview panel's overlays, plus menus and lists (the switcher's own menu drops over the pane) and the relay-only marker on the notification sheet, banner cards and update overlay. */
export const RELAY_PANE_OVERLAY_SELECTOR = [OVERLAY_SELECTOR, '[role="menu"],[role="listbox"],[data-relay-pane-overlay]'].join(',')

type Rect = { x: number; y: number; width: number; height: number }
type Viewport = { width: number; height: number }
/** `window`: the Crew is shown in another window (its own, or the main window when another
 *  dashboard window asked), which came forward instead; no pane exists in this one. */
type OpenResult = { ok: boolean; error?: string; window?: boolean }
/** `dark` comes with a `theme` event: whether the Crew's page is dark, or null when unknown.
 *  `header` comes with a `header` event: `true` only when the shell read, from that pane's
 *  page, that it drew its own header; anything else means it did not. It is the one other
 *  value read from the page, a strict boolean, and all it may decide is whether the local
 *  top bar keeps to its tab strip above that pane (`relayHeaderInFront`). */
export type RelayPaneEvent = { type: string; endpointId: string; index: number; dark?: boolean | null; header?: boolean }
export type RelayPaneBridge = {
  /** `ownHeader` (PANE_OWN_HEADER): this dashboard gives up its own bar's controls above a pane
   *  whose page drew a header, so the shell may ask that page to draw one. A shell from before
   *  it ignores the argument, and a dashboard from before it never sends it. */
  openPane: (endpointId: string, rect: Rect, viewport: Viewport, ownHeader?: boolean) => Promise<OpenResult>
  setPaneBounds: (endpointId: string, rect: Rect, viewport: Viewport) => Promise<unknown>
  setPaneOverlay: (endpointId: string, active: boolean) => Promise<unknown>
  setPaneInactive: (endpointId: string, inactive: boolean) => Promise<unknown>
  closePane: (endpointId: string) => Promise<unknown>
  /** Load a pane hidden for the warm set; the main window's dashboard only, and never for a Crew
   *  open anywhere (ALREADY_OPEN). Absent from an older shell. */
  prewarmPane?: (endpointId: string, rect: Rect, viewport: Viewport, ownHeader?: boolean) => Promise<OpenResult>
  onPaneEvent: (cb: (event: RelayPaneEvent) => void) => () => void
  /** One request of the bell to an open pane's Crew, from the shell's closed list of routes
   *  (electron/relay-crew-inbox.js). `windowFocused`: whether this window is the one in use,
   *  also while a pane in it has the focus. Absent from an older shell. */
  inbox?: (endpointId: string, method: string, path: string, body?: object) => Promise<{ status: number; body: unknown; windowFocused?: boolean }>
  /** This gateway's Do Not Disturb, for the sounds an open pane's page plays. Absent from an older shell. */
  setPaneDnd?: (endpointId: string, until: number | null, manual: boolean) => Promise<unknown>
  /** The shell keeps a new pane hidden until its page loads and says so with a `loaded` event. */
  paneLoadEvents?: boolean
}

/** The pane half of the desktop bridge, or null when the shell has none (a browser, the PWA, an older shell). */
export function relayPaneBridge(): RelayPaneBridge | null {
  const b = (window as { relayCrewAPI?: Partial<RelayPaneBridge> }).relayCrewAPI
  return typeof b?.openPane === 'function' && typeof b.onPaneEvent === 'function' ? (b as RelayPaneBridge) : null
}

/** Where the pane goes, in CSS px with this page's viewport: <main>'s rect, widened
 *  over the local nav rail's column when one sits to its left, because the remote
 *  Crew draws its own rail (one rail on screen, as with an SSH Crew). With `below`
 *  (a banner that must stay on screen), the pane's top drops under it, with the same
 *  gap under the banner as above it. Null while <main> has no size. */
export function relayPaneRect(below?: HTMLElement | null): [Rect, Viewport] | null {
  const r = document.getElementById('main-content')?.getBoundingClientRect()
  if (!r?.width || !r.height) return null
  const rail = document.querySelector<HTMLElement>('nav.focus-chrome-rail')
  const rr = rail?.getBoundingClientRect()
  const x = rail && rr && rr.width > 0 && rr.right <= r.x
    ? Math.max(0, rr.x - (parseFloat(getComputedStyle(rail).marginLeft) || 0))
    : r.x
  // Layout offsets, not its rect, so the banner's entrance animation does not move the pane.
  const y = below ? Math.max(r.y, below.offsetTop + below.offsetHeight + (below.offsetTop - r.y)) : r.y
  return [{ x, y, width: r.x + r.width - x, height: r.y + r.height - y }, { width: window.innerWidth, height: window.innerHeight }]
}

/** Open (or bring forward) a relay Crew's pane and make its tab the active one, unless a newer
 *  choice was made while it waited: then it stays a hidden tab. Until the answer only a
 *  connecting cover shows over <main>, so a refusal leaves whatever is in front (an SSH Crew
 *  included). Never throws. */
export async function openRelayPane(bridge: RelayPaneBridge, tab: RelayTab, dispatch: AppDispatch): Promise<OpenResult> {
  // The window shows this Crew as connecting until the answer (RelayCrewPaneHost).
  dispatch(relayOpenStarted(tab))
  const gen = dispatch((_d, getState: () => RootState) => getState().instances.pickSeq ?? 0)
  // <main> has no size while an SSH Crew covers it. The pane starts hidden and the host reports
  // <main>'s real rect when it shows it, so the window's own rect only has to be a valid one.
  const viewport = { width: window.innerWidth, height: window.innerHeight }
  const at = relayPaneRect() ?? [{ x: 0, y: 0, ...viewport }, viewport]
  let res: OpenResult = { ok: false, error: 'UNAVAILABLE' }
  try {
    res = await bridge.openPane(tab.id, ...at, PANE_OWN_HEADER)
  } catch { /* stays UNAVAILABLE */ }
  if (res.ok && !res.window) {
    // A click's open counts for the warm set even when answered after another pick, and it is
    // recorded before the tab exists, so nothing can drop the tab first. A prewarm never comes here.
    noteCrewOpened(relayCrewKey(tab.id))
    dispatch(relayPaneOpened({ ...tab, gen }))
  } else dispatch(relayOpenEnded(gen))
  return res
}

/** Calls `cb` with each relay Crew another dashboard window handed to this one. Only the main
 *  window's dashboard is handed any, and only while it listens, so a reloading one makes the
 *  other window's open fail visibly instead of being lost. Answers the unsubscribe. */
export function relayOpenRequests(cb: (endpointId: string) => void): () => void {
  const b = (window as { relayCrewAPI?: { onOpenRequest?: (cb: (endpointId: string) => void) => () => void } }).relayCrewAPI
  return typeof b?.onOpenRequest === 'function' ? b.onOpenRequest(cb) : () => {}
}

const NO_TABS: RelayTab[] = []

/** The relay tabs, and picking or closing one. Every tab has an open pane: picking
 *  one brings it forward, and closing one closes its pane, whose `closed` event drops the tab. */
export function useRelayTabs(): { tabs: RelayTab[]; select: (id: string) => void; close: (id: string) => void } {
  const dispatch = useAppDispatch()
  const tabs = useAppSelector(s => s.instances?.relayTabs ?? NO_TABS)
  const select = useCallback((id: string) => {
    const tab = tabs.find(t => t.id === id)
    if (tab) dispatch(relayPaneOpened(tab))
  }, [dispatch, tabs])
  const close = useCallback((id: string) => { void relayPaneBridge()?.closePane(id) }, [])
  return { tabs, select, close }
}
