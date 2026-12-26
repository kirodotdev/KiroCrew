/**
 * Offline reading for a remote crew pane: what an embedded pane does while the
 * link to its gateway is down.
 *
 * A pane already holds the chat it loaded, so a dropped link does not hide it:
 * the transcript stays readable and the composer writable (the draft is kept
 * by the composer's own per-chat store). Every write (Send, approvals, option
 * chips, questions, create and search) stays refused until the socket is back,
 * and nothing sends on its own when it returns.
 *
 * Only an embedded pane (a crew opened in another dashboard) reads offline. A
 * top-level dashboard keeps its own offline cover: its gateway is the one on
 * this machine, and the cover names how to start it.
 */
import { useContext, useEffect, useState, useSyncExternalStore } from 'react'
import { ReactReduxContext } from 'react-redux'
import type { AppStore } from '../store'
import { isEmbeddedPane } from './embedded'
import { i18nT } from '../i18n/t'
import { registerModuleStateReset } from './moduleStateReset'

/** How long the "Back online" state shows after the socket returns. */
export const BACK_ONLINE_MS = 2600

/** Whether this page keeps its loaded content while offline. Read once: the
 *  page cannot move in or out of a frame. */
const READS_OFFLINE = isEmbeddedPane()
export function readsOffline(): boolean {
  return READS_OFFLINE
}

/** Offline means a socket that was up and dropped: the first connect still
 *  opening is not an outage. */
export function useOfflineNow(): boolean {
  // A framed card rendered with no dashboard store (an App SDK embed, a story)
  // reads as online, so it renders instead of throwing.
  const store = useContext(ReactReduxContext)?.store as AppStore | undefined
  return useSyncExternalStore(store ? store.subscribe : noStore, () => {
    const d = store?.getState().dashboard
    return !!d && isOfflineIn(d)
  })
}
const noStore = () => () => {}

/** Whether the pane's socket is open right now. A first connect still opening
 *  reads false here, unlike `useOfflineNow`: the hub needs the socket's own
 *  state to keep its Reconnect showing until a connection is made. */
export function useSocketConnected(): boolean {
  const store = useContext(ReactReduxContext)?.store as AppStore | undefined
  return useSyncExternalStore(store ? store.subscribe : noStore, () => !!store?.getState().dashboard?.connected)
}

/** The same test outside React, for a handler that reads the store when it
 *  runs (a keyboard shortcut). False in a page that does not read offline. */
export function readsOfflineNow(d: { connected: boolean; firstSocketPending: boolean }): boolean {
  return READS_OFFLINE && isOfflineIn(d)
}
function isOfflineIn(d: { connected: boolean; firstSocketPending: boolean }): boolean {
  return !d.connected && !d.firstSocketPending
}

// When the socket came back from an outage. Module state, so every consumer
// reads the same moment.
let backAt: number | null = null
let wasOffline = false
const listeners = new Set<() => void>()
const emit = () => listeners.forEach(l => l())
const subscribe = (l: () => void) => { listeners.add(l); return () => { listeners.delete(l) } }

/** Feed the connection flag in, from the one always-mounted watcher. */
export function noteConnection(offline: boolean, now: number = Date.now()): void {
  if (offline && !wasOffline) { wasOffline = true; backAt = null; emit() }
  else if (!offline && wasOffline) { wasOffline = false; backAt = now; emit() }
}

/** Whether an embedded pane is offline right now, for code outside React and
 *  outside the store's reach (the API client). False in a top-level page. */
export function paneOfflineNow(): boolean {
  return READS_OFFLINE && wasOffline
}

/** The moment the socket last came back, or null. */
export function backOnlineAt(): number | null {
  return backAt
}

/** Test seam. */
export function resetOfflineClock(): void {
  backAt = null; wasOffline = false; emit()
}
// Each test starts online: an outage one test ends on would refuse the next
// test's writes (paneOfflineNow).
registerModuleStateReset(resetOfflineClock)

/** True for BACK_ONLINE_MS after the socket returned from an outage. */
export function useJustBackOnline(): boolean {
  const at = useSyncExternalStore(subscribe, backOnlineAt)
  const [, tick] = useState(0)
  useEffect(() => {
    if (at === null) return
    const left = at + BACK_ONLINE_MS - Date.now()
    if (left <= 0) return
    const t = setTimeout(() => tick(n => n + 1), left + 20)
    return () => clearTimeout(t)
  }, [at])
  return at !== null && Date.now() - at < BACK_ONLINE_MS
}

/** False while an embedded pane is offline; always true in a top-level page.
 *  A control that needs the gateway spreads `offlineProps(false, verb)` while
 *  this is false, which marks it `data-offline` for the dimmed look and the
 *  capture guard (OfflineWatcher). */
export const usePaneOnline: () => boolean = READS_OFFLINE ? () => !useOfflineNow() : () => true

/** The line a drop or paste refused offline shows. */
export const offlineUploadHint = (): string => i18nT('utils.offline.gateway_offline_reconnect', { action: i18nT('utils.offline.add_files') })
