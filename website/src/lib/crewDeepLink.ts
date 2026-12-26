/**
 * Crew deep links (`kirocrew://chat?crew=<crew id>&sid=<key>`), the dashboard
 * half; the behaviour is specified in docs/system-specs/modules/instances.md,
 * "Crew deep link".
 *
 *  - Hub: `useCrewDeepLink` handles the route the desktop resolver hands over
 *    the native navigate channel (pane switch, connect rule), and
 *    `useDeliverPendingPaneSlot` posts the held key to the crew's pane, or the
 *    bot a Bots page row for that crew names (#41490).
 *    `useCrewAddressLink` reads the same route off the dashboard's own address,
 *    and only opens the crew window.
 *  - Pane: `usePaneOpenSlot` opens a posted key the way a local session link does,
 *    and a posted bot on its own page.
 */
import { useCallback, useEffect, useRef } from 'react'
import { matchPath, useLocation, useNavigate } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import { api, type InstanceView } from '../api/client'
import { useAppDispatch, useAppSelector, useAppStore } from '../store'
import { localCovered, setActiveId, setPendingPaneSlot, type WarmConn } from '../store/instancesSlice'
import { setAgentSwitchNotice, switchSlot } from '../store/chatSlice'
import { i18nT } from '../i18n/t'
import { useSelectInstance } from '../hooks/useSelectInstance'
import { autoConnectEnabled } from '../hooks/useAutoConnectInstances'
import { noteCrewOpened, sshCrewKey } from './crewWarmSet'
import { connectInstanceInto } from './connectInstance'
import { isEmbeddedPane } from './embedded'
import { paneOriginFor } from './paneCache'
import { rememberPaneSlot } from './paneLastSlot'
import { rememberActivePane } from './activePaneMemory'
import { hasDashboardPane } from '../utils/remoteCrew'
import { applyNavIntentInMain } from '../utils/navIntent'
import { appPathname } from './basePath'
import { crewWindowCalls, openCrewWindow } from '../pages/chat/crew-window/crewWindowStore'

/** Hub -> pane: open this session. Carries only the key. */
export const PANE_OPEN_SLOT_TYPE = 'mc-open-slot'

/** Hub -> pane: open this bot's page. Carries only its name. A pane on an older
 *  build has no listener for it, so it stays on the page the switch showed. */
export const PANE_OPEN_MEMBER_TYPE = 'mc-open-member'

/** A bot name as the hub's crew read carries it: free text (`Review & QA`), at
 *  most the 128 characters that read keeps. */
function isPaneMemberName(v: unknown): v is string {
  return typeof v === 'string' && v.length > 0 && v.length <= 128
}

/** The resolver's crew-link key rule (`CREW_SLOT_KEY_RE` in deep-link.js). */
export function isCrewLinkKey(v: unknown): v is string {
  return typeof v === 'string' && /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(v)
}

export type CrewDeepLink = { kind: 'error' } | { kind: 'open'; crewId: string; key: string }

/** Read a crew link off a native navigate path, or null when it is not one. */
export function parseCrewDeepLink(path: string): CrewDeepLink | null {
  let url: URL
  try {
    url = new URL(path, 'http://dashboard.invalid')
  } catch {
    return null
  }
  if (url.pathname !== '/chat') return null
  const params = url.searchParams
  if (params.get('crewError') === '1') return { kind: 'error' }
  if (!params.has('crew')) return null
  const crewId = params.get('crew') || ''
  const key = params.get('crewSid')
  if (!crewId || !isCrewLinkKey(key)) return { kind: 'error' }
  return { kind: 'open', crewId, key }
}

type Nav = { navigate: (path: string) => void; mayLeave: () => boolean }

const NO_INSTANCES: InstanceView[] = []

/**
 * Hub side. Returns the native-navigate handler: true when `path` was a crew
 * link (handled here, refused or not), false to let the caller route it.
 */
