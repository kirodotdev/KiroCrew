/**
 * Keeps the desktop shell's relay Crew panes in step with the tab bar: the
 * active pane covers <main> at its rect and hides under a local menu or dialog,
 * every other open pane stays loaded but hidden, past the warm cap the least
 * recent hidden one closes, and a pane main closes drops its tab, so every tab
 * has an open pane. A closed pane's Crew stays in the switcher's Remote Crews
 * list, where a click opens it again. The shell creates every pane hidden, so
 * this is the only place one is shown. Mounted while the shell has the pane
 * calls (lib/relayCrewPanes.ts). While a pane is in front, the local top bar
 * takes that Crew's dark or light mode, unsaved (hooks/themeModeOverride.ts),
 * and, once the shell has confirmed that the pane's page drew a header of its
 * own, keeps to its tab strip (`relayHeaderInFront`, shell/topbar/shellHeader.tsx).
 * From the click until the Crew's page has loaded (the shell keeps the pane
 * hidden until then), <main> shows the Crew's name and "Connecting…" instead of
 * a blank or black area. While the pane hides under a local menu or dialog,
 * <main> shows the Crew's name the same way, so the window never reads as empty.
 * The Windows and Linux full screen hint is about the window, and the page draws
 * it where the pane would cover it, so while it is up the pane starts below it.
 */
import { useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import RelayConnectingCover from './RelayConnectingCover'
import { forgetRelayInbox } from './notifications/useRemoteInbox'
import RelayPaneUnderOverlayCover from './RelayPaneUnderOverlayCover'
import { useAppDispatch, useAppSelector } from '../store'
import { relayPaneClosed, relayPaneHeader } from '../store/instancesSlice'
import { RELAY_PANE_OVERLAY_SELECTOR, RELAY_PANE_WARM_CAP, relayPaneBridge, relayPaneRect } from '../lib/relayCrewPanes'
import { notificationDndQueryOptions, type NotificationDnd } from '../hooks/useNotificationDnd'
import { setThemeModeOverride } from '../hooks/themeModeOverride'
import { isFullScreenExitHint } from '../utils/agentSwitchFeedback'

const NO_IDS: string[] = []

/** A menu or dialog on screen outside <main>; <main> is hidden under the pane, so its own lists do not count. */
const overlayUp = () =>
  Array.from(document.querySelectorAll(RELAY_PANE_OVERLAY_SELECTOR)).some(el => !el.closest('#main-content'))

export default function RelayCrewPaneHost() {
  const queryClient = useQueryClient()
  const dispatch = useAppDispatch()
  const active = useAppSelector(s => s.instances.relayActive ?? null)
  const live = useAppSelector(s => s.instances.relayLive ?? NO_IDS)
  const opening = useAppSelector(s => {
    const o = s.instances.relayOpening
    return o && o.gen === (s.instances.pickSeq ?? 0) ? o.name : null
  })
  const activeName = useAppSelector(s => s.instances.relayTabs?.find(t => t.id === s.instances.relayActive)?.name ?? null)
  const hintUp = useAppSelector(s => isFullScreenExitHint(s.chat.agentSwitchNotice))
  // Panes whose page has loaded; the shell shows a pane only after that.
  const [loaded, setLoaded] = useState<Record<string, true>>({})
  // Whether the active pane is hidden under a local menu or dialog right now.
  const [underOverlay, setUnderOverlay] = useState(false)

  // endpointId -> whether its page is dark, from the pane's own theme colour.
  const [dark, setDark] = useState<Record<string, boolean>>({})
  // Every pane plays its sounds on this computer, so each is told this computer's Do Not Disturb.
  const { data: dnd } = useQuery<NotificationDnd>(notificationDndQueryOptions)
  useEffect(() => {
    if (dnd) for (const id of live) void relayPaneBridge()?.setPaneDnd?.(id, dnd.until, dnd.manual)
  }, [live, dnd])
  useEffect(() => relayPaneBridge()?.onPaneEvent(e => {
    if (e.type === 'closed') { dispatch(relayPaneClosed(e.endpointId)); forgetRelayInbox(queryClient, e.endpointId) }
    // Layout only, and only `true` counts: the page is another Crew's, so what it says
    // may hide this bar's own controls above its own pane and nothing more.
    if (e.type === 'header') dispatch(relayPaneHeader({ id: e.endpointId, drawn: e.header === true }))
    if (e.type === 'loaded') setLoaded(prev => ({ ...prev, [e.endpointId]: true }))
    if (e.type === 'closed') setLoaded(({ [e.endpointId]: _gone, ...rest }) => rest)
    if (e.type === 'theme' || e.type === 'closed') {
      setDark(prev => {
        const { [e.endpointId]: _old, ...rest } = prev
        return e.type === 'theme' && typeof e.dark === 'boolean' ? { ...rest, [e.endpointId]: e.dark } : rest
      })
    }
  }), [dispatch, queryClient])

  // Only a shell that sends `loaded` keeps a pane hidden until then; with an older one
  // the pane shows at once, and a cover waiting for the event would never go.
  const waitsForLoad = relayPaneBridge()?.paneLoadEvents === true
  // Before its page has drawn, a pane's theme colour is the boot page's, not the Crew's.
  const activeDark = active && (!waitsForLoad || loaded[active]) ? dark[active] : undefined
  useEffect(() => {
    setThemeModeOverride(activeDark === undefined ? null : activeDark ? 'dark' : 'light')
    return () => setThemeModeOverride(null)
  }, [activeDark])

  useEffect(() => {
    const bridge = relayPaneBridge()
    if (!bridge) return
    for (const id of live) if (id !== active) void bridge.setPaneInactive(id, true)
    // Its tab goes with it on the `closed` event; a second close of a closing pane does nothing.
    const victim = live.length > RELAY_PANE_WARM_CAP ? live.filter(id => id !== active).pop() : undefined
    if (victim) void bridge.closePane(victim)
    if (!active) return
    const report = () => {
      const at = relayPaneRect(hintUp ? document.querySelector<HTMLElement>('[data-testid="agent-switch-notice"]') : null)
      if (at) void bridge.setPaneBounds(active, ...at)
    }
    // Where it goes before it shows.
    report()
    void bridge.setPaneInactive(active, false)
    let last: boolean | null = null
    const check = () => {
      const up = overlayUp()
      if (up === last) return
      last = up
      setUnderOverlay(up)
      void bridge.setPaneOverlay(active, up)
    }
    check()
    const main = document.getElementById('main-content')
    const ro = new ResizeObserver(report)
    if (main) ro.observe(main)
    window.addEventListener('resize', report)
    const mo = new MutationObserver(check)
    mo.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['role', 'data-native-overlay', 'data-relay-pane-overlay'] })
    return () => {
      ro.disconnect()
      window.removeEventListener('resize', report)
      mo.disconnect()
      setUnderOverlay(false)
    }
  }, [active, live, hintUp])

  const connecting = opening ?? (active && waitsForLoad && !loaded[active] ? activeName : null)
  if (connecting !== null) return <RelayConnectingCover name={connecting} />
  return active && underOverlay && activeName !== null ? <RelayPaneUnderOverlayCover name={activeName} /> : null
}
