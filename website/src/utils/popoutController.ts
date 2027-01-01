/**
 * Generic cross-window coordination engine for "pop out" features.
 *
 * A "pop out" opens some entity (a chat session, an artifact, …) in a
 * dedicated same-origin browser window. That window is its own JS context — it
 * opens its own `/api/ws` socket and Redux store, so it renders live and
 * independently; the gateway stays the single source of truth. This module
 * carries only the lightweight *coordination* the backend can't: which entities
 * are currently popped out, so the main dashboard can show an indicator, focus
 * an existing popout instead of spawning a duplicate, and bring one back.
 *
 * A single BroadcastChannel (one per feature — see `channelName`) is shared by
 * every same-origin tab/window. Popout windows announce their presence and
 * answer heartbeat pings; the main dashboard maintains an `id -> lastSeen` map
 * and prunes windows that stop responding (closed / crashed). Everything is
 * in-memory + channel messages — no persistence, so a stale entry can never
 * outlive a heartbeat interval.
 *
 * `createPopoutController` returns an independent instance (its own channel +
 * state), so multiple features (chat, artifacts) coordinate on separate
 * channels with zero cross-talk. The pure helpers (message reducer, prune) are
 * exported so the coordination logic is unit-testable without a live
 * BroadcastChannel.
 */

import type { ChatLaunchOptions } from '../app-sdk'
import { i18nT } from '../i18n/t'
import { withBase } from '../lib/basePath'
import { isElectron } from '../lib/electron'
import { crewPopoutUrl } from '../lib/crewPopout'
import { isEmbeddedPane } from '../lib/embedded'
import { getCrewPopoutHub, HOST_CLOSE_POPOUT, isDesktopAppPane, postToHost } from '../lib/hostRelay'
import { registerModuleStateReset } from '../lib/moduleStateReset'
import { openBroadcastChannel } from './safeBroadcastChannel'
import { PREFILL_HANDOFF_PARAM, stagePrefillHandoff, takePrefillHandoff } from './navIntent'

/** Heartbeat cadence (ms) for the main window's liveness ping. */
export const HEARTBEAT_MS = 5_000
/** A popout unseen for longer than this is considered gone and pruned. */
export const STALE_MS = 12_000
/**
 * How long a popout waits for a main window to claim a forwarded navigation
 * intent before falling back to opening the destination in a new tab.
 * BroadcastChannel delivery is effectively synchronous between live same-origin
 * windows, so this only needs to absorb event-loop scheduling jitter.
 */
export const NAV_CLAIM_MS = 250

/**
 * A navigation the popout wants performed in the MAIN dashboard window.
 * Popout windows are pinned to their entity — any affordance that would leave
 * it (open a chat session, go back to the library) forwards one of these
 * instead of navigating locally, which would mount the whole dashboard inside
 * the popout window.
 */
export type NavIntent = {
  /** Destination route in the main dashboard, e.g. '/chat' or '/artifacts'. Must not carry a query string. */
  path: string
  /**
   * Query string to replay onto `path` in the main window, with its leading
   * `?`. An app pop-out forwards whatever navigation the app issued, and the
   * app's chat exits spell their options as query flags (`?autoSend=1`,
   * `?newSession=1`, `?history=1`) that ChatPage reads on arrival; a forwarder
   * that knows the specific intent (an artifact's "draft in chat") leaves this
   * unset and names its fields below.
   */
  search?: string
  /** Chat slot to activate before navigating. */
  slotKey?: string
  /** Which conversation `slotKey` must still show. One that is gone is said to be closed. */
  slotIdentity?: string
  /** Leave Split View for `slotKey`, because the grid may not contain it. */
  leaveSplit?: boolean
  /**
   * The Redux `pendingInput` hand-off the forwarding window staged before it
   * navigated: the prompt a page puts in the store for ChatPage's launch intake
   * to pick up. Store state is per window, so it rides the message and the main
   * window re-dispatches it before navigating.
   */
  pendingInput?: string
  /**
   * Error prompts staged in the forwarding window before it navigated. The
   * hand-off queue lives in sessionStorage, which is scoped to one window, so
   * the main window must re-stage and announce these before navigating.
   */
  errorHandoffs?: string[]
  /**
   * An app's chat launch intent, claimed off the forwarding window: what the
   * App SDK's `openChat` stages on `window.__mc_chat_launch` before it
   * navigates to `/chat` — the message to send (or to draft, with `autoSend:
   * false`), the agent for a new session, the existing session to send into.
   * The window global is per window like the store, so the main window
   * re-stages it on its own `window` before navigating, where ChatPage's launch
   * intake reads it. The SDK's own type, less the `ts` the window slot adds.
   */
  chatLaunch?: ChatLaunchOptions
  /** Composer prefill to seed for a slot (rides the message — sessionStorage is per-window).
   *  `prompt` is the whole composer to seed. `append`, when set, is just the text
   *  this hand-off adds: if the destination composer is already open on that slot,
   *  the slot-restore effect will not run again, so `append` is merged into the
   *  LIVE composer instead of `prompt` replacing it. */
  prefill?: { slotKey: string; prompt: string; append?: string }
}

