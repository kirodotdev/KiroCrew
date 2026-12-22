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
import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { useAppSelector } from '../store'
import { isEmbeddedPane } from './embedded'
import { i18nT } from '../i18n/t'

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
  return useAppSelector(s => !s.dashboard.connected && !s.dashboard.firstSocketPending)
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

/** The moment the socket last came back, or null. */
export function backOnlineAt(): number | null {
  return backAt
}

/** Test seam. */
export function resetOfflineClock(): void {
  backAt = null; wasOffline = false; emit()
}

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

/** Reads that failed because the link is down stay quiet while offline, and
 *  for the moment after it is back while they are asked again. */
// The hooks below read the store only in a page that reads offline. READS_OFFLINE
// never changes in a page's life, so the hook order stays fixed, and a top-level
// page (or a component rendered without a store) reads nothing.
function usePaneOfflineQuiet(): boolean {
  const offline = useOfflineNow()
  const back = useJustBackOnline()
  return offline || back
}

/** False while an embedded pane is offline; always true in a top-level page.
 *  A control that needs the gateway spreads `offlineProps(false, verb)` while
 *  this is false, which marks it `data-offline` for the dimmed look and the
 *  capture guard (OfflineWatcher). */
export const usePaneOnline: () => boolean = READS_OFFLINE ? () => !useOfflineNow() : () => true

/** Quiet a read's error while the pane is offline, for the "Back online"
 *  moment, and until the read asked again right then has settled: its failure
 *  was the outage, and a stale "until the connection recovers" line would
 *  contradict the recovered pane. `refetch` is the read's own. */
function usePaneQuietFor(refetch?: () => Promise<unknown>): boolean {
  const quiet = usePaneOfflineQuiet()
  const back = useJustBackOnline()
  const [settling, setSettling] = useState(false)
  const refetchRef = useRef(refetch)
  refetchRef.current = refetch
  // Each reconnect's refetch, by number: only the latest one clears `settling`,
  // whenever it finishes. Tied to the mount, not to the Back online timer, which
  // can end before a slow refetch (its retry delay) does.
  const round = useRef(0)
  useEffect(() => () => { round.current = -1 }, [])
  useEffect(() => {
    if (!back || !refetchRef.current) return
    const mine = ++round.current
    setSettling(true)
    void Promise.resolve(refetchRef.current()).catch(() => {}).finally(() => { if (round.current === mine) setSettling(false) })
  }, [back])
  return quiet || settling
}
export const useOfflineQuietFor: (refetch?: () => Promise<unknown>) => boolean = READS_OFFLINE ? usePaneQuietFor : () => false

/** The line a drop or paste refused offline shows. */
export const offlineUploadHint = (): string => i18nT('utils.offline.gateway_offline_reconnect', { action: i18nT('utils.offline.add_files') })