export function useCrewDeepLink(): (path: string) => boolean {
  const dispatch = useAppDispatch()
  const store = useAppStore()
  const queryClient = useQueryClient()
  // The link always hands the select the row it just read, so no cached list.
  const { selectInstance } = useSelectInstance(NO_INSTANCES)
  // Read after an await, so it must be the latest render's.
  const selectRef = useRef(selectInstance)
  selectRef.current = selectInstance
  // The newest native link wins: a crew link still awaiting its crew list gives
  // up when any later link arrives, or when the user switched panes meanwhile.
  const seq = useRef(0)

  return useCallback((path: string) => {
    const mine = ++seq.current
    const link = parseCrewDeepLink(path)
    if (!link) return false
    // A newer crew link drops a key an older one still holds for a pane not ready yet.
    if (store.getState().instances?.pendingPaneSlot) dispatch(setPendingPaneSlot(null))
    const activeAtArrival = store.getState().instances?.activeId ?? null
    // Latched: a switch away and back to the arrival pane still gives up.
    let moved = false
    const superseded = () => mine !== seq.current || moved || (store.getState().instances?.activeId ?? null) !== activeAtArrival
    // The shell's error banner, drawn over every local page: the link moves
    // nothing but the local crew forward (where the banner is drawn).
    const refuse = (message: string) => {
      if (superseded()) return
      if (localCovered(store.getState())) dispatch(setActiveId(null))
      dispatch(setAgentSwitchNotice({ message, error: true }))
    }
    // A reload restores its remembered pane on the first crew list; a link that
    // arrives first, even a malformed one, is the pick that restore yields to
    // (InstancesViewport), so its error is not hidden behind the restored crew.
    if (activeAtArrival === null) rememberActivePane(null)
    if (link.kind === 'error') {
      refuse(i18nT('store.chatSlice.crew_link_malformed'))
      return true
    }
    const unsubscribe = store.subscribe(() => {
      if ((store.getState().instances?.activeId ?? null) !== activeAtArrival) moved = true
    })
    void (async () => {
      let instances: InstanceView[]
      try {
        // A fresh read under its own key: the cached ['instances'] can still say
        // `connected` for a tunnel that died while the window was hidden, and
        // the window raise's ['instances'] invalidations would cancel a read
        // in flight there. Keeps the shared retry policy.
        instances = (await queryClient.fetchQuery({
          queryKey: ['crew-deep-link', mine], queryFn: () => api.listInstances(), staleTime: 0, gcTime: 0,
        })).instances
      } catch {
        refuse(i18nT('store.chatSlice.crew_link_load_failed'))
        return
      }
      const inst = instances.find(i => i.id === link.crewId)
      if (!inst) {
        refuse(i18nT('store.chatSlice.crew_link_unknown'))
        return
      }
      if (inst.disabled) {
        refuse(i18nT('store.chatSlice.crew_link_off'))
        return
      }
      if (!hasDashboardPane(inst)) {
        refuse(i18nT('store.chatSlice.crew_link_no_dashboard'))
        return
      }
      if (superseded()) return
      const autoConnect = autoConnectEnabled()
      if (!autoConnect) {
        // Recorded as opened only once admitted and still the current link, before its warm entry
        // exists, so the warm set keeps that entry and a refused or superseded link moves nothing.
        const beforeWarm = () => { if (!superseded()) noteCrewOpened(sshCrewKey(inst.id)) }
        const st = await connectInstanceInto(dispatch, inst.id, 'link', { onlyIfConnected: true, beforeWarm }).catch(() => null)
        if (st?.state !== 'connected' || !st.local_port || !st.token) {
          refuse(i18nT('store.chatSlice.crew_link_not_connected'))
          return
        }
      }
      if (superseded()) return
      const w = store.getState().instances.warm[inst.id]
      let reloads = false
      if (autoConnect) reloads = selectRef.current(inst.id, inst)
      else dispatch(setActiveId(inst.id))
      // A pane the select is (re)loading picks the chat up from its last-chat
      // hint (the src is built once the connect answers), which is how a remote
      // crew on an older build still opens it. A live pane gets only the
      // message, so its own hint stays its own.
      if (reloads) rememberPaneSlot(inst.id, link.key)
      // A pane whose tunnel dropped still reads ready for its old token; the
      // reconnect mints a new one and reloads it, so wait for that.
      const staleToken = reloads && w ? w.token : undefined
      dispatch(setPendingPaneSlot({ id: inst.id, key: link.key, staleToken }))
    })().finally(unsubscribe)
    return true
  }, [dispatch, store, queryClient])
}

/** The query params of a crew link route. */
export const CREW_LINK_PARAMS = ['crew', 'crewSid', 'crewError']

/**
 * Drop from `next` each crew link param the live address no longer carries.
 * A URL writer that copies the router's search can still see a route
 * `useCrewAddressLink` took off the address: the router commits a navigation
 * in a transition, so a render in between reads the entry before the replace,
 * and writing that back would put the spent route on the address again.
 */
export function withoutSpentCrewLink(next: URLSearchParams): URLSearchParams {
  const live = new URLSearchParams(window.location.search)
  CREW_LINK_PARAMS.forEach(p => { if (!live.has(p)) next.delete(p) })
  return next
}

/**
 * Hub side, the dashboard's own address: `/chat?crew=<crew id>&crewSid=<key>`
 * (the route the desktop resolver builds) opens that session in the crew window
 * over the local chat page. Unlike the native link it never switches to the
 * crew's pane and never connects, because any web page can open a dashboard
 * address: a crew that is not connected opens the window not connected.
 */