export type PopoutMsg =
  | { t: 'open'; id: string }
  | { t: 'close'; id: string }
  | { t: 'ping' }
  | { t: 'pong'; id: string }
  | { t: 'focus'; id: string }
  | { t: 'bring-back'; id: string }
  // Main → the popout for `id`: show `path` (the feature's `onNavigate` decides how).
  | { t: 'navigate'; id: string; path: string }
  // Navigation-intent handshake (popout → main). Two-phase claim so that with
  // several main dashboard tabs open, exactly ONE performs the navigation:
  // the popout broadcasts a request, every main offers, the popout picks the
  // first offer and addresses the go at that main's id.
  | { t: 'nav-request'; nonce: string; intent: NavIntent }
  | { t: 'nav-offer'; nonce: string; mainId: string }
  | { t: 'nav-go'; nonce: string; mainId: string; intent: NavIntent }

/** entity id -> epoch ms the window was last seen alive. */
export type PopoutMap = Record<string, number>

/** Fold a channel message into the popped-out map (pure). */
export function applyMessage(map: PopoutMap, msg: PopoutMsg, now: number): PopoutMap {
  switch (msg.t) {
    case 'open':
    case 'pong':
      return { ...map, [msg.id]: now }
    case 'close': {
      if (!(msg.id in map)) return map
      const next = { ...map }
      delete next[msg.id]
      return next
    }
    default:
      return map
  }
}

/** Drop windows unseen for longer than `staleMs` (pure; identity-stable when unchanged). */
export function pruneStale(map: PopoutMap, now: number, staleMs: number = STALE_MS): PopoutMap {
  const next: PopoutMap = {}
  let changed = false
  for (const [id, seen] of Object.entries(map)) {
    if (now - seen <= staleMs) next[id] = seen
    else changed = true
  }
  return changed ? next : map
}

type Listener = () => void

/** Options that specialize a controller for one feature (chat, artifacts, …). */
export interface PopoutControllerOptions {
  /** Unique BroadcastChannel name for this feature (isolates cross-talk). */
  channelName: string
  /** Short label for guarded console diagnostics (e.g. 'chatPopout'). */
  logLabel: string
  /** Build the popout window URL for an entity id. */
  buildUrl: (id: string, title?: string) => string
  /** Stable, filesystem-safe `window.open` name for an entity id (enables dedupe). */
  windowName: (id: string) => string
  /**
   * Main-dashboard URL for an entity — the `returnSelfToMain` fallback target
   * when `window.close()` is refused (deep-linked / restored popouts have no
   * script opener, so close is a spec-level no-op there).
   */
  mainViewUrl: (id: string | null) => string
  /**
   * Called in a MAIN window (never the popout, never the sender: the channel
   * does not self-deliver) when another main window brings `id` back. Lets a
   * feature whose docked state is per window yield to the window that clicked
   * Return, so one re-dock happens instead of one per window.
   */
  onBringBackObserved?: (id: string) => void
}

