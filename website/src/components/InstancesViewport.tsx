/**
 * InstancesViewport — renders the remote instance panes inside the pane stack
 * below the top instance tab bar (see InstanceTabBar / App.tsx). Each connected
 * instance's dashboard is an absolutely-positioned, full-bleed <iframe>; the
 * active instance is shown and the rest stay warm (mounted, hidden). The whole
 * stack is hidden when the Local tab is active so the native dashboard (a
 * sibling pane) shows through — nothing is unmounted, so switching is instant.
 *
 * Load-bearing rules:
 * - **Hide-not-unmount**: every warm instance's <iframe> stays mounted; only
 *   `display` toggles. Unmounting would reload the remote + re-run the token
 *   handshake and lose scroll/session state. This holds across Local<->remote
 *   switches too (the stack is display:none on Local, not unmounted).
 * - **Warm-set cap** (instances.warm_set_cap): keep at most K warm iframes;
 *   exceeding the cap evicts (unmounts) the least-recently-used non-active
 *   iframe. Eviction does NOT disconnect the tunnel — the tab persists and
 *   re-warms on next click. Tabs are removed only by an explicit disconnect.
 * - **Origin-validated unread relay**: trust postMessage counts only
 *   from a known loopback tunnel origin.
 *
 * For an active instance with no warm iframe (down / reconnecting after a
 * restart) it renders an in-pane error/reconnect panel; otherwise it renders
 * nothing only when nothing is warm.
 *
 * - **Pane readiness**: a warm iframe is only trusted once its
 *   embedded SPA posts `mc-embedded-ready` for the current src. Until then the
 *   active pane shows a loading overlay that carries the tab strip (the local
 *   header is hidden while a remote tab is active, so without it a slow or
 *   dead load would strand the user on a black pane with no tabs). If readiness
 *   never arrives within PANE_LOAD_TIMEOUT_MS the error panel surfaces with
 *   Retry, which force-reloads the iframe even for an identical re-minted src.
 */
import { openRemoteCrewsWindow } from './remoteCrewsWindowStore'
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Loader2, RefreshCw } from 'lucide-react'
import { Trans } from 'react-i18next'
import { api, type InstanceView, type RelayCrewEntry } from '../api/client'
import {
  CHAINED_CREW_MESSAGE,
  CHAINED_CREW_REFUSED_MESSAGE,
  chainAdoptionPlan,
  chainRefusalCode,
  isChainCycleRefusal,
  readChainedCrewNotice,
} from '../lib/chainAnnounce'
import { tokenTtlTotalSeconds } from '../lib/tokenTtl'
import { WARM_SET_CAP_AUTO_CEILING, usesSsmTransport } from '../utils/remoteCrew'
import { SettingsLink } from './SettingsLink'
import { useAppDispatch, useAppSelector, useAppStore } from '../store'
import { clearPaneReady, removeWarm, setActiveId, setPaneReady, setUnread, setWarm, type RelayTab, type WarmConn } from '../store/instancesSlice'
import InstanceTabBar, { visibleInstanceTabs, chainRows, useCrewPins, toggleCrewPin, useCrewSwitcherStableOrder, setStableOrder } from './InstanceTabBar'
import { crewIconOf, useCrewIcons } from './crewIcons'
import { PanePorts, isPanePortHello } from '../lib/panePort'
import { isEmbeddableLoopbackOrigin, resolvePaneBySource, resolveTunnelOrigin } from '../lib/tunnelOrigin'
import { paneTimeoutMessage, usePaneRelayCapability, useSignInFront } from './usePaneRelayCapability'
// Lazy: these cards show only for a pane the relay serves or refuses, which most
// dashboards never open, so they stay out of the first-load chunk.
const NonLoopbackCard = lazy(() => import('./PaneRelayCards').then(m => ({ default: m.NonLoopbackCard })))
const RelayMintErrorCard = lazy(() => import('./PaneRelayCards').then(m => ({ default: m.RelayMintErrorCard })))
const RelayReconnectBar = lazy(() => import('./PaneRelayCards').then(m => ({ default: m.RelayReconnectBar })))
import {
  CURSOR_AWAY_CANCEL_TYPE,
  CURSOR_AWAY_RESULT_TYPE,
  CURSOR_AWAY_VERSION,
  CURSOR_AWAY_WATCH_TYPE,
  watchCursorAwayNative,
} from '../lib/cursorAway'
import {
  SCROLL_TOUCH_CANCEL_TYPE,
  SCROLL_TOUCH_ID_MAX,
  SCROLL_TOUCH_PHASE_TYPE,
  SCROLL_TOUCH_VERSION,
  SCROLL_TOUCH_WATCH_TYPE,
  subscribeScrollTouchNative,
} from '../lib/scrollTouch'
import { NATIVE_NOTIFY_TYPE, parseNativeNotifyEnvelope, postRelayedNativeNotification } from '../lib/nativeNotify'
import {
  PANE_CLIPBOARD_IMAGE_TYPE, PANE_CLIPBOARD_RESULT_TYPE, PANE_CLIPBOARD_VERSION, parsePaneClipboardImageRequest,
} from '../lib/paneClipboardRelay'
import { CREW_POPOUT_VERSION } from '../lib/crewPopout'
import { hasGesture } from '../hooks/useFrameOpenLink'
import { copyImageToClipboard } from '../utils/clipboard'
import { copyImageWithText } from '../pages/chat/share/shareSupport'
import { frameDocumentState, journalUnattributedPane, paneLog, safePaneUrl } from '../lib/paneLog'
import { clearPaneHttpCache, paneOriginFor } from '../lib/paneCache'
import { useRecoverFailedPaneLoads } from '../lib/paneLoadFailure'
import { usePaneForwardPending } from '../lib/paneForward'
import { connectInstanceInto, type ConnectVia } from '../lib/connectInstance'
import { paneCredentialFor } from '../lib/paneCredential'
import { useDeliverPendingPaneSlot } from '../lib/crewDeepLink'
import { recallActivePane, rememberActivePane } from '../lib/activePaneMemory'
import { useSearchParams } from 'react-router-dom'
import { useRelayViewerCrews } from '../hooks/useRelayViewerCrews'
import { OPEN_RELAY_CREW_PARAM, paneRelayCrews, pickRelayFromPane } from '../lib/paneRelayCrews'
import { relayPaneBridge } from '../lib/relayCrewPanes'
import { LINUX_CAPTION_CONTROLS_WIDTH, LINUX_CAPTION_RESERVE_PX, TRAFFIC_LIGHT_INSET_PX, isElectron, isLinuxFramelessElectron, isWinElectron, winDragReservePx } from '../lib/electron'
import { isEmbeddedPane } from '../lib/embedded'
import { PANE_ACTIVE_SLOT_TYPE, readPaneSlot, rememberPaneSlot } from '../lib/paneLastSlot'
import ErrorNotice from './ErrorNotice'
import { Btn } from './ui'
import { errMessage } from '../utils/thunkError'
import { reportInstanceFailure } from '../utils/instanceFailureReport'
import { instancesPollInterval } from '../utils/instancesDisabled'
import { canProbePanePort, panePortUrl, probePanePort, sshForwardCommand, type PanePortProbe } from '../utils/panePortProbe'
import { RELAY_PANE_SANDBOX, loopbackPaneUrl, relayPaneUrl } from '../utils/instancePaneRelayUrl'
import type { ErrorReport } from '../utils/errorReport'
import type { DragGap } from '../lib/dragGaps'
import { useFocusMode, useFocusChromeVisible, setFocusModeEnabled, setFocusChromeVisible } from '../hooks/useFocusMode'
import { useChatCompleteNotify } from '../hooks/chatCompleteNotify'
import { useCrewWarmSet } from '../hooks/useCrewWarmSet'
import { useWinRootReserve } from '../hooks/useWinRootReserve'
import { useFrontPaneKeyboard } from '../hooks/useFrontPaneKeyboard'

import { i18nT } from '../i18n/t'
// What a pane's frame delegates; why each grant, at the pane's <iframe> below.
// The framed crew pop-out (pages/CrewPopoutFrame.tsx) delegates the same.
export const PANE_FRAME_ALLOW = ['microphone', 'fullscreen', 'clipboard-write', 'display-capture'].join('; ')

// Refresh the embedded token once elapsed reaches this fraction of its TTL
// (mirrors the gateway's default 80% threshold). Proactive refresh reloads the
// out-of-view iframe with a fresh token well before the gateway's TTL cap.
const REFRESH_AT_ELAPSED_FRAC = 0.8
// Don't re-mint the same instance more than once per this window — bounds the
// reactive (auth-expired) path so a persistently-rejecting remote can't spin
// a reconnect/reload storm.
const REFRESH_MIN_INTERVAL_MS = 10_000
// If the ACTIVE pane's embedded SPA hasn't announced `mc-embedded-ready`
// within this long of its iframe (re)loading, treat the load as failed and
// surface the error panel (with the tab strip) instead of a silent black pane.
// Iframes report no load errors to the parent, and the backend can say
// "connected" while the browser-side load is dead (tunnel half-up, token
// rejected, remote gateway mid-restart) — this watchdog is the only signal.
// NOTE: this is deliberately LONGER than REFRESH_MIN_INTERVAL_MS, so the two
// cannot be compared to decide whether the watchdog can fire. The countdown is
// per LOAD, not per iframe src: the token is absent from the watchdog effect's
// deps below precisely so that a re-mint arriving inside the window cannot
// postpone it.
const PANE_LOAD_TIMEOUT_MS = 15_000
// What the panel says when this browser cannot reach the pane's port. Worded as
// the likely cause next to the restart one, because a same-host forward whose
// far end is down fails the probe the same way. The command forwards every
// crew's pane port, so one paste fixes every pane.
function panePortUnreachableMessage(port: number, forwardPorts: number[]): string {
  return i18nT('components.instancesViewport.pane_port_unreachable', {
    port,
    command: sshForwardCommand([...forwardPorts, port]),
  })
}
// Gap between successive auto-warm iframe mounts on first load (see the
// auto-warm effect). Long enough for a tunnel's shell + entry bundle to land
// before the next pane starts pulling its own; short enough that four panes
// are all warm within the time the user spends reading the Local tab.
const AUTO_WARM_STAGGER_MS = 1_500
// How many reactive re-mints one pane may ask for before the parent stops
// answering. The child posts `mc-auth-expired` on EVERY 403 it sees
// (api/client.ts hands recovery to the hub before it latches its own banner),
// so a pane whose session cannot be repaired by a fresh token asks forever —
// one SSH mint per REFRESH_MIN_INTERVAL_MS, for as long as the window stays
// open. Past this count the reactive path goes quiet and the pane is failed to
// the error panel, so the user gets Retry (which re-mints on demand) instead of
// an invisible mint storm.
//
// Only Retry resets the count. `mc-embedded-ready` deliberately does NOT:
// EmbeddedHostBridge posts it from a mount effect, BEFORE the pane's first
// authenticated request, so it proves the SPA mounted — not that the new token
// worked. A pane whose shell mounts fine and whose API then 403s posts it on
// every reload, so resetting there would clear the count once per re-mint and
// leave the very loop this cap exists to bound running unbounded.
const MAX_REACTIVE_REMINTS = 3

const NO_RELAY_CREWS: RelayCrewEntry[] = []
const NO_RELAY_TABS: RelayTab[] = []