export function useCrewAddressLink() {
  const location = useLocation()
  const navigate = useNavigate()
  const dispatch = useAppDispatch()
  const store = useAppStore()
  const queryClient = useQueryClient()
  // Bumped only for a link, so the re-run its own replace causes keeps it.
  const seq = useRef(0)
  useEffect(() => {
    // The LIVE address, not this render's: the chat page's URL writer, which
    // copies every other param, may have replaced the entry since the render.
    const live = new URL(window.location.href)
    const path = appPathname(live.pathname)
    if (isEmbeddedPane() || !matchPath('/chat/:slug?', path)) return
    const link = parseCrewDeepLink('/chat' + live.search)
    if (!link) return
    const mine = ++seq.current
    CREW_LINK_PARAMS.forEach(p => live.searchParams.delete(p))
    navigate(path + live.search + live.hash, { replace: true })
    // The window shows over the local chat page, so the link wins over a
    // remembered crew pane, as the native link does.
    if ((store.getState().instances?.activeId ?? null) === null) rememberActivePane(null)
    if (localCovered(store.getState())) dispatch(setActiveId(null))
    // A read that answers after the user moved gives up: a newer address link, a
    // window opened or closed (a sidebar pick closes one), a crew pane forward, another page.
    const calls = crewWindowCalls()
    const superseded = () => mine !== seq.current || crewWindowCalls() !== calls
      || localCovered(store.getState()) || !matchPath('/chat/:slug?', appPathname(window.location.pathname))
    const refuse = (message: string) => dispatch(setAgentSwitchNotice({ message, error: true }))
    if (link.kind === 'error') {
      refuse(i18nT('store.chatSlice.crew_link_malformed'))
      return
    }
    void queryClient.ensureQueryData({ queryKey: ['instances'], queryFn: () => api.listInstances() }).then(
      ({ instances }) => {
        if (superseded()) return
        const inst = instances.find(i => i.id === link.crewId)
        if (!inst) refuse(i18nT('store.chatSlice.crew_link_unknown'))
        else if (inst.disabled) refuse(i18nT('store.chatSlice.crew_link_off'))
        else if (!hasDashboardPane(inst)) refuse(i18nT('store.chatSlice.crew_link_no_dashboard'))
        else openCrewWindow({ instanceId: inst.id, key: link.key })
      },
      () => { if (!superseded()) refuse(i18nT('store.chatSlice.crew_link_load_failed')) },
    )
  }, [location.key, location.pathname, location.search, navigate, dispatch, store, queryClient])
}

/** Hub side: post the held key or bot once its crew's pane is ready for a src loaded after the switch. */
export function useDeliverPendingPaneSlot(
  frames: { current: Map<string, HTMLIFrameElement> },
  warm: Record<string, WarmConn>,
  ready: Record<string, boolean>,
) {
  const dispatch = useAppDispatch()
  const pending = useAppSelector(s => s.instances.pendingPaneSlot)
  useEffect(() => {
    if (!pending || !ready[pending.id]) return
    const w = warm[pending.id]
    const target = frames.current.get(pending.id)?.contentWindow
    if (!w || w.token === pending.staleToken || !target) return
    try {
      const message = pending.member !== undefined
        ? { type: PANE_OPEN_MEMBER_TYPE, v: 1, name: pending.member }
        : { type: PANE_OPEN_SLOT_TYPE, v: 1, key: pending.key }
      // The pane's exact loopback origin, never '*', like the host model. A
      // relayed pane is an opaque origin with no tuple origin to name, so it is
      // posted '*' -- to this one frame's own window, never a broadcast.
      target.postMessage(message, w.relayCapability ? '*' : paneOriginFor(w.port))
    } catch {
      return // frame mid-navigation: its next ready retries
    }
    dispatch(setPendingPaneSlot(null))
  }, [pending, ready, warm, frames, dispatch])
}

/** Pane side: open a key or a bot's page the hub posted, from whatever page is on screen. */
export function usePaneOpenSlot(nav: Nav) {
  const dispatch = useAppDispatch()
  const navRef = useRef(nav)
  navRef.current = nav
  useEffect(() => {
    if (!isEmbeddedPane()) return
    const onMessage = (e: MessageEvent) => {
      // Only our direct parent; its CSP-pinned origin is the hub.
      if (e.source !== window.parent) return
      const d = e.data as { type?: unknown; v?: unknown; key?: unknown; name?: unknown } | null
      if (d?.v !== 1) return
      const deps = {
        navigate: navRef.current.navigate,
        switchSlot: (key: string) => { dispatch(switchSlot({ key, announceOnMissing: true, pick: true })) },
        mayLeave: navRef.current.mayLeave,
      }
      if (d.type === PANE_OPEN_MEMBER_TYPE && isPaneMemberName(d.name)) {
        applyNavIntentInMain({ path: '/members', search: `?member=${encodeURIComponent(d.name)}` }, deps)
        return
      }
      if (d.type !== PANE_OPEN_SLOT_TYPE || !isCrewLinkKey(d.key)) return
      applyNavIntentInMain({ path: '/chat', slotKey: d.key }, deps)
    }
    window.addEventListener('message', onMessage)
    return () => window.removeEventListener('message', onMessage)
  }, [dispatch])
}