/** The main-window + popout-window API for one feature's popouts. */
export interface PopoutController {
  /** Subscribe a main-window listener (for useSyncExternalStore). Starts the heartbeat lazily. */
  subscribe(listener: Listener): () => void
  /** Current set of popped-out ids (stable identity until membership changes). */
  getSnapshot(): ReadonlySet<string>
  /** Open (or focus, if already open) an entity in its own browser window. */
  openPopout(id: string, title?: string): void
  /** Focus the popout window for an entity (direct handle, else ask it to focus itself). */
  focusPopout(id: string): void
  /** Close an entity's popout window and drop it from the map (caller re-views it in main). */
  bringBack(id: string): void
  /** True when THIS window is the live popout for `id`. */
  isSelfPopout(id: string): boolean
  /** From inside a popout: focus the opener and close; navigate to the main view when close is refused. */
  returnSelfToMain(): void
  /**
   * From inside a popout whose entity is gone: focus the opener and close; when
   * close is refused, navigate to the main view with no entity named, since a
   * deep link to the gone entity would only report it missing.
   */
  closeSelf(): void
  /**
   * Register THIS window as the live popout for `id` (responder role). Returns
   * cleanup. `onNavigate` receives the path of each {@link navigatePopout} for `id`.
   */
  registerPopout(id: string, onNavigate?: (path: string) => void): () => void
  /** Ask the popout window for `id` to show `path` (its `onNavigate`); focus is separate. */
  navigatePopout(id: string, path: string): void
  /**
   * From inside a popout: forward a navigation intent to a main dashboard
   * window (claim handshake picks exactly one). When no main claims it within
   * `NAV_CLAIM_MS`, the destination opens in a new full browser tab instead.
   */
  forwardToMain(intent: NavIntent): void
  /**
   * Register THIS window as willing to perform forwarded navigation intents
   * (main dashboard role). Only windows with a registered handler answer
   * `nav-request`s — popout and embed windows never register. Returns cleanup.
   */
  setNavIntentHandler(fn: (intent: NavIntent) => void): () => void
  /** Test-only: swap the navigation sink (jsdom can't redefine window.location). */
  __setNavigateForTests(fn: (url: string) => void): void
  /** Test-only: swap the new-tab sink (asserts the no-main fallback). */
  __setWindowOpenForTests(fn: (url: string, target: string) => unknown): void
  /** Test-only: reset all instance state between cases. */
  __resetForTests(): void
}

/**
 * Create an independent popout controller bound to one BroadcastChannel. All
 * state lives in this closure, so separate features never share a map, heartbeat,
 * or window-handle registry.
 */