export default function InstancesViewport({ macInset = false }: { macInset?: boolean } = {}) {
  // Windows counterpart of `macInset`: the caption overlay is a shell property,
  // not a window state, so it derives straight from the platform flag rather
  // than arriving as a prop.
  const winInset = isWinElectron
  // Frameless Linux counterpart: the shell injects its own caption buttons at
  // the top-right, which the cross-origin pane cannot see either.
  const linuxInset = isLinuxFramelessElectron
  // Inset for the HOST-rendered InstanceTabBar strips atop the loading/error
  // overlays: clear of the macOS traffic lights on the left, and of the
  // Windows or Linux caption buttons on the right — those strips are
  // the topmost header while an overlay is up, exactly like the pane header.
  const stripInsetStyle = macInset || winInset || linuxInset
    ? {
        ...(linuxInset ? { paddingRight: LINUX_CAPTION_RESERVE_PX } : null),
        ...(macInset ? { paddingLeft: TRAFFIC_LIGHT_INSET_PX } : null),
        // Read the live, zoom-aware reserve the main process sets on <html>
        // (--mc-win-caption-reserve). :root defaults that property to the
        // static 142px in index.css, so a bare reference is first-paint-safe
        // without an inline comma fallback here — and a comma fallback would
        // not round-trip through happy-dom's CSSOM in tests. A fixed px here
        // would drift from the zoom-aware header reserve the main process
        // maintains.
        ...(winInset ? { paddingRight: 'var(--mc-win-caption-reserve)' } : null),
      }
    : undefined
  const winCaptionReserve = useWinRootReserve(winInset, '--mc-win-caption-reserve')
  // Where Windows drag strips stop: the caption buttons' zoom-aware width.
  const winDragReserve = winDragReservePx(useWinRootReserve(winInset, '--mc-win-drag-reserve'))
  const dispatch = useAppDispatch()
  const queryClient = useQueryClient()
  const warm = useAppSelector(s => s.instances.warm)
  const activeId = useAppSelector(s => s.instances.activeId)
  const mru = useAppSelector(s => s.instances.mru)
  const unread = useAppSelector(s => s.instances.unread)
  // Panes whose embedded SPA has announced readiness for their CURRENT src.
  // Tests preload partial slices, so tolerate a missing map.
  const readyMap = useAppSelector(s => s.instances.ready)
  const ready = readyMap ?? {}
  // Why the active crew's last connect from ANY path was rejected: a tab click's
  // or auto-connect's failure never reaches this viewport's own mutation.
  const activeConnectError = useAppSelector(s => (activeId ? s.instances.connectError?.[activeId] : undefined)) || ''
  // The crew-switcher pin preference, relayed into every embedded pane so a
  // remote pane's bar matches the local bar. Reactive: a change re-broadcasts
  // the model (see buildModelFor deps + the broadcast effect) so all panes flip
  // together, and an embedded pin toggle routes back here via `mc-set-crew-pin`.
  const [pinnedCrewSet] = useCrewPins()
  // Stable array identity per pin change, so the model memo below does not
  // re-broadcast on every render.
  const pinnedCrews = useMemo(() => [...pinnedCrewSet], [pinnedCrewSet])
  // The crew-switcher "keep tab order fixed" preference, relayed into every
  // embedded pane so a remote pane's bar orders its chips the same way the local
  // bar does. Reactive like the pins: a change re-broadcasts the model, and an
  // embedded toggle routes back here via `mc-set-stable-order`.
  const [stableOrder] = useCrewSwitcherStableOrder()
  // Each crew's icon, relayed per tab for the same reason: a pane cannot read this realm's store.
  const crewIcons = useCrewIcons()
  // Relayed in the host model (`HostModel.chatCompleteNotify`).
  const chatCompleteNotify = useChatCompleteNotify()
  // Focus mode is a property of the WINDOW, not of one pane: a remote crew shown
  // inside a focused window must hide its chrome too. Relayed down the host model
  // below, and it also gates the host drag strips (see their render site).
  const { enabled: focusMode } = useFocusMode()
  const focusChromeVisible = useFocusChromeVisible()

  // Per-instance header drag gaps relayed up by each embedded pane
  // (mc-drag-gaps). Only the ACTIVE pane's gaps are rendered, but they are
  // keyed by id so a background pane's report is retained for an instant switch.
  const [dragGaps, setDragGaps] = useState<Record<string, DragGap[]>>({})

  // Embedded instance panes never host nested panes (single-level by design),
  // so skip the poll and render nothing — see isEmbeddedPane / InstanceTabBar.
  const embedded = isEmbeddedPane()

  // Poll so token_ttl_remaining (and connection dots) stay current; this also
  // drives the proactive token-refresh effect below. Not while the feature is
  // off: that answer holds until the key is invalidated.
  const instancesQuery = useQuery({
    queryKey: ['instances'],
    queryFn: () => api.listInstances(),
    refetchInterval: instancesPollInterval,
    enabled: !embedded,
  })
  const warmCap = instancesQuery.data?.warm_set_cap || WARM_SET_CAP_AUTO_CEILING
  // The Remote Crews rows an SSH pane's own switcher lists, as the top bar's group does.
  const relayViewer = useRelayViewerCrews(!embedded)
  // One identity while there is nothing to list. A failed re-read keeps the rows it
  // had, as the top bar's group does: a pick still opens from the top bar, whose
  // refusal notice says when the Crew cannot be reached.
  const relayCrews = relayViewer.hidden || relayViewer.crews.length === 0 ? NO_RELAY_CREWS : relayViewer.crews
  const relayCrewsFailed = !relayViewer.hidden && relayViewer.failed
  const relayTabs = useAppSelector(s => s.instances.relayTabs ?? NO_RELAY_TABS)
  const relayActive = useAppSelector(s => s.instances.relayActive ?? null)
  // A Remote Crew the SSH pane in front picks opens as the top bar's note Open does:
  // Local comes forward and the top bar opens it, with its cover and its refusal notice.
  const [, setSearchParams] = useSearchParams()
  const openFromTopBar = useCallback((endpointId: string) => {
    dispatch(setActiveId(null))
    setSearchParams(prev => {
      const next = new URLSearchParams(prev)
      next.set(OPEN_RELAY_CREW_PARAM, endpointId)
      return next
    }, { replace: true })
  }, [dispatch, setSearchParams])
  const openFromTopBarRef = useRef(openFromTopBar)
  openFromTopBarRef.current = openFromTopBar
  const relayRef = useRef({ crews: relayCrews, tabs: relayTabs, refreshOnOpen: relayViewer.refreshOnOpen })
  relayRef.current = { crews: relayCrews, tabs: relayTabs, refreshOnOpen: relayViewer.refreshOnOpen }
  const warmSet = useCrewWarmSet()

  // Current warm map in a ref so the refresh callback (used by the long-lived
  // postMessage listener) always sees the latest ports without re-subscribing.
  const warmRef = useRef(warm)
  warmRef.current = warm

  // The pane relay (RFC rfc-remote-crew-pane-relay): a non-loopback dashboard can
  // open a pane ONLY through the relay, and only once a capability is minted for
  // it. The hub origin cannot embed a loopback pane (the server's CSP frame-src
  // admits only a loopback set), so on a non-loopback origin with the setting on
  // the pane loads from `/instance-pane/<cap>/` instead. Computed here (early) so
  // the mint/renewal hook and its handles are available to every pane-relay use
  // below, including the downward postMessage targets.
  const nonLoopbackOrigin = !isEmbeddableLoopbackOrigin(
    window.location.protocol,
    window.location.hostname,
  )
  const paneRelayEnabled = instancesQuery.data?.pane_relay === true
  const paneRelayAvailable = nonLoopbackOrigin && paneRelayEnabled
  // Mint/renew capabilities and get the relay handles (identity + downward
  // targetOrigin). The hook owns the per-attempt, generation-binding and renewal
  // logic; see usePaneRelayCapability.
  const { isRelayPaneId, paneTargetOrigin, replyOrigin, reconnectRelayPane, retryRelayMint } = usePaneRelayCapability(
    warm,
    warmRef,
    paneRelayAvailable,
    dispatch,
    instancesQuery.data?.instances,
  )
  const signInFront = useSignInFront(nonLoopbackOrigin && activeId !== null) // can the relay work at this address?

  // Read inside the message listener rather than closed over: the listener is
  // registered once, and only the ACTIVE pane may speak for the window's chrome.
  const activeIdRef = useRef(activeId)
  activeIdRef.current = activeId
  // Each pane's last-reported chrome visibility (mc-focus-chrome), so a pane
  // SWITCH can apply the incoming pane's state immediately. Without this the
  // window keeps the OUTGOING pane's value — switching necessarily happens from
  // a peeked header (the tab bar lives on it), so the traffic lights stayed
  // visible over the new pane until its own next hover cycle re-posted.
  const paneChromeRef = useRef<Record<string, boolean>>({})
  // The off-window cursor watch this frame is running FOR a pane (see the
  // mc-cursor-away-watch handler), or null. At most one: the main process polls
  // once per window, and only the active pane may hold it.
  const paneCursorWatchRef = useRef<{ paneId: string; watchId: string; stop: () => void } | null>(null)
  const stopPaneCursorWatch = useCallback(() => {
    const live = paneCursorWatchRef.current
    if (!live) return
    paneCursorWatchRef.current = null
    live.stop()
  }, [])
  // A pane switch (or unmount) orphans the outgoing pane's watch: its reveal is
  // no longer on screen, and nothing should keep polling for it.
  useEffect(() => stopPaneCursorWatch, [activeId, stopPaneCursorWatch])
  // Panes that asked for the trackpad's finger phases (mc-scroll-touch-watch),
  // by pane id, with the watch id and the exact origin to answer. A pane has no
  // preload, so this frame listens on the bridge for it and forwards each phase
  // to the ACTIVE pane only: the fingers are on the pane on screen.
  const paneScrollTouchRef = useRef<Map<string, { watchId: string; origin: string }>>(new Map())
  const scrollTouchStopRef = useRef<(() => void) | null>(null)
  // One bridge subscription while any pane is listening, none otherwise.
  const syncScrollTouch = useCallback(() => {
    const want = paneScrollTouchRef.current.size > 0
    if (want && !scrollTouchStopRef.current) {
      scrollTouchStopRef.current = subscribeScrollTouchNative(phase => {
        const paneId = activeIdRef.current
        const watch = paneId ? paneScrollTouchRef.current.get(paneId) : undefined
        const frame = paneId ? iframeRefs.current.get(paneId)?.contentWindow : undefined
        if (!paneId || !watch || !frame) return
        try {
          panePortsRef.current.send(paneId, frame, { type: SCROLL_TOUCH_PHASE_TYPE, v: SCROLL_TOUCH_VERSION, id: watch.watchId, phase }, watch.origin)
        } catch {
          /* frame mid-navigation: its reader falls back to the gap */
        }
      })
    } else if (!want && scrollTouchStopRef.current) {
      scrollTouchStopRef.current()
      scrollTouchStopRef.current = null
    }
  }, [])
  useEffect(() => () => {
    scrollTouchStopRef.current?.()
    scrollTouchStopRef.current = null
  }, [])
  const refreshingRef = useRef<Set<string>>(new Set())
  const lastRefreshRef = useRef<Map<string, number>>(new Map())
  // Reactive (mc-auth-expired) re-mints answered per pane since its last Retry
  // — see MAX_REACTIVE_REMINTS.
  const reactiveMintsRef = useRef<Map<string, number>>(new Map())
  // Load watchdog verdict + forced-reload sequence, documented at their consumer
  // (the watchdog effect below); declared here because the relay listener also
  // bumps `reloadSeq` for the one-shot script-error heal.
  const [timedOut, setTimedOut] = useState<Record<string, boolean>>({})
  const [reloadSeq, setReloadSeq] = useState<Record<string, number>>({})
  // Panes already granted their one automatic cache-evict-and-reload after a
  // `script-error` (see the relay listener). Cleared by Retry.
  const scriptErrorHealsRef = useRef<Set<string>>(new Set())
  // Panes whose page said, in its ready announce, that it reads offline.
  const readsOfflineRef = useRef<Record<string, boolean>>({})
  // A pane's own socket, as the pane reports it (`mc-pane-online`): the hub's
  // tunnel status lags the pane by a poll, and the pane is the one that knows
  // it is back.
  const [paneOnline, setPaneOnline] = useState<Record<string, boolean>>({})
  // Panes kept on screen while offline. A reconnect re-mints their credential;
  // the mounted document keeps working on its session, so a credential change
  // on the same port must not navigate it (srcFor).
  const keptOfflineRef = useRef<Record<string, string>>({})
  // Kept panes whose reconnect re-mint srcFor has already absorbed.
  const keptAbsorbedRef = useRef<Record<string, boolean>>({})
  // Live iframe elements by id, so the parent can postMessage the switcher model
  // into each embedded pane. Set/cleared by the iframe ref cb.
  const iframeRefs = useRef<Map<string, HTMLIFrameElement>>(new Map())
  const panePortsRef = useRef(new PanePorts())
  // One STABLE ref callback per pane id. An inline `ref={el => ...}` gets a new
  // function identity on every render, and React 18 then calls the OLD callback
  // with null and the NEW one with the same, never-detached element on each
  // re-render. With the journal lines inside that callback, every 10s poll and
  // every host-model broadcast printed an `iframe-unmounted` + `iframe-mounted`
  // pair for every warm pane (600+ per pane per hour in one capture) and read
  // as a remount storm that never happened, burying the one real question --
  // did THIS pane's document ever load -- under fake churn. Caching the callback
  // per id means React only calls it when the element genuinely attaches or
  // detaches, which is what the two journal lines claim to mean.
  const iframeRefCallbacks = useRef<Map<string, (el: HTMLIFrameElement | null) => void>>(new Map())
  // Read-only mirrors for the long-lived message listener, kept current without
  // re-subscribing (mirrors the warmRef pattern already used here).
  const postModelToRef = useRef<(id: string, newDocument?: boolean) => void>(() => {})
  // Distinct readiness ack, sent ONLY from the mc-embedded-ready handler (never
  // from the input-driven broadcast). It is the pane's proof that THIS parent
  // recorded its readiness, so the pane can stop re-announcing without mistaking
  // an ordinary model broadcast for an ack — see EmbeddedHostBridge.
  const postAckToRef = useRef<(id: string) => void>(() => {})
  const instancesRef = useRef<InstanceView[]>([])
  // A `kirocrew://chat?crew=` link's session, posted once its pane is ready.
  useDeliverPendingPaneSlot(iframeRefs, warm, ready)

  // Whether `refreshToken` would actually mint for this id right now: no mint
  // already in flight, and outside the rate window. Split out of refreshToken so
  // the reactive path can tell a declined call from an answered one BEFORE it
  // charges the pane's budget — a call the guards drop mints nothing, so
  // charging for it would fail the pane early (see MAX_REACTIVE_REMINTS).
  const canRefreshNow = useCallback((id: string) => {
    if (refreshingRef.current.has(id)) return false
    return Date.now() - (lastRefreshRef.current.get(id) || 0) >= REFRESH_MIN_INTERVAL_MS
  }, [])

  // Force a fresh token mint for one instance and reload its iframe by updating
  // warm[id].token (srcFor re-derives the ?token= URL, so changing the token
  // reloads the iframe). Mirrors the gateway's mint-and-load. Concurrency- and
  // rate-guarded so the reactive path can't loop.
  const refreshToken = useCallback(
    async (id: string) => {
      if (!canRefreshNow(id)) return
      refreshingRef.current.add(id)
      try {
        const res = await api.refreshInstanceToken(id)
        const port = res.local_port || warmRef.current[id]?.port
        if (res.token && port) {
          // The gateway re-minted for its own port; this page may be on another.
          const conn = await paneCredentialFor(id, { port, token: res.token })
          dispatch(setWarm({ id, conn }))
          paneLog('remint', { id, port: conn.port })
        } else {
          // A mint that returns nothing usable leaves the OLD warm entry standing,
          // so the pane looks unchanged. Journal it: on screen this is
          // indistinguishable from success, which is how it stayed invisible.
          paneLog('remint-empty', { id, port, hasToken: !!res.token })
        }
      } catch (err) {
        paneLog('remint-failed', { id, error: (err as Error)?.message || 'unknown' })
      } finally {
        refreshingRef.current.delete(id)
        lastRefreshRef.current.set(id, Date.now())
      }
    },
    [dispatch, canRefreshNow],
  )

  // Adopt a crew a pane just connected, as a top-level tab of ours.
  //
  // `parentId` is the pane's own instance id here, established by its ORIGIN
  // resolving to a warm tunnel port — not by anything in the payload. Everything
  // in `raw` came from frame code, so it is shape-checked before it is used and
  // then handed to the gateway, which owns the two decisions that matter: whether
  // the chain is too deep, and whether it closes a loop back onto us.
  //
  // Idempotent by (parent, the parent's id for the crew): a pane re-announces on
  // every reconnect, and its loopback port changes each time. An existing row is
  // re-pointed at the new port rather than duplicated, which is also what repairs
  // a chain after the pane's own gateway restarts.
  const adoptChainedCrew = useCallback(
    async (parentId: string, raw: unknown) => {
      // Every field came from frame code. The SENDER is trusted (its origin
      // resolved to a warm pane above); the PAYLOAD is not, and the rules live in
      // `readChainedCrewNotice` so they can be tested without a host.
      const notice = readChainedCrewNotice(raw)
      if (!notice) return
      const { id: remoteId, name, sshHost: host, remotePort, port } = notice
      // Keyed on the PARENT's id for the crew, not on its host string: one machine
      // answers to many spellings, so a host key both misses a re-announce that
      // spells it differently and collides across two crews on one machine.
      const existing = instancesRef.current.find(
        i => i.via_instance_id === parentId && i.via_remote_id === remoteId,
      )
      try {
        if (existing) {
          const plan = chainAdoptionPlan(existing.via_remote_port, port)
          if (plan.repoint) {
            // Drop the warm entry BEFORE the PATCH, not after. It names the OLD hop
            // port and a token minted for it; the PATCH tears the tunnel down and
            // the reconnect below allocates a FRESH port, so an entry left in place
            // is a dead port paired with a live credential. Nothing repairs it on
            // its own either -- auto-warm skips any id that is already warm -- so
            // the pane would keep dialling the old port until the user pressed
            // Retry. Removing it first means no reader can observe the stale pair.
            dispatch(removeWarm(existing.id))
            await api.updateInstance(existing.id, { via_remote_port: port })
            paneLog('chain-repointed', { id: existing.id, parentId, port })
          }
          // Through `connectInstanceInto`, never bare `api.connectInstance`: this is
          // the canonical warm-writer, and it is what rewrites warm[id] from the
          // authenticated response, so the new port and the token minted for it
          // arrive as one pair. Calling the api directly here discarded the status,
          // which is how the stale pair survived a repoint in the first place.
          if (plan.connect) await connectInstanceInto(dispatch, existing.id, 'auto-connect')
        } else {
          const added = await api.addInstance({
            name,
            ssh_host: host,
            // A crew's own gateway port is a record, not a dial target from here.
            // An out-of-range value is dropped rather than refused: the row is
            // still usable without it, and the hop port is what we forward to.
            ...(Number.isInteger(remotePort) && remotePort >= 1 && remotePort <= 65535
              ? { remote_port: remotePort }
              : {}),
            via_instance_id: parentId,
            via_remote_port: port,
            via_remote_id: remoteId,
          })
          paneLog('chain-added', { id: added.id, parentId, port })
          // Connect it. A row alone does NOT become a tab: `visibleInstanceTabs`
          // admits a crew only once it is connected, warm, or carries the sticky
          // connect intent a connect sets — so adopting without this leaves the
          // promised top-level tab missing and the crew reachable only from the
          // Remote Crew list. The announcing pane's user connected it there; this
          // is the same intent arriving here.
          await api.connectInstance(added.id).catch(async (err: unknown) => {
            if (isChainCycleRefusal(err)) {
              // A loop does not clear on a retry, so a kept row is a crew in Remote
              // Crew that can never connect. Take it back out; the catch below
              // tells the pane why.
              await api.removeInstance(added.id).catch((removeErr: unknown) =>
                paneLog('chain-loop-remove-failed', { id: added.id, error: (removeErr as Error)?.message || 'unknown' }),
              )
              void queryClient.invalidateQueries({ queryKey: ['instances'] })
            }
            throw err
          })
        }
        void queryClient.invalidateQueries({ queryKey: ['instances'] })
      } catch (err) {
        const reason = (err as Error)?.message || ''
        // One refusal is not a failure: `chain_duplicate` says this crew is
        // ALREADY on the record here, which is what a stale read above produces
        // -- the list is refreshed only after the add and the connect it
        // triggers, so a second announcement inside that window asks for a crew
        // it cannot yet see. Refresh and say nothing: the crew is present, and
        // relaying a refusal would report a problem the user does not have.
        if (chainRefusalCode(err) === 'chain_duplicate') {
          paneLog('chain-already-present', { parentId, port })
          void queryClient.invalidateQueries({ queryKey: ['instances'] })
          return
        }
        // Every other refusal IS the user's business, and the pane is where they
        // acted: its Remote Crew panel already shows the gateway's reason for the
        // connect it made, and this is the other half of that sentence. Only we
        // hold the reason -- the depth cap and the cycle guard are OUR gateway's
        // decisions, taken against a registry the pane never sees -- so a refusal
        // we keep to ourselves reads to the user as a crew that connected and
        // then silently failed to appear.
        paneLog('chain-refused', { parentId, port, error: reason || 'unknown' })
        const el = iframeRefs.current.get(parentId)
        const w = warmRef.current[parentId]
        if (el?.contentWindow && w) {
          // Addressed to the pane's exact origin, never '*': the hub origin for a
          // relay pane, the loopback port for a direct one (paneTargetOrigin).
          const origin = paneTargetOrigin(parentId, w.port)
          try {
            el.contentWindow.postMessage(
              {
                type: CHAINED_CREW_REFUSED_MESSAGE,
                v: 1,
                id: remoteId,
                reason,
              },
              origin,
            )
          } catch {
            /* frame mid-navigation: the panel keeps the connect it already reported */
          }
        }
      }
    },
    [queryClient, dispatch, paneTargetOrigin],
  )

  // Pre-mint + warm one connected instance without surfacing it. Cheap when the
  // backend already auto-reconnected the tunnel (connect() returns the cached
  // token without re-minting). Failures are swallowed: the sticky tab + in-pane
  // error/Retry panel handle an instance that can't be warmed.
  //
  // Connected-only, on purpose: auto-warm pre-mounts panes for tunnels that are
  // ALREADY up; bringing one up is the fan-out's and the click's job. The
  // gateway enforces that under its manager lock, so a warm that fires after
  // the user disconnected the crew (the stagger below makes that window real)
  // is declined server-side instead of re-opening the tunnel and re-persisting
  // the intent the disconnect just cleared.
  const autoWarm = useCallback(
    async (id: string) => {
      try {
        // The shared connect step journals its own outcome (`warm` /
        // `warm-declined` / `warm-failed`, tagged via=auto-warm), so a failed
        // auto-warm is no longer untraceable: it used to leave any PREVIOUS warm
        // entry in place with nothing in the log, and the user saw only
        // "loading" forever.
        await connectInstanceInto(dispatch, id, 'auto-warm', { onlyIfConnected: true })
      } catch {
        // Already journaled by connectInstanceInto; the sticky tab + in-pane
        // panel handle an instance that cannot be warmed.
      }
    },
    [dispatch],
  )

  // Origin→id map for the relay listener, read from the store at message time.
  // The store is current the instant `setWarm` dispatches; a render and its
  // passive effects come later. A fast loopback iframe can post its first
  // `mc-embedded-boot` inside that gap, so a map refreshed by an effect on
  // `warm` would still lack the new port and drop the boot as unattributed.
  const store = useAppStore()
  const currentPortToId = useCallback((): Map<number, string> => {
    const m = new Map<number, string>()
    for (const [id, w] of Object.entries(store.getState().instances.warm)) m.set(w.port, id)
    return m
  }, [store])
  useRecoverFailedPaneLoads(currentPortToId, refreshToken)

  // Drop relayed drag gaps for panes that are no longer warm, so the map cannot
  // grow without bound and a re-warmed pane starts from its own fresh report.
  useEffect(() => {
    setDragGaps(prev => {
      const next: Record<string, DragGap[]> = {}
      let changed = false
      for (const id of Object.keys(prev)) {
        if (warm[id]) next[id] = prev[id]
        else changed = true
      }
      return changed ? next : prev
    })
    for (const id of iframeRefCallbacks.current.keys()) {
      if (!warm[id]) iframeRefCallbacks.current.delete(id)
    }
    panePortsRef.current.closeExcept(id => Boolean(warm[id]))
    // The one-shot script-error heal is per LOAD: an evicted pane that re-warms
    // is a new load and gets its budget back, otherwise its next poisoned-cache
    // failure could only be healed by a manual Retry.
    for (const id of scriptErrorHealsRef.current) {
      if (!warm[id]) scriptErrorHealsRef.current.delete(id)
    }
  }, [warm])

  useEffect(() => () => panePortsRef.current.closeAll(), [])

  useEffect(() => {
    // One reader for what a pane says, by window message or over its port.
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const handlePaneMessage = (id: string, data: any, e: { source: MessageEventSource | null; origin: string }) => {
      if (data.type === 'mc-unread-slots') {
        const count = Number(data.count)
        if (!Number.isFinite(count) || count < 0) return
        dispatch(setUnread({ id, count }))
      } else if (data.type === NATIVE_NOTIFY_TYPE) {
        // A pane wants an OS banner it cannot post itself: `notifications` is a
        // main-frame-only permission (permission-handler.js) and a browser tab
        // denies it to a cross-origin iframe too. This frame holds the grant, so
        // it posts on the pane's behalf. The SENDER is already trusted -- its
        // origin resolved to a currently-warm tunnel port above -- and the pane
        // has already applied its own mute / hidden / silent rules, so the only
        // checks here are shape (every field the exact expected type, bounded)
        // and this frame's own permission. The title is prefixed with the
        // instance's name and the tag namespaced per instance id so several
        // crews' notes stay distinguishable and never collapse onto one.
        const note = parseNativeNotifyEnvelope(data)
        if (!note) return
        const name = instancesRef.current.find(i => i.id === id)?.name || id
        // Clicking the banner brings the named crew forward, not whichever tab
        // happened to be active; the id is a warm instance, so the switch is
        // the same one the inline switcher would honour.
        postRelayedNativeNotification(name, id, note, () => {
          window.focus()
          dispatch(setActiveId(id))
        })
      } else if (data.type === 'mc-auth-expired') {
        // A relayed pane takes this path too: the relay reaches the remote with
        // the manager-held token, so an auth denial there is that token going
        // stale (a dead capability answers 404, never this), and the bounded
        // re-mint below repairs it. setWarm carries the pane's capability across
        // the new token, so the pane is not reloaded.
        //
        // Reactive recovery: the embedded dashboard reported an expired session.
        // Force a fresh mint and reload its iframe rather than letting it show
        // the in-pane paste-token banner. No foreground guard here — the active
        // pane is exactly the one the user wants restored.
        //
        // Bounded, though: a session a fresh token cannot repair re-asks on
        // every 403 forever (the child hands off before latching its own
        // banner), which is one SSH mint every REFRESH_MIN_INTERVAL_MS with
        // nothing to show for it. Count the mints actually issued and go quiet
        // once a pane has burned MAX_REACTIVE_REMINTS of them.
        const spent = reactiveMintsRef.current.get(id) || 0
        if (spent >= MAX_REACTIVE_REMINTS) {
          // Going quiet is not enough on its own: this ask can arrive while the
          // pane is READY (its shell mounted, only its API is 403ing), and both
          // affordances are off in that state — the load watchdog below skips a
          // ready pane, and the child has already latched its own hand-off so it
          // shows no banner either. Dropping the ask silently would leave a
          // live-looking pane serving stale content with no way out, the same
          // dead end this fix is about. Retract readiness and record the verdict
          // so the error panel carrying Retry surfaces instead.
          dispatch(clearPaneReady(id))
          setTimedOut(prev => (prev[id] ? prev : { ...prev, [id]: true }))
          paneLog('remint-budget-exhausted', { id, spent })
          return
        }
        // Charge the budget only for asks that are actually answered with a mint.
        // A pane can post several asks inside one rate window — a 200 landing
        // mid-reload re-arms the child's hand-off latch, so a 403 from a poll
        // that started before the reload posts again seconds later — and
        // refreshToken drops those. Counting them anyway would spend the budget
        // on mints that never happened and show the panel after one real retry
        // instead of MAX_REACTIVE_REMINTS.
        if (!canRefreshNow(id)) return
        reactiveMintsRef.current.set(id, spent + 1)
        paneLog('auth-expired', { id, spent: spent + 1 })
        void refreshToken(id)
      } else if (data.type === PANE_ACTIVE_SLOT_TYPE) {
        // The pane's chat changed. The SENDER is already trusted (its origin
        // resolved to a warm tunnel above); the key is shape-checked inside.
        // Kept so the next load of this crew reopens it (#16009).
        rememberPaneSlot(id, (data as { key?: unknown }).key)
      } else if (data.type === 'mc-switch-instance') {
        // The embedded pane's inline switcher asks the parent to flip
        // the active tab. The SENDER is already trusted (its origin resolved to a
        // warm tunnel above); validate the TARGET is Local (null) or a known
        // instance before honoring it.
        const target = (data as { id?: unknown }).id
        // A Remote Crews row: only a Crew this window lists or has open.
        // Only from the pane in front: the only one sent the rows.
        if (relayPaneBridge() && id === activeIdRef.current && pickRelayFromPane(target, relayRef.current.crews, relayRef.current.tabs, dispatch,
          endpointId => openFromTopBarRef.current(endpointId))) return
        if (target === null) {
          dispatch(setActiveId(null))
        } else if (
          typeof target === 'string' &&
          (instancesRef.current.some(i => i.id === target) || !!warmRef.current[target])
        ) {
          dispatch(setActiveId(target))
        }
      } else if (data.type === CHAINED_CREW_MESSAGE) {
        // A pane connected a crew of its own. Its gateway is a crew of OURS, so
        // that further crew is reachable from here only by riding the hop we
        // already hold to the pane — and we never see the pane's registry, which
        // is why it has to tell us.
        //
        // The SENDER is already trusted: its origin resolved to a currently-warm
        // tunnel port above, and `id` is that pane's instance id here, which is
        // the parent of the chain. The PAYLOAD is not trusted — shape-checked
        // here, and the gateway then applies the depth cap and the cycle guard,
        // which are the decisions no frame may make.
        void adoptChainedCrew(id, data)
      } else if (data.type === 'mc-set-crew-pin') {
        // A pin was toggled inside an embedded pane. It has no access to the
        // parent's preference store from its own iframe realm, so it relays the
        // crew id here; applying it broadcasts to every bar (local header + all
        // panes) via the module store, keeping the set one shared value.
        const id = (data as { id?: unknown }).id
        if (typeof id === 'string' && id) toggleCrewPin(id)
      } else if (data.type === 'mc-relay-crews-watched') {
        // The pane's switcher opened, and it lists this window's Remote Crews rows:
        // the person is looking at them, so re-read the list as the top bar's own
        // open does. Only from the pane in front: the only one sent the rows.
        if (relayPaneBridge() && id === activeIdRef.current) relayRef.current.refreshOnOpen()
      } else if (data.type === 'mc-open-remote-crews') {
        // The pane's Add remote crew / Settings: this window owns the Remote Crews window.
        openRemoteCrewsWindow((data as { add?: unknown }).add === true)
      } else if (data.type === 'mc-set-stable-order') {
        // The "keep tab order fixed" toggle was flipped inside an embedded pane.
        // Like the pin, it has no access to the parent's preference store from
        // its own iframe realm, so it relays the desired value here; applying it
        // broadcasts to every bar (local header + all panes) via the module
        // store, keeping the preference one shared value. Idempotent, so the
        // model re-broadcast's return trip to the sending pane is a no-op.
        const on = (data as { on?: unknown }).on
        if (typeof on === 'boolean') setStableOrder(on)
      } else if (data.type === 'mc-set-focus-mode') {
        // Focus mode was toggled inside an embedded pane. It belongs to the WINDOW,
        // not to one pane, so applying it here is what makes the state one shared
        // value: the module store re-renders the local header's own toggle, and the
        // model re-broadcast below carries it to every OTHER pane. The pane that
        // sent it already adopted it locally, and the setter is idempotent, so the
        // return trip is a no-op rather than a loop.
        const on = (data as { on?: unknown }).on
        if (typeof on === 'boolean') setFocusModeEnabled(on)
      } else if (data.type === 'mc-focus-chrome') {
        // The pane reports whether ITS chrome is on screen. Only the pane the user
        // is actually looking at may speak for the window: a background pane's peek
        // must not summon the host's traffic lights over a different pane. The host
        // is the only side that can act on this at all — the lights are AppKit
        // views on this window and the drag bar lives in this document.
        // Every pane's report is REMEMBERED (not just the active one's): the
        // switch-time effect below needs the incoming pane's last-known state,
        // because a pane whose chrome state did not change re-posts nothing.
        const on = (data as { on?: unknown }).on
        if (typeof on === 'boolean') {
          paneChromeRef.current[id] = on
          if (id === activeIdRef.current) setFocusChromeVisible(on)
        }
      } else if (data.type === CURSOR_AWAY_WATCH_TYPE) {
        // A pane's focus-mode reveal wants to know how far the cursor travels
        // off-window. It has no preload to ask the main process itself, so this
        // frame watches on its behalf. Same rule as mc-focus-chrome: only the
        // pane the user is looking at may arm it — a background pane gets no
        // answer. The frame check pins the requester to that pane's own iframe,
        // which is also where the answer goes. A host with no bridge (a browser)
        // stays silent the same way.
        const watchId = (data as { id?: unknown }).id
        if (typeof watchId !== 'string' || !watchId || watchId.length > 64) return
        if (data.v !== CURSOR_AWAY_VERSION || id !== activeIdRef.current) return
        const frame = iframeRefs.current.get(id)?.contentWindow
        if (!frame || e.source !== frame) return
        // One watch per window: the main process polls once per window, so a
        // newer request supersedes whatever was pending.
        stopPaneCursorWatch()
        const origin = replyOrigin(id, e.origin) // '*' for a relay pane, whose origin is "null"
        const reply = (msg: Record<string, unknown>) => {
          try {
            panePortsRef.current.send(id, frame, { v: CURSOR_AWAY_VERSION, id: watchId, ...msg }, origin)
          } catch {
            /* frame mid-navigation — nothing left to answer */
          }
        }
        const stop = watchCursorAwayNative(away => {
          if (paneCursorWatchRef.current?.watchId === watchId) paneCursorWatchRef.current = null
          reply({ type: CURSOR_AWAY_RESULT_TYPE, away })
        })
        if (!stop) return
        paneCursorWatchRef.current = { paneId: id, watchId, stop }
      } else if (data.type === CURSOR_AWAY_CANCEL_TYPE) {
        const watchId = (data as { id?: unknown }).id
        const live = paneCursorWatchRef.current
        if (live && live.paneId === id && live.watchId === watchId) stopPaneCursorWatch()
      } else if (data.type === SCROLL_TOUCH_WATCH_TYPE) {
        // A pane's swipe reader wants the real finger-down / finger-up. The
        // origin already named this pane (resolveTunnelOrigin above); the frame
        // check pins the request to that pane's own iframe, and the answers go
        // back to exactly this origin. Any pane may ask, so one that becomes
        // active later is already listening; only the active one is answered.
        const watchId = (data as { id?: unknown }).id
        if (typeof watchId !== 'string' || !watchId || watchId.length > SCROLL_TOUCH_ID_MAX) return
        if (data.v !== SCROLL_TOUCH_VERSION) return
        const frame = iframeRefs.current.get(id)?.contentWindow
        if (!frame || e.source !== frame) return
        paneScrollTouchRef.current.set(id, { watchId, origin: replyOrigin(id, e.origin) })
        syncScrollTouch()
      } else if (data.type === SCROLL_TOUCH_CANCEL_TYPE) {
        const watchId = (data as { id?: unknown }).id
        const live = paneScrollTouchRef.current.get(id)
        if (!live || live.watchId !== watchId) return
        const frame = iframeRefs.current.get(id)?.contentWindow
        if (!frame || e.source !== frame) return
        paneScrollTouchRef.current.delete(id)
        syncScrollTouch()
      } else if (data.type === PANE_CLIPBOARD_IMAGE_TYPE) {
        // A pane wants an image on the clipboard. Its own async Clipboard API is
        // refused (this document's header scopes the clipboard to this origin,
        // and an iframe cannot be delegated more than that), and an image has no
        // execCommand path, so this frame writes on its behalf. Narrow by
        // design (paneClipboardRelay.ts): the request must come from that pane's
        // own frame, the pane must be the one on screen, and the person must
        // have JUST clicked or pressed a key inside it -- live activation with
        // the focused element being that iframe -- so a pane posting on its
        // own copies nothing. Every refusal is still answered, so the pane can
        // fall back at once instead of waiting out its timeout.
        const frameEl = iframeRefs.current.get(id)
        const frame = frameEl?.contentWindow
        if (!frameEl || !frame || e.source !== frame) return
        const req = parsePaneClipboardImageRequest(data)
        if (!req) return
        const origin = replyOrigin(id, e.origin)
        const reply = (ok: boolean) => {
          try {
            panePortsRef.current.send(id, frame, { type: PANE_CLIPBOARD_RESULT_TYPE, v: PANE_CLIPBOARD_VERSION, id: req.id, ok }, origin)
          } catch {
            /* frame mid-navigation — the pane's own timeout reports "not copied" */
          }
        }
        if (id !== activeIdRef.current || !hasGesture(frameEl)) {
          // Journaled, because the pane can only fall back silently: a refusal
          // here (most plausibly a slow image render outliving the click's
          // activation window) must leave evidence of which check said no.
          paneLog('clipboard-relay-refused', {
            id,
            activePane: id === activeIdRef.current,
            activation: Boolean(navigator.userActivation?.isActive),
            focusOnPane: document.activeElement === frameEl,
          })
          reply(false)
          return
        }
        // The same helpers a top-level copy uses; this document's policy allows
        // the clipboard, so they take their direct path here.
        const written = req.text !== undefined
          ? copyImageWithText(req.png, req.text)
          : copyImageToClipboard(Promise.resolve(req.png))
        void written.then(ok => {
          if (!ok) paneLog('clipboard-relay-write-failed', { id })
          reply(ok)
        })
      } else if (data.type === 'mc-embedded-boot') {
        // The pane's bundle EXECUTED (posted from main.tsx before React renders,
        // see EmbeddedHostBridge for the ready half). This line splits the one
        // failure the journal could not: a pane whose shell loaded (200,
        // cross-origin) but never announced readiness was either a bundle that
        // never ran (no `boot`) or an App that mounted and got stuck before the
        // bridge (a `boot` with no `ready`). Journal only, no state change --
        // except `script-error`, below.
        const stage = typeof data.stage === 'string' ? data.stage : 'unknown'
        const src = typeof data.src === 'string' ? safePaneUrl(data.src) : undefined
        paneLog('boot', { id, stage, src })
        if (stage === 'script-error') {
          // Posted by the pane's index.html shell (not its bundle, which never
          // ran): the entry <script type=module> fired `error`, i.e. some chunk
          // in its graph failed to FETCH. Whatever happens next, this pane is
          // NOT ready: it may have been (a ready pane reloads itself after a
          // bundle change and can land on a mid-swap 404), and a stale `ready`
          // keeps the load watchdog off and the error panel unreachable, so a
          // failed heal would leave a blank pane with no Retry. Retract first.
          // The one cause a reload cannot fix by itself is a 404 the desktop's
          // HTTP cache is replaying under this origin, so evict that origin's
          // cache and reload once. ONCE: a 404 the gateway is really serving
          // right now (dist/ mid-swap) would otherwise loop clear/reload
          // forever; after the one attempt the (now armed) watchdog surfaces
          // the error panel, and Retry re-opens the budget.
          dispatch(clearPaneReady(id))
          if (!scriptErrorHealsRef.current.has(id)) {
            scriptErrorHealsRef.current.add(id)
            paneLog('script-error-heal', { id, origin: e.origin })
            const cleared = clearPaneHttpCache(e.origin)
            const reload = () => setReloadSeq(prev => ({ ...prev, [id]: (prev[id] || 0) + 1 }))
            if (cleared) void cleared.then(reload, reload)
            else reload()
          }
        }
      } else if (data.type === 'mc-pane-online') {
        const online = data.online === true
        setPaneOnline(prev => (prev[id] === online ? prev : { ...prev, [id]: online }))
        // Back: ask for the tunnel status now instead of at the next poll.
        if (online) void queryClient.invalidateQueries({ queryKey: ['instances'] })
      } else if (data.type === 'mc-embedded-ready') {
        // The pane just (re)mounted and asked for the current model — send it now
        // rather than waiting for the next input-driven broadcast. Also record
        // readiness: this is the parent's only proof the pane actually loaded
        // (drives the loading overlay + load watchdog below).
        // NOTE: deliberately does NOT clear reactiveMintsRef — this fires on
        // mount, before the pane's first authenticated request, so it is no
        // evidence the token works. See MAX_REACTIVE_REMINTS.
        readsOfflineRef.current[id] = data.offlineReading === true
        dispatch(setPaneReady(id))
        paneLog('ready', { id })
        postModelToRef.current(id, true)
        // Distinct ack so the pane can stop re-announcing. Sent only here (after
        // readiness is recorded), never from the broadcast, so a late announce
        // can't revive readiness once this pane has been given up on.
        postAckToRef.current(id)
      } else if (data.type === 'mc-drag-gaps') {
        // The embedded pane relays the control-free spans of its header so the
        // host can re-add `-webkit-app-region: drag` there (the blanket marks
        // the whole iframe no-drag). Sanitize: finite, positive-width spans
        // only, capped so a malformed/hostile pane can't flood the render.
        const raw = Array.isArray((data as { gaps?: unknown }).gaps)
          ? ((data as { gaps: unknown[] }).gaps)
          : []
        const gaps: DragGap[] = []
        for (const g of raw) {
          if (!g || typeof g !== 'object') continue
          const x = Number((g as { x?: unknown }).x)
          const w = Number((g as { w?: unknown }).w)
          if (!Number.isFinite(x) || !Number.isFinite(w) || x < 0 || w <= 0) continue
          gaps.push({ x, w })
          if (gaps.length >= 32) break
        }
        setDragGaps(prev => ({ ...prev, [id]: gaps }))
      }
    }
    const onMessage = (e: MessageEvent) => {
      const data = e.data
      if (!data || typeof data !== 'object') return
      const portToId = currentPortToId()
      // Attribute by the SENDING WINDOW first (event.source === the pane iframe's
      // contentWindow), which a different pane cannot forge. This is the only
      // reliable key on the relay path, where every pane shares the hub origin so
      // event.origin cannot tell two panes apart. The origin is checked as a
      // second condition inside resolvePaneBySource (hub origin for a relay pane,
      // loopback port for a direct one). Fall back to the loopback-origin map only
      // when the source is not a known iframe -- it never is for a relay pane, and
      // for a direct pane the two agree.
      const id =
        resolvePaneBySource(
          e.source,
          e.origin,
          iframeRefs.current,
          portToId,
          (paneId: string) => isRelayPaneId(paneId),
        ) ?? resolveTunnelOrigin(e.origin, portToId)
      if (!id) {
        journalUnattributedPane(e.origin, data, portToId)
        return
      }
      if (isPanePortHello(data)) {
        // Answer only the window this parent mounted for that pane.
        const frame = iframeRefs.current.get(id)?.contentWindow
        if (frame && e.source === frame) panePortsRef.current.grant(id, frame, replyOrigin(id, e.origin), d =>
          handlePaneMessage(id, d, { source: frame, origin: isRelayPaneId(id) ? 'null' : e.origin }))
        return
      }
      handlePaneMessage(id, data, e)
    }
    window.addEventListener('message', onMessage)
    return () => window.removeEventListener('message', onMessage)
  }, [dispatch, refreshToken, canRefreshNow, currentPortToId, isRelayPaneId, replyOrigin, stopPaneCursorWatch, adoptChainedCrew, syncScrollTouch, queryClient])

  // Proactive refresh: when an embedded token passes REFRESH_AT_ELAPSED_FRAC of
  // its TTL, re-mint and reload that iframe ahead of the cap. Skips the active
  // tab so a reload never interrupts the pane in use (the reactive path above
  // covers the active tab). Driven by the 60s instances poll.
  useEffect(() => {
    const data = instancesQuery.data
    if (!data) return
    for (const inst of data.instances) {
      const id = inst.id
      if (!warm[id] || id === activeId) continue
      if (inst.status?.state !== 'connected') continue
      const remaining = inst.status?.token_ttl_remaining
      const total = tokenTtlTotalSeconds(inst.status, inst.ttl)
      if (typeof remaining !== 'number' || total <= 0) continue
      if (remaining > total * (1 - REFRESH_AT_ELAPSED_FRAC)) continue
      void refreshToken(id)
    }
  }, [instancesQuery.data, warm, activeId, refreshToken])

  // Retry connect from the in-pane error panel: re-mint a token and warm the
  // iframe. Idempotent on the backend (the tunnel is often already live after a
  // startup auto-reconnect), so this mainly restores the browser-side token.
  const connectMutation = useMutation({
    // The shared connect step writes the warm entry and journals the outcome
    // (via=retry). Retry can "succeed" as a request while warming nothing, and
    // the pane then reloads into the same stuck state — that case is the
    // `warm-declined` line the step emits.
    mutationFn: ({ id, rebuild, via = 'retry' }: { id: string; rebuild: boolean; via?: ConnectVia }) =>
      connectInstanceInto(dispatch, id, via, { rebuild }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['instances'] })
    },
  })
  // Leaving the crew this connect targeted drops its result, so an old refusal
  // is not shown again over a fresh state when the user comes back to it.
  const connectTargetRef = useRef<string | undefined>(undefined)
  connectTargetRef.current = connectMutation.variables?.id
  const resetConnect = connectMutation.reset
  useEffect(() => {
    if (connectTargetRef.current !== undefined && connectTargetRef.current !== activeId) resetConnect()
  }, [activeId, resetConnect])
  // Likewise once something else (a tab click, auto-connect) warms the crew a
  // failed connect named: the refusal is then older than what is on screen, and
  // must not hide a later load-timeout or status error. Error only: a pending
  // Retry writes its own warm entry before it settles.
  const failedId = connectMutation.isError ? connectMutation.variables?.id : undefined
  const failedWarm = failedId ? warm[failedId] : undefined
  const failedWarmAtErrorRef = useRef<{ id: string; conn: WarmConn | undefined } | null>(null)
  useEffect(() => {
    if (!failedId) { failedWarmAtErrorRef.current = null; return }
    const seen = failedWarmAtErrorRef.current
    if (!seen || seen.id !== failedId) { failedWarmAtErrorRef.current = { id: failedId, conn: failedWarm }; return }
    if (seen.conn !== failedWarm) resetConnect()
  }, [failedId, failedWarm, resetConnect])

  // Load watchdog + forced reload. `timedOut[id]` flips true when the active
  // pane's iframe has been loading for PANE_LOAD_TIMEOUT_MS without the
  // embedded SPA announcing readiness; the render below then swaps the black
  // pane for the error panel (which carries the tab strip, so the user is
  // never stranded). `reloadSeq[id]` is bumped by Retry to force an iframe
  // remount even when the backend returns the SAME cached port+token (identical
  // src would otherwise not reload a dead frame).
  // (`timedOut`, `reloadSeq` and `scriptErrorHealsRef` are declared up by
  // reactiveMintsRef: the relay listener above reaches them too.)
  // Live mirror of `timedOut` for `retry`, which must read the verdict at press
  // time without re-creating itself on every watchdog flip.
  const timedOutRef = useRef(timedOut)
  timedOutRef.current = timedOut
  const activeWarmConn = activeId ? warm[activeId] : undefined
  // Apply the INCOMING pane's chrome state at switch time. The store otherwise
  // keeps whatever the outgoing surface last reported — and a switch necessarily
  // happens from a peeked header (the tab bar lives on it), so it is `true` —
  // while the incoming pane, whose own state did not change, re-posts nothing.
  // Symptom fixed: traffic lights stranded visible over the new pane until its
  // next hover cycle. A pane with NO recorded report defaults to VISIBLE: remote
  // crews are independently versioned installs, so a pane that has never posted
  // mc-focus-chrome is most likely a pre-focus-mode version that renders its full
  // header unconditionally — defaulting it to hidden would strip the traffic
  // lights and drag strips out from under a header the user can see. A
  // focus-mode-aware pane's first report corrects the brief lights-flash; a
  // non-conforming pane keeps working chrome forever. Switching to LOCAL is
  // covered by shell/focus/focusChrome.ts's own writer (gated on activeInstanceId === null).
  useEffect(() => {
    // Only while focus mode is ON: off, chrome is unconditionally visible and
    // owned by the surfaces themselves (and the local writer in shell/focus/focusChrome.ts).
    if (activeId === null || !focusMode) return
    setFocusChromeVisible(paneChromeRef.current[activeId] ?? true)
  }, [activeId, focusMode])
  // Primitive deps for the watchdog effect (a fresh conn object identity on
  // every setWarm would defeat the dep comparison).
  const activeWarmPort = activeWarmConn?.port
  const activeReady = activeId ? !!ready[activeId] : true
  const activeSeq = activeId ? reloadSeq[activeId] || 0 : 0
  // In the desktop app's client-only mode a pane's port is forwarded on
  // demand, so its frame mounts (and its watchdog arms) only once the forward
  // has been tried. Never pending elsewhere (lib/paneForward.ts).
  const warmPorts = useMemo(() => Object.values(warm).map(w => w.port), [warm])
  const paneForwardPending = usePaneForwardPending(warmPorts)
  const activeForwardPending = activeWarmPort !== undefined && paneForwardPending(activeWarmPort)
  // (`nonLoopbackOrigin`, `paneRelayAvailable` and usePaneRelayCapability are
  // declared up near warmRef so the relay handles reach the earlier handlers.)
  const activeRelayMounted = paneRelayAvailable && !!activeId && !!warm[activeId]?.relayCapability

  // The watchdog's countdown is anchored to the identity of the LOAD — (id, port,
  // reloadSeq) — and NOT to the iframe src. A token re-mint also changes the src,
  // but the token is deliberately ABSENT from the deps below, so a re-mint neither
  // clears nor restarts the pending timer: it keeps ticking against the deadline
  // the load began with. That absence is the fix. Refreshes are rate-limited to
  // REFRESH_MIN_INTERVAL_MS, which is SHORTER than PANE_LOAD_TIMEOUT_MS, so while
  // the token WAS a dep a pane stuck in an `mc-auth-expired` -> re-mint loop
  // restarted a countdown-from-scratch every 10s and could never reach 15s.
  // Symptom: the loading overlay spun forever and the error panel — the only
  // affordance carrying Retry and the tab strip — could never surface, stranding
  // the user on a pane that looked merely slow. An explicit Retry or a real port
  // change is what legitimately restarts the clock. A re-mint that DOES load still
  // clears the verdict, because `activeTimedOut` additionally requires
  // `!activeReady`.
  useEffect(() => {
    if (!activeId || activeWarmPort === undefined || activeReady || activeForwardPending) return
    // A non-loopback dashboard origin cannot embed the loopback pane (CSP
    // frame-src), so with no relay frame mounted there is nothing to time out.
    // A relayed pane IS a mounted frame: its countdown starts when its
    // capability lands, so a relay error page that never announces readiness
    // still reaches the error panel and its Retry.
    if (nonLoopbackOrigin && !activeRelayMounted) return
    const id = activeId
    const port = activeWarmPort
    // The countdown STARTING is journaled too, not only its expiry. A pane that
    // shows "loading" forever without ever producing `load-timeout` is a pane
    // whose watchdog never armed — because this effect saw `activeReady` as
    // true while the overlay used a different verdict, or because it re-armed
    // in a loop — and the absence of an arm line is what says so.
    paneLog('watchdog-armed', { id, port, seq: activeSeq })
    const t = window.setTimeout(() => {
      setTimedOut(prev => (prev[id] ? prev : { ...prev, [id]: true }))
      // `frame` is the verdict: `cross-origin` means the pane really loaded the
      // tunnel URL and then failed to announce readiness, while `about:blank`
      // means it never navigated at all and no crew bundle could ever have run.
      paneLog('load-timeout', {
        id,
        port,
        seq: activeSeq,
        afterMs: PANE_LOAD_TIMEOUT_MS,
        frame: frameDocumentState(iframeRefs.current.get(id)),
      })
    }, PANE_LOAD_TIMEOUT_MS)
    return () => window.clearTimeout(t)
  }, [activeId, activeWarmPort, activeSeq, activeReady, nonLoopbackOrigin, activeRelayMounted, activeForwardPending])

  // After a load timeout, ask whether THIS browser can reach the pane's port at
  // all (utils/panePortProbe.ts). The tunnel's `connected` is measured on the
  // gateway host, so when the dashboard is reached through a forward of its own
  // port only, nothing listens on the pane port on the browser's machine and the
  // timeout is otherwise all the user sees. One probe per LOAD, keyed like the
  // watchdog (id, port, Retry count), so Retry probes again and a re-mint does not.
  const activeLoadKey = activeId && activeWarmPort !== undefined ? `${activeId}|${activeWarmPort}|${activeSeq}` : ''
  const activeTimedOutNow = activeId !== null && !!timedOut[activeId] && !activeReady
  const probeHost = window.location.hostname
  const portProbeable = !nonLoopbackOrigin && canProbePanePort(probeHost)
  const [portProbe, setPortProbe] = useState<{ load: string; verdict: PanePortProbe } | null>(null)
  useEffect(() => {
    if (!activeTimedOutNow || !portProbeable || !activeLoadKey || activeWarmPort === undefined) return
    let cancelled = false
    const load = activeLoadKey
    const url = panePortUrl(probeHost, activeWarmPort)
    void probePanePort(url).then(verdict => {
      if (cancelled) return
      paneLog('port-probe', { id: activeId, port: activeWarmPort, verdict })
      setPortProbe({ load, verdict })
    })
    return () => { cancelled = true }
  }, [activeTimedOutNow, portProbeable, activeLoadKey, activeWarmPort, activeId, probeHost])
  const portProbeResult = portProbe && portProbe.load === activeLoadKey ? portProbe.verdict : undefined
  // Pending while a probe for the current timed-out load has not answered yet.
  const portProbePending = activeTimedOutNow && portProbeable && portProbeResult === undefined
  // Only a refused/reset connection counts; a timed-out probe proves nothing.
  const panePortUnreachable = activeTimedOutNow && portProbeResult === 'unreachable'
  // Every crew's pane port, for one forward line that runs beside the user's
  // existing dashboard forward. The dashboard port is left out: the browser
  // sees only its LOCAL end (`ssh -L 8777:localhost:5476` reads as 8777), so a
  // same-number forward for it would aim at the wrong gateway port. A Fargate
  // crew has no pane, so it has no port here.
  const forwardPorts = useMemo(() => (instancesQuery.data?.instances ?? [])
    .filter(i => i.connection_method !== 'fargate')
    .map(i => i.status?.local_port ?? i.local_port)
    .filter((p): p is number => typeof p === 'number' && p > 0)
    .sort((a, b) => a - b), [instancesQuery.data])

  // See iframeRefCallbacks: the callback is created once per id and reused
  // across renders, so React invokes it only on a real attach/detach. It reads
  // the reload seq through a ref because a closure over `reloadSeq` state would
  // force a new identity per change -- exactly the churn this avoids; Retry
  // remounts via the element KEY, which detaches and re-attaches for real, so
  // the seq journaled at attach time is already the new one.
  const reloadSeqRef = useRef(reloadSeq)
  reloadSeqRef.current = reloadSeq
  const iframeRefFor = useCallback((id: string) => {
    let cb = iframeRefCallbacks.current.get(id)
    if (!cb) {
      cb = (el: HTMLIFrameElement | null) => {
        if (el) {
          iframeRefs.current.set(id, el)
          // The mount is the moment the src is committed to a live frame.
          // An empty `src` here means srcFor found no warm entry, which is
          // the one way the pane can end up parked on about:blank forever.
          paneLog('iframe-mounted', {
            id,
            port: warmRef.current[id]?.port,
            seq: reloadSeqRef.current[id] || 0,
            src: safePaneUrl(el.getAttribute('src')),
          })
        } else {
          iframeRefs.current.delete(id)
          paneLog('iframe-unmounted', { id })
        }
      }
      iframeRefCallbacks.current.set(id, cb)
    }
    return cb
  }, [])

  const retry = useCallback(
    (id: string) => {
      const frame = frameDocumentState(iframeRefs.current.get(id))
      // A watchdog verdict on a document that DID navigate is the one case a
      // plain reconnect cannot fix: the tunnel answers every probe, so the
      // idempotent connect returns the same forwarder, and the pane reloads
      // into the same stalled module graph (one hashed-chunk stream that never
      // finishes over that TCP path). Ask the gateway to rebuild the tunnel —
      // a new forwarder on a different local port (the freed one is excluded
      // from the allocation) — so the reload rides neither the stalled stream
      // nor whatever may be wrong with the old port. A pane
      // that never navigated (`about:blank`) or whose connect itself failed
      // keeps the cheap path: there is no stalled stream to escape.
      const rebuild = !!timedOutRef.current[id] && frame === 'cross-origin'
      const port = warmRef.current[id]?.port
      // Clear the stale verdict and force a reload even if the re-mint returns
      // an identical token (setWarm would be a no-op for the iframe src).
      paneLog('retry', {
        id,
        port,
        frame,
        rebuild: rebuild || undefined,
      })
      const proceed = () => {
        setTimedOut(prev => ({ ...prev, [id]: false }))
        setReloadSeq(prev => ({ ...prev, [id]: (prev[id] || 0) + 1 }))
        // An explicit user press is a fresh start: re-open the reactive budget so
        // a pane that recovers on the next token can still self-heal afterwards,
        // and the one-shot script-error heal likewise.
        reactiveMintsRef.current.delete(id)
        scriptErrorHealsRef.current.delete(id)
        connectMutation.mutate({ id, rebuild }, {
          // A relayed pane's capability is bound to the forward it was minted
          // for, and a rebuild replaces that forward, so carrying it over would
          // reload the pane into 404s. Retry is the person starting over: once
          // the forward is back, drop the old capability so a new one is minted.
          onSuccess: () => {
            if (warmRef.current[id]?.relayCapability) reconnectRelayPane(id)
          },
        })
      }
      // Desktop only: evict this origin's HTTP cache BEFORE the reload, so a
      // chunk 404 the cache is replaying (the failure a tunnel rebuild cannot
      // reach) is re-fetched rather than replayed again. Resolves fast (one IPC
      // round-trip) and the reload proceeds whatever it answers. A pane that
      // never navigated has no port to name and nothing cached to evict.
      const cleared = typeof port === 'number' ? clearPaneHttpCache(paneOriginFor(port)) : null
      if (cleared) void cleared.then(proceed, proceed)
      else proceed()
    },
    [connectMutation, reconnectRelayPane],
  )

  // K-cap eviction drops only the least-recently-used non-active *warm iframe*
  // to free memory — it does NOT disconnect the tunnel or clear was_connected,
  // so the tab persists and re-warms instantly on next click. Tabs are removed
  // only by an explicit disconnect (InstancesPanel), never by eviction.
  useEffect(() => {
    const ids = Object.keys(warm)
    if (ids.length <= warmCap) return
    // A relayed pane (drafts only in its opaque document) is the last victim; the cap
    // still holds, so a set of only relayed panes drops the least recent of them.
    const candidates = [...mru].reverse().filter(id => id !== activeId && warm[id])
    const victim = candidates.find(id => !warm[id]?.relayCapability) ?? candidates[0]
    if (victim) {
      // Journaled because eviction is the one teardown the user never asked
      // for: the tab stays, the tunnel stays, only the iframe goes — and the
      // next click re-warms it as a brand-new load. Without this line a pane
      // that was evicted and then failed to re-warm reads, in the log, like a
      // pane that never had a problem until it suddenly did.
      paneLog('evict', { id: victim, port: warm[victim]?.port, warmCount: ids.length, cap: warmCap })
      dispatch(removeWarm(victim))
    }
  }, [warm, warmCap, mru, activeId, dispatch])

  // Drop the per-pane load facts of a pane that is no longer warm. Both the
  // reactive budget and the timed-out verdict describe ONE load of ONE
  // connection; the connection they describe is gone (K-cap eviction above, an
  // explicit disconnect from InstancesPanel, a crew deleted), and the next
  // warm is a new load rather than a continuation of the dead one. Retry was
  // the only thing clearing either, and a re-warm is precisely the path that
  // does not go through Retry — so without this an exhausted-then-evicted pane
  // comes back with its budget already spent and its verdict already latched,
  // and renders "Pane failed to load" before its fresh iframe has had a chance
  // to load at all, having minted nothing. Keyed on `warm` because that is the
  // one signal every teardown path shares, whoever dispatched it.
  useEffect(() => {
    for (const id of reactiveMintsRef.current.keys()) {
      if (!warm[id]) reactiveMintsRef.current.delete(id)
    }
    setTimedOut(prev => {
      const stale = Object.keys(prev).filter(id => prev[id] && !warm[id])
      if (stale.length === 0) return prev
      const next = { ...prev }
      for (const id of stale) delete next[id]
      return next
    })
  }, [warm])

  // Restore the pane this WINDOW showed before a reload (#22680). activeId is
  // store-only, so without this every reload landed on Local. The id lives in
  // sessionStorage (see activePaneMemory): a reload keeps it, a new window
  // starts empty and opens on Local. Decided once, on the first poll, because
  // only then can the id be checked against the switcher: a crew that is gone
  // (deleted, disconnected, no longer a tab) falls back to Local. A pick the
  // user made before that poll answered wins over the stored one (a crew deep
  // link, native or on the address, arriving first clears the stored id:
  // lib/crewDeepLink.ts). The connect
  // goes through the viewport's own connectMutation (the one Retry and the
  // panel use), with the same condition as a tab click: no warm iframe yet, or
  // the listed status is not connected. Its error and pending state reach the
  // panel, and its success refetches the list like a Retry does.
  // Embedded panes never poll (`enabled: !embedded`), so they never restore.
  const connectMutate = connectMutation.mutate
  const restoredIdRef = useRef<string | null>(null)
  const [paneRestored, setPaneRestored] = useState(false)
  useEffect(() => {
    const data = instancesQuery.data
    if (!data || paneRestored) return
    setPaneRestored(true)
    const id = recallActivePane()
    if (!id || activeIdRef.current !== null) return
    if (!visibleInstanceTabs(data.instances, warmRef.current).some(i => i.id === id)) {
      paneLog('restore-skipped', { id, reason: 'not-in-switcher' })
      return
    }
    restoredIdRef.current = id
    paneLog('restore-active', { id })
    dispatch(setActiveId(id))
    const listed = data.instances.find(i => i.id === id)
    if (!warmRef.current[id] || listed?.status?.state !== 'connected') {
      connectMutate({ id, rebuild: false, via: 'select' })
    }
  }, [instancesQuery.data, paneRestored, dispatch, connectMutate])
  // Write only after the restore decision: the first render's activeId is the
  // store default (Local), and writing it would erase the id before it is read.
  // A crew that failed the check above writes Local here, so a stale id is
  // dropped rather than retried on every reload.
  useEffect(() => {
    if (embedded || !paneRestored) return
    rememberActivePane(activeId)
  }, [embedded, paneRestored, activeId])

  // Auto-warm on load: after the first instances poll, pre-mount every
  // currently-connected instance's iframe (up to the warm cap) so panes are
  // instantly usable after a gateway restart + page reload — the user never has
  // to click to re-establish a connection. We deliberately do NOT change
  // activeId: the warmed iframes sit hidden and ready. The one pane a reload
  // brings back to the front is chosen by the restore effect above, not here,
  // and it is skipped below because the restore's own connect warms it. Down
  // instances are skipped (they stay sticky error
  // tabs); this runs once per mount. warmRef avoids re-firing on warm changes.
  //
  // Staggered, not simultaneous. Each warm mounts an iframe that immediately
  // pulls a ~4 MB module graph (~240 hashed chunks) over a just-opened SSH
  // tunnel, and the tunnels themselves were raised seconds earlier by the
  // auto-connect fan-out. Four panes cold-loading in the same second is the
  // exact condition under which one stream stalled and its pane never
  // finished loading (see pane-asset-journal in the desktop shell). One warm
  // per AUTO_WARM_STAGGER_MS keeps the loads sequential enough that a single
  // tunnel's first bytes are not competing with three others' bulk transfer.
  // The user's active pane is never delayed by this: it is warmed by the
  // select path, not here.
  const autoWarmTimersRef = useRef<number[]>([])
  useEffect(() => () => { for (const t of autoWarmTimersRef.current) window.clearTimeout(t) }, [])
  const didAutoWarmRef = useRef(false)
  useEffect(() => {
    const data = instancesQuery.data
    if (!data || !warmSet || didAutoWarmRef.current) return
    didAutoWarmRef.current = true
    const room = Math.max(0, warmCap - Object.keys(warmRef.current).length)
    if (room <= 0) return
    // Only crews in the warm set: one outside it would be dropped again at once (useCrewWarmKeeper).
    const candidates = data.instances
      .filter(i => i.status?.state === 'connected' && !warmRef.current[i.id] && i.id !== restoredIdRef.current)
      .filter(i => warmSet.ssh.includes(i.id))
      .slice(0, room)
    // Timers live in a ref and are cleared only on unmount: this effect re-runs
    // on every instances poll (its deps include the query data), and a cleanup
    // returned from it would cancel the pending warms after the first poll
    // while the once-only guard above stops them from ever being re-armed.
    //
    // The delay opens a window the immediate fan-out never had: the user can
    // disconnect a crew before its timer fires. That race is closed on the
    // gateway, not here: autoWarm asks for a connected-only connect, which the
    // manager evaluates under the same lock disconnect holds, so a late warm
    // is declined (`warm-declined`) rather than re-opening the tunnel. The one
    // thing worth checking client-side is whether something else (a click)
    // already warmed the pane meanwhile — then the warm is simply redundant.
    autoWarmTimersRef.current = candidates.map((inst, i) =>
      window.setTimeout(() => {
        if (warmRef.current[inst.id]) {
          // This point-in-time guard catches a pane already warmed by the time
          // the timer fires; it cannot catch an auto-warm racing a still-settling
          // auto-connect on the same load. That residual race is handled at the
          // reducer: `connectInstanceInto` writes the warm entry with
          // `keepTokenIfPortUnchanged`, so a second warm path on an unchanged
          // port keeps the mounted token rather than reloading the pane. Keep the
          // fix there, not here.
          paneLog('auto-warm-skipped', { id: inst.id, index: i, alreadyWarm: true })
          return
        }
        if (i > 0) paneLog('auto-warm-staggered', { id: inst.id, index: i, delayMs: i * AUTO_WARM_STAGGER_MS })
        void autoWarm(inst.id)
      }, i * AUTO_WARM_STAGGER_MS),
    )
  }, [instancesQuery.data, warmSet, warmCap, autoWarm])

  const warmIds = useMemo(() => Object.keys(warm), [warm])
  // The src a pane was LOADED with, per id. The last-chat hint is read once per
  // load (port, token, Retry count); re-reading it on every render would change
  // the src, and a new src reloads the pane.
  const srcCacheRef = useRef<Record<string, { load: string; src: string }>>({})
  const srcFor = useCallback(
    (id: string) => {
      const w = warm[id]
      if (!w) { delete srcCacheRef.current[id]; return '' }
      // The capability is in the load key so minting one (relay path) re-derives
      // the src and reloads the pane onto the relay URL. A relay URL carries
      // neither port nor token, so neither changing may reload a relayed pane.
      const load = `${w.relayCapability ? '' : `${w.port}|${w.token}`}|${w.relayCapability || ''}|${reloadSeq[id] || 0}`
      const cached = srcCacheRef.current[id]
      if (cached?.load === load) return cached.src
      // A pane kept on screen while offline gets a new credential on reconnect.
      // On the same port and with no Retry asked for, the document it holds
      // stays: the load key moves on, the src does not.
      if (cached && keptOfflineRef.current[id] && !w.relayCapability
        && cached.load.startsWith(`${w.port}|`) && cached.load.endsWith(`||${reloadSeq[id] || 0}`)) {
        srcCacheRef.current[id] = { load, src: cached.src }
        keptAbsorbedRef.current[id] = true
        return cached.src
      }
      // Loopback path: use the parent dashboard's OWN hostname (not a hardcoded
      // 127.0.0.1) so the iframe is same-site with the parent and SameSite=Lax auth
      // cookies ride its subrequests. The scheme stays http: the gateway binds
      // plain http on the SSH-forwarded loopback port, and http://127.0.0.1 /
      // http://localhost are trustworthy origins the browser exempts from
      // mixed-content blocking even under an https parent. A non-loopback origin
      // reaches here only on the relay path below (a capability is minted and the
      // pane mounts); without the relay it is not mounted (see paneRelayAvailable).
      const hint = readPaneSlot(id)
      // On a non-loopback origin with the relay on and a capability minted, the
      // pane loads from the hub's OWN origin under the capability prefix (no token;
      // the hub holds the remote session itself). Otherwise it loads from the
      // loopback forward port exactly as before -- byte-identical on loopback.
      const src = paneRelayAvailable && w.relayCapability
        ? relayPaneUrl({ capability: w.relayCapability, slot: hint || undefined })
        : loopbackPaneUrl(window.location.hostname, { port: w.port, token: w.token, slot: hint || undefined })
      srcCacheRef.current[id] = { load, src }
      return src
    },
    [warm, reloadSeq, paneRelayAvailable],
  )

  // Build the switcher model relayed to the embedded pane `id`: the full tab
  // list (same rule as the local inline bar), which tab is active, this pane's
  // OWN tunnel status (for its readout capsule), and the platform insets.
  const buildModelFor = useCallback(
    (id: string) => {
      const insts = instancesQuery.data?.instances ?? []
      // Ordered as a tree, exactly as the local bar orders it, so a pane's own
      // switcher shows the same shape the window's does. A pane cannot derive
      // this: it never sees the host's registry.
      const tabs = chainRows(visibleInstanceTabs(insts, warm), insts).map(
        ({ inst: i, depth, parentName, reachable, brokenAt }) => ({
          id: i.id,
          name: i.name,
          // The machine the row names, as the local bar picks it: an SSM crew has
          // no ssh_host. The key keeps its old name because a pane reads it.
          sshHost: usesSsmTransport(i) ? i.ssm_target : i.ssh_host,
          state: i.status?.state,
          unread: unread[i.id] || 0,
          depth,
          reachable,
          pathName: parentName
            ? i18nT('components.instanceTabBar.chain_via', { via: parentName, name: i.name })
            : '',
          pathParent: parentName,
          brokenAt,
          transport: i.connection_method === 'fargate' ? 'fargate' as const : usesSsmTransport(i) ? 'ssm' as const : 'ssh' as const,
          icon: crewIconOf(crewIcons, i.id),
        }),
      )
      const selfInst = insts.find(i => i.id === id)
      const self = selfInst
        ? {
            state: selfInst.status?.state,
            ttlRemaining: selfInst.status?.token_ttl_remaining,
            ttlTotal: tokenTtlTotalSeconds(selfInst.status, selfInst.ttl),
          }
        : null
      return {
        type: 'mc-host-model', v: 1, tabs, activeId, self, macInset, winInset, linuxInset, focusMode,
        ...(winCaptionReserve ? { winCaptionReserve } : null),
        electron: isElectron,
        // Array, not the Set itself: structured clone rejects a Set across this
        // boundary in some engines and the receiver validates element-wise anyway.
        pinnedCrews,
        // Desktop only: a browser could open the pick only as a pop-up, which a
        // message from the pane is not allowed to start.
        // Only to the pane in front, the one whose switcher is on screen.
        relayCrews: relayPaneBridge() && id === activeId ? paneRelayCrews(relayCrews, relayTabs, relayActive) : [],
        // Its switcher says so too: the top bar's notice is hidden behind the pane.
        relayCrewsFailed: !!relayPaneBridge() && id === activeId && relayCrewsFailed,
        stableOrder,
        crewActions: true,
        chatCompleteNotify,
        // This host performs image copies for the pane (mc-clipboard-image).
        // Advertised so a pane relays only to a host that will answer.
        clipboardRelay: PANE_CLIPBOARD_VERSION,
        // This host serves /popout/crew, the window a desktop pane's pop-out opens.
        crewPopout: CREW_POPOUT_VERSION,
      }
    },
    [instancesQuery.data, warm, unread, activeId, macInset, winInset, linuxInset, winCaptionReserve, focusMode, pinnedCrews, crewIcons, relayCrews, relayCrewsFailed, relayTabs, relayActive, stableOrder, chatCompleteNotify],
  )

  // Post the model into one embedded pane, addressed to its exact origin (never
  // '*') so it can't leak to an unexpected frame: the hub origin for a relay
  // pane, the loopback port for a direct one (paneTargetOrigin).
  const postModelTo = useCallback(
    (id: string, newDocument = false) => {
      const el = iframeRefs.current.get(id)
      const w = warm[id]
      if (!el?.contentWindow || !w) return
      const origin = paneTargetOrigin(id, w.port)
      // A frame still on about:blank inherits THIS origin, so the post below is
      // rejected with a target-origin mismatch. Chromium reports that as a
      // console error rather than an exception, so the catch cannot see it —
      // journal the frame's state here instead. The post is still attempted:
      // this is instrumentation, and skipping on a mis-read would break a
      // delivery that would have worked.
      const frame = frameDocumentState(el)
      if (frame !== 'cross-origin') paneLog('post-model-undeliverable', { id, origin, frame })
      // The old document's port is dead; this model reaches the new one by `postMessage`.
      if (newDocument) panePortsRef.current.close(id)
      try {
        panePortsRef.current.send(id, el.contentWindow, buildModelFor(id), origin)
      } catch (err) {
        /* frame mid-navigation — the next broadcast / ready ping retries */
        paneLog('post-model-threw', { id, origin, frame, error: (err as Error)?.message || 'unknown' })
      }
    },
    [warm, buildModelFor, paneTargetOrigin],
  )
  postModelToRef.current = postModelTo

  // Acknowledge a pane's readiness announce, addressed to its exact loopback
  // origin like the model post. A dedicated message (not a model) so the pane
  // can distinguish "the parent recorded my readiness" from an ordinary model
  // broadcast — the pane stops re-announcing only on this. A dropped ack (frame
  // mid-navigation) is harmless: the pane's next re-announce re-triggers it.
  const postAckTo = useCallback(
    (id: string) => {
      const el = iframeRefs.current.get(id)
      const w = warm[id]
      if (!el?.contentWindow || !w) return
      const origin = paneTargetOrigin(id, w.port)
      try {
        el.contentWindow.postMessage({ type: 'mc-embedded-ack', v: 1 }, origin)
      } catch {
        /* frame mid-navigation — the pane's next re-announce re-triggers this */
      }
    },
    [warm, paneTargetOrigin],
  )
  postAckToRef.current = postAckTo
  instancesRef.current = instancesQuery.data?.instances ?? []

  // Broadcast the model to every warm pane whenever any input changes (active
  // tab, tunnel status, unread, inset). Cheap: each post is a structured clone
  // to a loopback frame.
  useEffect(() => {
    for (const id of Object.keys(warm)) postModelTo(id)
  }, [warm, activeId, unread, macInset, winInset, linuxInset, winCaptionReserve, instancesQuery.data, postModelTo, pinnedCrews, crewIcons, stableOrder, chatCompleteNotify])

  // Keep warm iframes mounted across Local<->remote switches (hide-not-unmount).
  // Also render when the active tab is a remote instance with no warm iframe
  // ((re)connecting or down) so we can show the in-pane panel instead of a blank
  // pane. Bail only when there is nothing to show, or when embedded.
  const activeInst = activeId ? instancesQuery.data?.instances.find(i => i.id === activeId) : undefined
  // Surface the in-pane panel when the active tab has no warm iframe (down /
  // reconnecting) OR when it has a stale warm entry whose live tunnel is no
  // longer connected. Without the status check a mid-session drop would leave a
  // dead iframe on screen with no error/Retry affordance.
  // A MISSING activeInst (instances query still loading / refetching, or not yet
  // in the results) is treated as "no evidence of disconnection" so we never
  // flash the panel over a perfectly healthy warm iframe.
  const activeLive = !activeInst || activeInst.status?.state === 'connected'
  // Watchdog verdict for the active pane: only meaningful while it has still
  // not announced readiness (a late `mc-embedded-ready` clears the alarm).
  const activeTimedOut = activeId !== null && !!timedOut[activeId] && !activeReady
  // A non-loopback origin with a remote tab active takes the dedicated card
  // (below) rather than the loading/error panel, and suppresses the iframe mount
  // so the watchdog never arms -- UNLESS the relay is serving this pane. With the
  // pane relay on, the active tab's pane mounts through the hub origin once its
  // capability is minted, so the card yields to it; it still stands while the
  // relay is off, or before a capability is minted, to say what to do.
  const activeHasRelayPane =
    paneRelayAvailable && activeId !== null && !!warm[activeId]?.relayCapability
  const activeRelayMintError = paneRelayAvailable && activeId !== null ? warm[activeId]?.relayMintError : undefined
  const showNonLoopbackCard = nonLoopbackOrigin && activeId !== null && !activeHasRelayPane && !activeRelayMintError
  // `showPanel`/`showLoading` keep the plain derivation the gates below read —
  // the empty-warm early return and the `showLoading` overlay both depend on
  // `showPanel`, so the card must not zero it. The card instead wins at render
  // time: its JSX branch fires on `showNonLoopbackCard`, and the two overlay
  // branches carry `&& !showNonLoopbackCard` so neither paints over it.
  // A pane that has shown its page keeps it while the tunnel is down: the page
  // says it is offline itself, keeps its transcript readable and its draft, and
  // refuses writes (lib/offlineReading). The panel stays for a pane that never
  // loaded, or whose load timed out, where there is nothing to read.
  // Only a page that announced it reads offline (EmbeddedHostBridge) is kept: an
  // older crew's page covers itself with a local-gateway notice, so it still gets
  // the panel. The kept pane carries the panel's error and tunnel Retry in a card.
  const keepOfflinePane = activeId !== null && !!warm[activeId] && !activeLive && !activeTimedOut
    && activeReady && !!readsOfflineRef.current[activeId]
  const showPanel = activeId !== null && (!warm[activeId] || !activeLive || activeTimedOut) && !keepOfflinePane
  // The src the kept page was loaded from: a re-mint that keeps it (srcFor) has
  // not reloaded anything, and this is how that is told from a new src.
  if (activeId && keepOfflinePane && srcCacheRef.current[activeId]) keptOfflineRef.current[activeId] = srcCacheRef.current[activeId].src
  // The card over a kept pane: the tunnel is not connected and the pane does
  // not yet say it is back.
  const showKeptCard = keepOfflinePane && activeId !== null && paneOnline[activeId] !== true
  // Loading overlay: the active pane is warm and the backend says connected,
  // but the embedded SPA hasn't announced readiness yet. Without this the
  // window between Retry succeeding (setWarm) and the remote SPA rendering its
  // embedded switcher is a black pane with NO tabs — the local header is
  // display:none while a remote tab is active, so the user would be stranded.
  const showLoading = !showPanel && activeId !== null && !!warm[activeId] && !activeReady
  useFrontPaneKeyboard(iframeRefs, activeId, activeReady && !showPanel && !showNonLoopbackCard && !activeRelayMintError)
  // Journal the failure this panel is about to show, so its hand-off carries the
  // diagnosis ladder instead of the one sentence on screen. Recorded here rather
  // than by the API client because the panel's evidence arrives on a SUCCESSFUL
  // poll: `status.error` and the ladder verdict ride a 200, and the auto-warm
  // connect that failed earlier swallowed its own rejection. Placed above the
  // early return below so the hook order cannot depend on what is warm.
  // The report the panel's hand-off carries. Held in state because producing it
  // journals, and passed as an object so the prompt is bound to THIS crew rather
  // than to whichever crew last journaled the same sentence.
  const [panelReport, setPanelReport] = useState<ErrorReport | null>(null)
  useEffect(() => {
    if (!activeId) return
    const inst = instancesQuery.data?.instances.find(i => i.id === activeId)
    // A connect in flight is not a failure. Without this the transient
    // `connecting` state would journal as its own distinct signature, so every
    // Retry would leave a phantom entry between the real ones.
    if (inst?.status?.state === 'connecting') return
    // Wait for the port probe (a few seconds at most) so the timeout is
    // journaled once, with its verdict, instead of once before and once after.
    if (showPanel && portProbePending) { setPanelReport(null); return }
    const port = warm[activeId]?.port
    setPanelReport(reportInstanceFailure({
      id: activeId,
      name: inst?.name || activeId,
      transport: inst?.connection_method === 'ssm' ? 'ssm' : 'ssh',
      // With the panel down the pane is healthy, so pass no status: the recorder's
      // no-failure path is what clears its de-dup signature, and gating this call
      // on `showPanel` would make that branch unreachable — leaving the signature
      // standing after recovery so a later identical failure is suppressed.
      status: showPanel || keepOfflinePane ? inst?.status : undefined,
      stage: activeTimedOut ? 'pane_load' : 'connect',
      // The watchdog case has no backend error string at all — the tunnel claims
      // connected while the pane never loaded — so name that state explicitly
      // rather than journaling nothing for the one failure with no visible cause.
      // A refused connect from any path (auto-connect, a tab click) is the
      // panel's message when the status carries none, so it journals too.
      fallbackMessage: showPanel && activeTimedOut
        ? (panePortUnreachable && port !== undefined
            ? panePortUnreachableMessage(port, forwardPorts)
            : i18nT('components.instancesViewport.pane_failed_to_load'))
        : (showPanel || keepOfflinePane ? activeConnectError : ''),
      unreachablePanePort: showPanel && panePortUnreachable && port !== undefined
        ? { host: probeHost, port }
        : undefined,
    }))
  }, [showPanel, keepOfflinePane, activeId, activeTimedOut, instancesQuery.data, portProbePending, panePortUnreachable, warm, probeHost, forwardPorts, activeConnectError])
  // A kept pane whose page is back and whose tunnel reads connected again is an
  // ordinary pane: a later credential refresh reloads it as usual.
  useEffect(() => {
    for (const id of Object.keys(keptOfflineRef.current)) {
      // A re-mint drops the pane's readiness (setWarm: a new token reloads), but
      // srcFor held this one's src, so its document never left: it is still ready.
      const frame = iframeRefs.current.get(id)
      const held = keptOfflineRef.current[id]
      if (!readyMap?.[id] && frame && frame.getAttribute('src') === held && srcCacheRef.current[id]?.src === held) {
        dispatch(setPaneReady(id))
        continue
      }
      const live = instancesQuery.data?.instances.find(i => i.id === id)?.status?.state === 'connected'
      // Only once the reconnect's re-mint has landed: the tunnel and the pane's
      // socket are back before it, and clearing earlier lets it reload the page.
      // shortcut: a reconnect that re-mints the same token leaves the mark set, so a
      // later same-port token refresh also keeps the document (it authenticates by
      // cookie); clear on a mint outcome from connectInstanceInto if that matters.
      if (live && paneOnline[id] && readyMap?.[id] && keptAbsorbedRef.current[id]) {
        delete keptOfflineRef.current[id]
        delete keptAbsorbedRef.current[id]
      }
    }
  }, [paneOnline, instancesQuery.data, readyMap, warm, dispatch])
  if (embedded || (warmIds.length === 0 && !showPanel && !showNonLoopbackCard)) return null

  const nameFor = (id: string) =>
    instancesQuery.data?.instances.find(i => i.id === id)?.name || id

  const panelState = activeInst?.status?.state
  const panelConnecting =
    (connectMutation.isPending && connectMutation.variables?.id === activeId) ||
    panelState === 'connecting'
  // The Retry's own rejection used to reach only `paneLog`: the panel kept
  // showing the LIST's last status.error (or nothing) while the connect that
  // just failed said something newer. The mutation's error for THIS crew wins
  // while it is the latest thing that happened.
  const connectFailure = connectMutation.isError && connectMutation.variables?.id === activeId
    ? (errMessage(connectMutation.error) || i18nT('components.instancesViewport.connection_error'))
    : ''
  const panelError = connectFailure || activeInst?.status?.error || activeConnectError || activeInst?.status?.diagnosis?.reason || ''

  // Draggable title-bar strip for the loading/error overlays. On frameless
  // macOS the window is dragged SOLELY by `-webkit-app-region: drag`
  // host-drag-strips (the per-pane strips above are gated off once an overlay
  // is up), and each overlay's opaque `bg-bg` cover plus the still-mounted
  // iframe otherwise leave the top band with no draggable region — so the
  // window can't be moved while a pane is connecting or shows a connection
  // error. Mirror the per-pane strips: lay one across the top of each overlay,
  // clipped clear of the Windows/Linux caption controls at the right edge (a
  // drag strip over Close would drag the window instead of clicking it). The
  // injected `button/a/[role=button]/[tabindex] { -webkit-app-region: no-drag }`
  // rule keeps the InstanceTabBar switcher, the Retry button, the ErrorNotice
  // and the SettingsLink clickable under the strip. Computed once and reused in
  // both overlays below. Precedent: App.tsx's `focus-mac-drag-strip`.
  const overlayDragStrip = isElectron
    ? (() => {
        const rightBound = isWinElectron
          ? Math.max(0, window.innerWidth - winDragReserve)
          : isLinuxFramelessElectron
            ? Math.max(0, window.innerWidth - LINUX_CAPTION_CONTROLS_WIDTH)
            : Number.POSITIVE_INFINITY
        const width = Math.min(window.innerWidth, rightBound)
        if (width < 1) return null
        return <div aria-hidden data-testid="overlay-drag-strip" className="host-drag-strip" style={{ left: 0, width }} />
      })()
    : null

  return (
    <div
      className="absolute inset-0 bg-bg"
      style={{ display: activeId === null ? 'none' : 'block', zIndex: 1 }}
    >
      {/* On a non-loopback origin the browser cannot reach the loopback forward
          port, so the pane mounts only on the relay path -- and only once a
          capability is minted for it (srcFor then returns the hub-origin relay
          URL). Without the relay, no iframe is mounted: a doomed loopback frame
          would only arm the 15s watchdog and end at a "tunnel looks connected"
          error, and the card below says what to do instead. On a loopback origin
          every warm pane mounts exactly as before. */}
      {warmIds
        .filter(id => !paneForwardPending(warm[id].port))
        .filter(id => !nonLoopbackOrigin || (paneRelayAvailable && !!warm[id].relayCapability))
        .map(id => (
        // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- onLoad is a document-load lifecycle hook: it posts the model handshake once the pane's document exists. Not a user interaction, and nothing here needs a keyboard path — the pane's own SPA owns focus once loaded.
        <iframe
          // reloadSeq in the key forces a remount (= reload) on Retry even when
          // the re-minted src is byte-identical to the dead frame's.
          key={`${id}:${reloadSeq[id] || 0}`}
          ref={iframeRefFor(id)}
          title={nameFor(id)}
          src={srcFor(id)}
          // A relayed pane is on the hub origin: keep the frame opaque too (see RELAY_PANE_SANDBOX).
          sandbox={paneRelayAvailable && warm[id].relayCapability ? RELAY_PANE_SANDBOX : undefined}
          // The embedded pane is the SAME SPA on the tunnel's loopback port, so
          // it is a CROSS-ORIGIN iframe (same host, different port). Browsers
          // deny microphone, fullscreen and clipboard-write in cross-origin
          // frames unless the parent delegates them via Permissions-Policy:
          // without "microphone", getUserMedia in the remote dashboard rejects
          // with NotAllowedError; without "fullscreen",
          // document.fullscreenEnabled is false in the pane and the native
          // <video> controls render a disabled fullscreen button. clipboard-write
          // is asked for too, but this delegation cannot grant it: the
          // dashboard's own Permissions-Policy header scopes the clipboard to
          // this origin (`clipboard-write=(self)`), and an `allow` attribute can
          // only hand a frame what the embedding document's policy already gives
          // that frame's origin. So navigator.clipboard is refused in every pane.
          // Text copy still lands through the shared helper's execCommand
          // fallback (it skips the refused call, so no policy violation is
          // logged), and image copy is performed by THIS frame on the pane's
          // behalf, gated on a gesture inside the pane (mc-clipboard-image,
          // paneClipboardRelay.ts). Local (top-level) use is unaffected.
          // Loopback-only, and the pane already runs our own token-authed SPA,
          // so delegating these grants nothing a same-origin top-level load
          // wouldn't already. display-capture follows the same rule: without
          // it, getDisplayMedia() rejects in the pane while the snip
          // affordances still RENDER, because the presence gate
          // (isScreenSnipSupported) only checks the function exists -- true
          // inside iframes -- so ChatPage's snip flow, WebPreviewPanel's
          // crop-to-chat and MochiSnipHost all die on click with
          // NotAllowedError. Delegation only lets the pane ASK. In a browser
          // the engine's own source picker decides. In the packaged app the main
          // process decides, and capture-trust.js authorizes by identity -- a
          // registered capture surface, its own main frame, still on its
          // registered origin -- so a pane is refused there rather than answered
          // with the whole desktop from one gesture. That is deliberately not a
          // frame-position test: a page inside this iframe could navigate the top
          // frame and inherit its position. Making pane capture WORK under
          // Electron needs an in-app picker naming the requesting frame, which is
          // a separate change.
          // clipboard-read is by contrast still NOT delegated:
          // read is the more sensitive grant class and exceeds this fix's
          // clipboard-write scope. The pane's Paste key (TerminalKeyBar's
          // readText) therefore still fails inside embedded panes, visibly,
          // with its named paste_permission_needed status; delegating read is
          // left as a maintainer decision.
          // allowFullScreen mirrors the legacy attribute some engines still
          // require alongside the Permissions-Policy delegation.
          allow={PANE_FRAME_ALLOW}
          allowFullScreen
          onLoad={e => {
            // Fires for the initial about:blank too, which is why a load event is
            // NOT proof the pane loaded. `frame` says which one this was.
            paneLog('iframe-load', {
              id,
              port: warmRef.current[id]?.port,
              seq: reloadSeq[id] || 0,
              frame: frameDocumentState(e.currentTarget),
            })
            postModelTo(id, true)
          }}
          className="absolute inset-0 w-full h-full border-0 outline-hidden"
          style={{ display: id === activeId ? 'block' : 'none' }}
        />
      ))}
      {/* Draggable title-bar strips for the active remote pane. Rendered AFTER
          the iframe so they follow it in DOM order — Electron collects
          draggable regions in document order, so a `drag` strip here re-adds
          drag over the gap that the blanket `iframe` no-drag rule subtracted.
          Only while the pane's own header is actually on screen (not the
          loading/error overlays, which carry their own interactive tab strip).
          Each strip sits in a control-free gap the pane measured, so it never
          swallows a header button's clicks. */}
      {/* Host-rendered drag strips over the pane's own header gaps. In focus
          mode they follow the PANE's chrome: while its header is hidden they are
          suppressed — the strips are `-webkit-app-region: drag`, which the
          compositor resolves BEFORE hit-testing, so leaving them up would make
          the pane's top band answer neither hover nor clicks and its own chrome
          could never be peeked back. While the pane's header IS peeked they must
          render: the pane's own app-region CSS is inert (draggable regions are
          only collected from the host document, never from a cross-origin
          iframe), so these strips are the ONLY thing that makes the peeked
          header move the window. */}
      {isElectron && (!focusMode || focusChromeVisible) && activeId && !showPanel && !showLoading && !!warm[activeId] && activeReady &&
        (dragGaps[activeId] ?? []).map((g, i) => {
          // Stay clear of the caption controls at the right edge: Windows'
          // native titleBarOverlay buttons, or frameless Linux's injected
          // cluster (#electron-linux-controls). The pane can't know the host
          // platform, so clip here — otherwise a drag strip overlays Close and
          // a click there drags the window instead.
          const rightBound = isWinElectron
            ? Math.max(0, window.innerWidth - winDragReserve)
            : isLinuxFramelessElectron
              ? Math.max(0, window.innerWidth - LINUX_CAPTION_CONTROLS_WIDTH)
              : Number.POSITIVE_INFINITY
          const left = g.x
          const width = Math.min(g.x + g.w, rightBound) - left
          if (width < 1) return null
          return <div key={`drag-${i}`} aria-hidden className="host-drag-strip" style={{ left, width }} />
        })}
      {activeRelayMintError && activeId && (
        <Suspense fallback={null}><RelayMintErrorCard name={nameFor(activeId)} error={activeRelayMintError} onRetry={() => retryRelayMint(activeId)} onHandoff={() => dispatch(setActiveId(null))} dragStrip={overlayDragStrip} stripInsetStyle={stripInsetStyle} /></Suspense>
      )}
      {showNonLoopbackCard && activeId && (
        <Suspense fallback={null}><NonLoopbackCard name={nameFor(activeId)} front={signInFront} dragStrip={overlayDragStrip} stripInsetStyle={stripInsetStyle} /></Suspense>
      )}
      {activeHasRelayPane && activeId && warm[activeId]?.relayReconnectNeeded && (
        <Suspense fallback={null}><RelayReconnectBar key={activeId} onReconnect={() => reconnectRelayPane(activeId)} /></Suspense>
      )}
      {/* A kept offline pane still gets the panel's diagnosis and its own way to
          reconnect: the page's Retry only probes its dead forward, and a tunnel
          that is down (in error, or disconnected) needs the hub. */}
      {showKeptCard && activeId && (
        <div
          role="status"
          data-testid="instances-viewport-kept-pane-tunnel"
          className="absolute right-3 bottom-[15rem] sm:bottom-auto sm:top-[3.75rem] z-10 flex w-[min(22rem,calc(100%-1.5rem))] flex-col gap-2 rounded-lg border border-border bg-bg-elevated p-3 text-xs shadow-lg"
        >
          <div className="flex items-center gap-2">
            <AlertTriangle size={14} className="shrink-0 text-warn" aria-hidden="true" />
            <span className="min-w-0 flex-1 font-medium text-text">
              {nameFor(activeId)} · {i18nT(panelConnecting ? 'components.instancesViewport.connecting' : 'components.offlineReading.tunnel_down')}
            </span>
            <Btn
              primary
              type="button"
              disabled={panelConnecting}
              // Reconnect the tunnel only: the panel's Retry also reloads the
              // pane, which would drop the page this card keeps readable.
              onClick={() => connectMutation.mutate({ id: activeId, rebuild: false })}
              className="shrink-0 px-2.5 py-1 text-xs"
            >
              <RefreshCw size={12} className={panelConnecting ? 'animate-spin motion-reduce:animate-none' : ''} aria-hidden="true" /> {i18nT('components.offlineReading.reconnect')}
            </Btn>
          </div>
          {!panelConnecting && panelError && (
            // Same hand-off as the panel. `onHandoff` shows Local, which hides
            // the pane without unmounting it, so its page and draft stay.
            <ErrorNotice
              variant="inline"
              className="max-h-24 overflow-auto text-left text-xs"
              message={panelError}
              report={panelReport ?? undefined}
              askAgent={!!panelReport}
              onHandoff={() => dispatch(setActiveId(null))}
              testId="instances-viewport-kept-pane-error"
            />
          )}
        </div>
      )}
      {showLoading && !showNonLoopbackCard && !activeRelayMintError && activeId && (
        <div className="absolute inset-0 flex flex-col bg-bg">
          {overlayDragStrip}
          {/* Same escape hatch as the error panel: while this overlay is up the
              only other switcher lives inside the still-loading iframe, so the
              strip is the user's sole way to reach Local or another instance. */}
          <InstanceTabBar
            variant="strip"
            style={stripInsetStyle}
          />
          <div className="flex-1 flex items-center justify-center p-6">
            <div className="flex flex-col items-center gap-3 text-center">
              <Loader2 size={28} className="animate-spin text-muted" />
              <div className="text-sm font-medium text-text">{nameFor(activeId)}</div>
              <div className="text-xs text-muted">{i18nT('components.instancesViewport.loading_pane')}</div>
            </div>
          </div>
        </div>
      )}
      {showPanel && !showNonLoopbackCard && !activeRelayMintError && activeId && (
        <div className="absolute inset-0 flex flex-col bg-bg">
          {overlayDragStrip}
          {/* Escape hatch. While a remote
              tab is active the local header — and with it the only top-level
              InstanceTabBar — is display:none, and the embedded switcher lives
              INSIDE the (now dead/absent) iframe. Without this strip the panel
              is a dead end: no way to reach Local or any other instance. The
              non-embedded InstanceTabBar renders the full switcher; inset it
              clear of the macOS traffic lights when this strip is topmost. */}
          <InstanceTabBar
            variant="strip"
            style={stripInsetStyle}
          />
          <div className="flex-1 flex items-center justify-center p-6">
            <div className="max-w-md w-full flex flex-col items-center gap-3 text-center">
              {panelConnecting ? (
                <Loader2 size={28} className="animate-spin text-muted" />
              ) : (
                <AlertTriangle size={28} className="text-[var(--danger)]" />
              )}
              <div className="text-sm font-medium text-text">{nameFor(activeId)}</div>
              <div className="text-xs text-muted">
                {panelConnecting
                  ? i18nT('components.instancesViewport.connecting')
                  : activeTimedOut
                    ? i18nT('components.instancesViewport.pane_failed_to_load')
                    : panelState === 'error'
                      ? i18nT('components.instancesViewport.connection_error')
                      : i18nT('components.instancesViewport.disconnected')}
              </div>
              {!panelConnecting && activeTimedOut && !panelError && (
                // The watchdog case has no backend error string: the tunnel
                // claims connected while the pane never loaded. Still a
                // failure, so it carries the same hand-off as the one below.
                <ErrorNotice
                  className="w-full text-left text-xs"
                  message={panePortUnreachable && activeWarmPort !== undefined
                    ? panePortUnreachableMessage(activeWarmPort, forwardPorts)
                    : paneTimeoutMessage(activeHasRelayPane, signInFront)}
                  report={panelReport ?? undefined}
                  askAgent={!!panelReport}
                  onHandoff={() => dispatch(setActiveId(null))}
                  testId="instances-viewport-timeout-error"
                />
              )}
              {!panelConnecting && panelError && (
                // askAgent on: the panel holds no input (see the hand-off note
                // below). `report` binds the prompt to THIS crew's journal entry;
                // `onHandoff` returns to Local because this overlay sits over the
                // chat the hand-off navigates to.
                <ErrorNotice
                  className="w-full max-h-32 overflow-auto text-left text-xs"
                  message={panelError}
                  report={panelReport ?? undefined}
                  askAgent={!!panelReport}
                  onHandoff={() => dispatch(setActiveId(null))}
                  testId="instances-viewport-panel-error"
                />
              )}
              <button
                type="button"
                disabled={panelConnecting}
                onClick={() => retry(activeId)}
                className="mt-1 inline-flex items-center gap-1.5 text-xs py-1.5 px-3.5 rounded-md bg-accent text-accent-fg disabled:opacity-60"
              >
                <RefreshCw size={13} className={panelConnecting ? 'animate-spin' : ''} /> {i18nT('components.instancesViewport.retry')}
              </button>
              {/* Retry stays primary — a momentary drop is worth one press. The
                  agent hand-off (inside the ErrorNotice above) is the other half:
                  a first connect fails on SSH config, a remote gateway that is
                  not running, a wrong port or an SSM instance profile, and none
                  of those change between two presses. Nothing to stash: the
                  panel holds no input, so askAgent is on.

                  Its `onHandoff` returns to Local, and without it the hand-off is
                  INVISIBLE: this panel renders inside the viewport's root overlay
                  (`absolute inset-0 bg-bg`, opaque, over the local pane whenever a
                  remote tab is active), and the hand-off only soft-navigates the
                  local SPA to /chat — underneath. The user would keep staring at
                  the same error panel and read the button as dead, while each
                  further click stacked another copy of the prompt onto the
                  hand-off QUEUE. The only other `setActiveId(null)` comes from the
                  embedded pane's own switcher, and that iframe is exactly what
                  failed here. Timed AFTER on purpose: leaving the panel on a
                  FAILED staging would clear the error with no chat to show for it. */}
              {/* Same overlay rule as the hand-off above: the link soft-navigates
                  the LOCAL SPA, which is underneath this panel while a remote tab
                  is active, so a click that is going to navigate returns to Local
                  first or the navigation is invisible. SettingsLink only fires this
                  for an unmodified click the page's leave guard allowed -- a
                  modified click (new tab) and a vetoed one leave the panel alone. */}
              <div className="text-[11px] text-muted">
                <Trans
                  i18nKey="components.instancesViewport.this_tab_stays_until_you_disconnect_the_instance"
                  components={[
                    <SettingsLink key="l" tab="instances" onPlainClick={() => dispatch(setActiveId(null))} />,
                  ]}
                />
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