export function createPopoutController(opts: PopoutControllerOptions): PopoutController {
  const { channelName, logLabel, buildUrl, windowName, mainViewUrl } = opts

  let channel: BroadcastChannel | null = null
  let map: PopoutMap = {}
  let snapshot: ReadonlySet<string> = new Set<string>()
  const listeners = new Set<Listener>()
  let heartbeat: ReturnType<typeof setInterval> | null = null
  let mainSubscribers = 0
  /** Non-null when THIS window is itself a popout (drives the responder role). */
  let selfId: string | null = null
  /** The popout's `registerPopout` navigate handler. */
  let selfNavigate: ((path: string) => void) | null = null
  /** Handles for popouts THIS window opened — lets us focus/close them directly. */
  const handles = new Map<string, Window | null>()
  /**
   * Main-role identity for the nav-intent claim handshake. Distinct from
   * `selfId` (which marks the POPOUT role) — a window becomes claim-eligible
   * only by registering a nav-intent handler, so `mainId` is minted lazily.
   */
  let mainId: string | null = null
  /** Registered by the main dashboard shell; popouts/embeds never register one. */
  let navIntentHandler: ((intent: NavIntent) => void) | null = null
  /** The popout side's in-flight forwarded navigation, if any. */
  let pendingNav: { nonce: string; intent: NavIntent; timer: ReturnType<typeof setTimeout> } | null = null

  /**
   * Guarded console output. The window-control paths (open / focus / close) can
   * be silently vetoed by the browser (popup blocker, no user activation); these
   * keep every veto diagnosable instead of swallowed by an empty catch.
   */
  function logDebug(msg: string, err?: unknown): void {
    // eslint-disable-next-line no-console
    console.debug(`[${logLabel}] ${msg}`, err ?? '')
  }
  function logWarn(msg: string): void {
    // eslint-disable-next-line no-console
    console.warn(`[${logLabel}] ${msg}`)
  }

  function tellUser(message: string): void {
    try {
      window.alert(message)
    } catch { /* alert unavailable (e.g. sandboxed frame) — the warn before it still records it */ }
  }

  function recomputeSnapshot(): void {
    const keys = Object.keys(map)
    if (keys.length === snapshot.size && keys.every(k => snapshot.has(k))) return
    snapshot = new Set(keys)
    listeners.forEach(l => l())
  }

  function ensureChannel(): BroadcastChannel | null {
    if (channel) return channel
    channel = openBroadcastChannel(channelName)
    if (!channel) return null
    channel.onmessage = (e: MessageEvent<PopoutMsg>) => handleMessage(e.data)
    return channel
  }

  function post(msg: PopoutMsg): void {
    ensureChannel()?.postMessage(msg)
  }

  function handleMessage(msg: PopoutMsg): void {
    // Forwarder role: accept the first claim for an in-flight nav intent.
    // Keyed on pendingNav (not selfId) — only the window that posted the
    // matching nav-request can hold the nonce.
    if (msg.t === 'nav-offer' && pendingNav && msg.nonce === pendingNav.nonce) {
      // First offer wins: address the go at exactly that main so multiple
      // dashboard tabs don't all navigate. Later offers find pendingNav
      // cleared and are ignored.
      clearTimeout(pendingNav.timer)
      const { nonce, intent } = pendingNav
      pendingNav = null
      post({ t: 'nav-go', nonce, mainId: msg.mainId, intent })
      // Best-effort: raise a main window. The claimed main may not be the
      // opener, but same-origin child→opener focus is the one reliably
      // permitted path; the main also self-focuses on handling the intent.
      try { window.opener?.focus?.() } catch (e) { logDebug('opener focus vetoed', e) }
      return
    }
    // Popout responder role: answer liveness pings and honor control messages
    // addressed to this window's entity.
    if (selfId) {
      if (msg.t === 'ping') { post({ t: 'pong', id: selfId }); return }
      if (msg.t === 'focus' && msg.id === selfId) {
        // A channel-routed focus has no user activation, so browsers may veto it
        // (common after the opener refreshed and lost the direct handle).
        try { window.focus() } catch (e) { logDebug('self focus vetoed', e) }
        return
      }
      if (msg.t === 'bring-back' && msg.id === selfId) { returnSelfToMain(); return }
      if (msg.t === 'navigate' && msg.id === selfId) { selfNavigate?.(msg.path); return }
    } else if (msg.t === 'bring-back') {
      opts.onBringBackObserved?.(msg.id)
      return
    }
    // Main dashboard role: claim + perform forwarded navigation intents. Only
    // windows that registered a handler participate (popouts/embeds don't).
    if (navIntentHandler) {
      if (msg.t === 'nav-request') {
        if (!mainId) mainId = randomId()
        post({ t: 'nav-offer', nonce: msg.nonce, mainId })
        return
      }
      if (msg.t === 'nav-go') {
        if (msg.mainId === mainId) navIntentHandler(msg.intent)
        return
      }
    }
    const now = Date.now()
    const next = pruneStale(applyMessage(map, msg, now), now)
    if (next !== map) { map = next; recomputeSnapshot() }
  }

  function heartbeatTick(): void {
    const now = Date.now()
    const pruned = pruneStale(map, now)
    if (pruned !== map) { map = pruned; recomputeSnapshot() }
    post({ t: 'ping' })
  }

  /**
   * Pause the interval while the tab is hidden, and on return to visible re-ping
   * BEFORE the next prune could run. Two reasons: a perpetual
   * 5s timer in every dashboard tab is wasted work for an opt-in feature, and a
   * backgrounded tab's throttled timers (~1/min) exceed STALE_MS, so without the
   * refresh a still-live popout would be pruned → its indicator flickers off/on.
   */
  function handleVisibilityChange(): void {
    if (document.hidden) {
      if (heartbeat) { clearInterval(heartbeat); heartbeat = null }
      return
    }
    if (mainSubscribers === 0 || heartbeat) return
    // Re-confirm liveness immediately: forgive the hidden gap (entries would
    // otherwise read as stale) and ping so live popouts re-add within a frame.
    const now = Date.now()
    let refreshed = false
    const next: PopoutMap = {}
    for (const [id, seen] of Object.entries(map)) {
      next[id] = Math.max(seen, now - HEARTBEAT_MS)
      refreshed = refreshed || next[id] !== seen
    }
    if (refreshed) { map = next; recomputeSnapshot() }
    post({ t: 'ping' })
    heartbeat = setInterval(heartbeatTick, HEARTBEAT_MS)
  }

  function startHeartbeat(): void {
    if (heartbeat || typeof BroadcastChannel === 'undefined') return
    document.addEventListener('visibilitychange', handleVisibilityChange)
    if (document.hidden) return // quiescent until visible; listener will start it
    post({ t: 'ping' })
    heartbeat = setInterval(heartbeatTick, HEARTBEAT_MS)
  }

  function stopHeartbeat(): void {
    document.removeEventListener('visibilitychange', handleVisibilityChange)
    if (heartbeat) { clearInterval(heartbeat); heartbeat = null }
  }

  function subscribe(listener: Listener): () => void {
    ensureChannel()
    listeners.add(listener)
    mainSubscribers += 1
    if (mainSubscribers === 1) startHeartbeat()
    return () => {
      listeners.delete(listener)
      mainSubscribers = Math.max(0, mainSubscribers - 1)
      if (mainSubscribers === 0) stopHeartbeat()
    }
  }

  function getSnapshot(): ReadonlySet<string> {
    return snapshot
  }

  function openPopout(id: string, title?: string): void {
    if (typeof window === 'undefined') return
    const existing = handles.get(id)
    if (existing && !existing.closed) {
      try { existing.focus() } catch (e) { logDebug(`focus of existing popout ${id} vetoed`, e) }
      return
    }
    const sc = window.screen
    const w = Math.min(880, Math.round((sc?.availWidth ?? 1280) * 0.55))
    const h = Math.min(900, Math.round((sc?.availHeight ?? 900) * 0.85))
    const availLeft = (sc as unknown as { availLeft?: number })?.availLeft ?? 0
    const availTop = (sc as unknown as { availTop?: number })?.availTop ?? 0
    const left = Math.round(availLeft + ((sc?.availWidth ?? 1280) - w) / 2)
    const top = Math.round(availTop + Math.max(0, ((sc?.availHeight ?? 900) - h) / 2))
    const features = `popup=yes,width=${w},height=${h},left=${left},top=${top},resizable=yes,scrollbars=yes`
    // A crew's pane in the desktop app runs on the crew's tunnel port, so the
    // window-open handler would hand its own URL, without its token, to the
    // system browser. Open the hub's page that frames it instead; it does not
    // get the pane's clipboard-image or notification relays. A hub that has not
    // advertised that page (an older release, or no host model yet) has nowhere
    // to open it.
    let url = buildUrl(id, title)
    if (isDesktopAppPane()) {
      const hub = getCrewPopoutHub()
      if (hub === null) {
        logWarn(`popout ${id} not opened — this desktop app crew pane's hub has not advertised a pop-out framing page`)
        tellUser(i18nT('utils.popoutController.crew_pane_cannot_pop_out_in_desktop_app'))
        return
      }
      url = crewPopoutUrl(hub, url)
    }
    const win = window.open(url, windowName(id), features)
    if (!win) {
      // The window was refused. Don't optimistically mark open — and don't fail
      // silently: tell the user why nothing happened and leave an
      // operator-diagnosable trail. The desktop app has no pop-up setting, so
      // the browser advice is only given in a browser.
      logWarn(`window.open refused for ${id} — ${isElectron ? 'desktop window-open handler' : 'pop-up blocker or browser policy'}`)
      tellUser(i18nT(isElectron
        ? 'utils.popoutController.desktop_app_could_not_open_pop_out_window'
        : 'utils.popoutController.your_browser_blocked_the_pop_out_window_allow_po'))
      return
    }
    handles.set(id, win)
    try { win.focus() } catch (e) { logDebug(`focus of new popout ${id} vetoed`, e) }
    // Optimistically mark open; the window's own 'open' announce refreshes lastSeen.
    map = { ...map, [id]: Date.now() }
    recomputeSnapshot()
  }

  function focusPopout(id: string): void {
    const win = handles.get(id)
    if (win && !win.closed) {
      try { win.focus(); return } catch (e) { logDebug(`direct focus of ${id} vetoed — falling back to channel`, e) }
    }
    post({ t: 'focus', id }) // handle lost (main refreshed) — the window focuses itself
  }

  function bringBack(id: string): void {
    const win = handles.get(id)
    if (win && !win.closed) {
      try { win.close() } catch (e) { logDebug(`direct close of ${id} vetoed — falling back to channel`, e) }
    }
    post({ t: 'bring-back', id })
    handles.delete(id)
    if (id in map) {
      const next = { ...map }
      delete next[id]
      map = next
      recomputeSnapshot()
    }
  }

  /**
   * True when THIS window is the live popout for `id`. Surfaces rendered
   * inside a popout need this: a popout never holds its own id in the
   * coordination map (BroadcastChannel doesn't self-deliver), so
   * `isPoppedOut(ownId)` reads false in the popout window.
   */
  function isSelfPopout(id: string): boolean {
    return selfId !== null && selfId === id
  }

  /**
   * Navigation indirection: jsdom can't redefine `window.location`, so tests
   * swap this via `__setNavigateForTests` to assert the deep-link fallback.
   */
  let navigate = (url: string): void => window.location.assign(withBase(url))

  /**
   * Return THIS popout window's entity to the main dashboard: focus the opener
   * and close. `window.close()` is a spec-level no-op for windows the script
   * didn't open — a deep-linked / restored / refreshed popout has no opener — so
   * when the close doesn't take, navigate this window to the main view
   * instead. The control must always visibly do something.
   */
  function returnSelfToMain(): void {
    leaveSelf(true)
  }

  function closeSelf(): void {
    leaveSelf(false)
  }

  function leaveSelf(keepEntity: boolean): void {
    // Framed by a desktop hub's pop-out window: that window is the hub's to close.
    if (isDesktopAppPane() && postToHost({ type: HOST_CLOSE_POPOUT, v: 1 })) return
    const id = selfId
    try { window.opener?.focus() } catch (e) { logDebug('opener focus vetoed', e) }
    try { window.close() } catch (e) { logDebug('self close vetoed', e) }
    // If we're still alive, the close was refused (no script opener). Fall back
    // to becoming the main view, for this entity when it still exists.
    if (!window.closed) {
      if (id) post({ t: 'close', id }) // tell other windows this popout is gone
      navigate(mainViewUrl(keepEntity ? id : null))
    }
  }

  function registerPopout(id: string, onNavigate?: (path: string) => void): () => void {
    ensureChannel()
    selfId = id
    selfNavigate = onNavigate ?? null
    post({ t: 'open', id })
    const announceClose = () => post({ t: 'close', id })
    window.addEventListener('beforeunload', announceClose)
    window.addEventListener('pagehide', announceClose)
    return () => {
      window.removeEventListener('beforeunload', announceClose)
      window.removeEventListener('pagehide', announceClose)
      announceClose()
      if (selfId === id) { selfId = null; selfNavigate = null }
    }
  }

  function navigatePopout(id: string, path: string): void {
    post({ t: 'navigate', id, path })
  }

  /** Unguessable-enough id for the claim handshake and the prefill hand-off (no security role — just collision avoidance). */
  function randomId(): string {
    try { return crypto.randomUUID() } catch { return `${Date.now()}-${Math.random().toString(36).slice(2)}` }
  }

  /**
   * New-tab indirection for the no-main fallback: swappable in tests (jsdom's
   * `window.open` is also spyable, but a dedicated sink keeps parity with the
   * `navigate` indirection above and avoids popup-blocker noise in assertions).
   * It returns the new tab, or null when the browser blocks it.
   */
  let windowOpen = (url: string, target: string): unknown => window.open(url, target)

  /**
   * Absolute destination URL for the no-main fallback. The new tab is a fresh
   * JS context with no Redux store or sessionStorage queue to receive, so the
   * slot selection and the first available prompt ride as the query params the
   * main `/chat` route already understands: `?sid=` selects the slot, and its
   * prompt goes through a one-time localStorage hand-off the tab's
   * `?prefillFrom=` names (`stagePrefillHandoff`), because the chat page asks
   * before it sends text a `?sid=&prefill=` link brings (`?prefill=` again when
   * storage refuses the hand-off, this page is framed or the replayed query
   * already asks for a new chat with `?new=1`); with no slot named, `?new=1&prefill=` creates
   * a session seeded with the prompt — the one cold-URL prompt channel the chat
   * page honours (a bare `?prefill=` is an in-app sentinel there, and is dropped).
   * A diagnostic always opens a fresh session, never the session the intent
   * names, because keyed prefill for an existing session replaces that session's
   * composer; the in-main path and ChatPage's own hand-off intake make the same
   * choice. A replayed `search` is the starting point, so the flags the forwarding
   * page spelled survive. A cold URL only seeds; it never auto-sends, and an app
   * launch's agent, which has no URL form, is not carried. One prompt is all a
   * URL carries, so the first error prompt wins over the rest and over a
   * `pendingInput` sent alongside: a single click stages a single prompt, and
   * two staged at once is a race this fallback does not try to preserve. It
   * also returns the hand-off id it staged.
   */
  function navFallbackUrl(intent: NavIntent): { url: string, handoff: string | null } {
    const params = new URLSearchParams(intent.search ?? '')
    const hasErrorHandoff = Boolean(intent.errorHandoffs?.length)
    if (hasErrorHandoff) {
      params.delete('sid')
      params.delete('slot')
    } else if (intent.slotKey) {
      params.set('sid', intent.slotKey)
    }
    const prompt = intent.errorHandoffs?.[0]
      || intent.prefill?.prompt || intent.pendingInput || intent.chatLaunch?.message
    let staged: string | null = null
    if (prompt) {
      const named = Boolean(params.get('sid') || params.get('slot'))
      // A replayed `?new=1` opens a new chat, which reads its text only from `?prefill=`.
      // A framed page's new tab may not share its storage (a crew's pop-out in the desktop app).
      const handoff = named && params.get('new') !== '1' && !isEmbeddedPane() ? randomId() : null
      if (handoff && stagePrefillHandoff(handoff, prompt)) { params.set(PREFILL_HANDOFF_PARAM, handoff); staged = handoff }
      else params.set('prefill', prompt)
      if (!named) params.set('new', '1')
    }
    const qs = params.toString()
    // `intent.path` is in app space (`/chat`); the tab must open under the
    // build base (`/crew/chat` on a sub-path build), as `navigate` above does.
    return { url: `${window.location.origin}${withBase(intent.path)}${qs ? `?${qs}` : ''}`, handoff: staged }
  }

  function forwardToMain(intent: NavIntent): void {
    ensureChannel()
    // Supersede any still-pending forward — the newest user gesture wins.
    if (pendingNav) { clearTimeout(pendingNav.timer); pendingNav = null }
    const nonce = randomId()
    const timer = setTimeout(() => {
      // No main window claimed the intent — it either doesn't exist or is
      // gone. Open the destination as a full browser tab instead; the popout
      // stays pinned to its entity either way.
      pendingNav = null
      const { url, handoff } = navFallbackUrl(intent)
      // The browser's blocked pop-up control can still open a blocked tab
      // while this page lives, so its hand-off goes when this page does.
      if (!windowOpen(url, '_blank') && handoff) {
        window.addEventListener('pagehide', () => { takePrefillHandoff(handoff) }, { once: true })
      }
    }, NAV_CLAIM_MS)
    pendingNav = { nonce, intent, timer }
    post({ t: 'nav-request', nonce, intent })
  }

  function setNavIntentHandler(fn: (intent: NavIntent) => void): () => void {
    ensureChannel()
    navIntentHandler = fn
    return () => { if (navIntentHandler === fn) navIntentHandler = null }
  }

  function __setNavigateForTests(fn: (url: string) => void): void {
    navigate = fn
  }

  function __setWindowOpenForTests(fn: (url: string, target: string) => unknown): void {
    windowOpen = fn
  }

  function __resetForTests(): void {
    channel?.close()
    channel = null
    map = {}
    snapshot = new Set<string>()
    listeners.clear()
    stopHeartbeat()
    mainSubscribers = 0
    selfId = null
    selfNavigate = null
    handles.clear()
    navigate = (url: string) => window.location.assign(withBase(url))
    windowOpen = (url: string, target: string) => window.open(url, target)
    mainId = null
    navIntentHandler = null
    if (pendingNav) { clearTimeout(pendingNav.timer); pendingNav = null }
  }
  registerModuleStateReset(__resetForTests)

  return {
    subscribe, getSnapshot, openPopout, focusPopout, bringBack,
    isSelfPopout, returnSelfToMain, closeSelf, registerPopout, navigatePopout,
    forwardToMain, setNavIntentHandler,
    __setNavigateForTests, __setWindowOpenForTests, __resetForTests,
  }
}
