/**
 * A remote crew pane the hub keeps on screen while its tunnel is down (the page
 * announced `offlineReading`): its state, the reconnect that keeps its document,
 * and the card that offers the reconnect. InstancesViewport owns the panes; this
 * module holds what only a kept pane needs.
 */
import { useCallback, useEffect, useRef, useState, type MutableRefObject } from 'react'
import { AlertTriangle, RefreshCw } from 'lucide-react'
import type { InstanceView } from '../api/client'
import { useAppSelector, type AppDispatch } from '../store'
import { useQueryClient } from '@tanstack/react-query'
import { setPaneReady } from '../store/instancesSlice'
import ErrorNotice from './ErrorNotice'
import { Btn } from './ui'
import type { ErrorReport } from '../utils/errorReport'
import { i18nT } from '../i18n/t'

export interface KeptOfflineState {
  /** Panes whose page said, in its ready announce, that it reads offline. */
  readsRef: MutableRefObject<Record<string, boolean>>
  /** A pane's own socket, as the pane reports it (`mc-pane-online`): the hub's
   *  tunnel status lags the pane by a poll, and the pane knows it is back. */
  paneOnline: Record<string, boolean>
  setPaneOnline: (id: string, online: boolean) => void
  /** The one-shot holds, as one object that never changes identity. */
  refs: KeptRefs
}
interface KeptRefs {
  /** Armed by the card's Reconnect: the src of the page it keeps. The next
   *  same-port mint for that page does not navigate it (`holdKeptSrc`). */
  hold: Record<string, string>
  /** A mint `holdKeptSrc` just held: its page never left, so it is still ready. */
  heldReady: Record<string, string>
}

export function useKeptOfflineState(): KeptOfflineState {
  const [paneOnline, setOnline] = useState<Record<string, boolean>>({})
  const readsRef = useRef<Record<string, boolean>>({})
  const queryClient = useQueryClient()
  const setPaneOnline = useCallback((id: string, online: boolean) => {
    setOnline(prev => (prev[id] === online ? prev : { ...prev, [id]: online }))
    // Back: ask for the tunnel status now instead of at the next poll.
    if (online) void queryClient.invalidateQueries({ queryKey: ['instances'] })
  }, [queryClient])
  const refs = useRef<KeptRefs>({ hold: {}, heldReady: {} }).current
  return { readsRef, paneOnline, setPaneOnline, refs }
}

/** Whether the active pane is kept, and whether its card shows. A pane that has
 *  shown its page keeps it while the tunnel is down: the page says it is offline
 *  itself, keeps its transcript readable and its draft, and refuses writes
 *  (lib/offlineReading). The panel stays for a pane that never loaded, or whose
 *  load timed out, where there is nothing to read. Only a page that announced it
 *  reads offline (EmbeddedHostBridge) is kept: an older crew's page covers itself
 *  with a local-gateway notice, so it still gets the panel. */
export function keptPaneView(kept: KeptOfflineState, id: string | null, pane: {
  warm: boolean; live: boolean; timedOut: boolean; ready: boolean
}): { keep: boolean; showCard: boolean } {
  const keep = id !== null && pane.warm && !pane.live && !pane.timedOut && pane.ready && !!kept.readsRef.current[id]
  // The card: the tunnel is not connected and the pane does not yet say it is back.
  return { keep, showCard: keep && kept.paneOnline[id] !== true }
}

/** The card's Reconnect: hold the next same-port mint for the page on screen.
 *  `disarm` runs once the connect settles, so a mint that never came (a failed
 *  connect, an unchanged token) leaves no hold behind. */
export function armHold(kept: KeptRefs, id: string, src: string | undefined): () => void {
  if (src) kept.hold[id] = src
  return () => { if (kept.hold[id] === src) delete kept.hold[id] }
}

/** srcFor's hold: the mint the card's Reconnect armed, on the same port, with
 *  no Retry asked for and for the page still loaded, keeps that page's src while
 *  the load key moves on. One shot. Null when it does not apply. */
export function holdKeptSrc(
  kept: KeptRefs, id: string, cached: { load: string; src: string } | undefined,
  load: string, port: number, seq: number, relayed: boolean,
): { load: string; src: string } | null {
  const armed = kept.hold[id]
  if (!armed || !cached || relayed || cached.src !== armed) return null
  if (!cached.load.startsWith(`${port}|`) || !cached.load.endsWith(`||${seq}`)) return null
  delete kept.hold[id]
  kept.heldReady[id] = cached.src
  return { load, src: cached.src }
}

/** Drop any hold, so the next credential navigates the pane: an auth-recovery
 *  mint has to reach the document, which asks only once. */
export function releaseKept(kept: KeptRefs, id: string): void {
  delete kept.hold[id]
  delete kept.heldReady[id]
}

/** Keep a held pane ready across its re-mint (setWarm drops readiness, but the
 *  page never left), and show the card again on a new outage the hub sees
 *  first. */
export function useKeptPaneRecovery(kept: KeptOfflineState, deps: {
  iframes: MutableRefObject<Map<string, HTMLIFrameElement>>
  srcCache: MutableRefObject<Record<string, { load: string; src: string }>>
  instances: InstanceView[] | undefined
  warm: unknown
  dispatch: AppDispatch
}): void {
  const { iframes, srcCache, instances, warm, dispatch } = deps
  const ready = useAppSelector(s => s.instances.ready)
  const { paneOnline, setPaneOnline, refs } = kept
  // A new outage the hub sees first (its poll beats the pane's socket): the
  // pane's "online" from the last recovery no longer holds, so the card shows.
  const lastState = useRef<Record<string, string | undefined>>({})
  useEffect(() => {
    for (const inst of instances ?? []) {
      const state = inst.status?.state
      const was = lastState.current[inst.id]
      lastState.current[inst.id] = state
      if (was === 'connected' && state !== 'connected' && paneOnline[inst.id]) setPaneOnline(inst.id, false)
    }
  }, [instances, paneOnline, setPaneOnline])
  useEffect(() => {
    for (const [id, held] of Object.entries(refs.heldReady)) {
      delete refs.heldReady[id]
      if (!ready?.[id] && iframes.current.get(id)?.getAttribute('src') === held && srcCache.current[id]?.src === held) {
        dispatch(setPaneReady(id))
      }
    }
  }, [refs, iframes, srcCache, ready, warm, dispatch])
}

/** The card over a kept pane: the panel's diagnosis and its own reconnect. The
 *  page's Retry only probes its dead forward, and a tunnel that is down (in
 *  error, or disconnected) needs the hub. */
export function KeptPaneCard({ name, connecting, error, report, onReconnect, onHandoff }: {
  name: string
  connecting: boolean
  error: string
  report: ErrorReport | null | undefined
  onReconnect: () => void
  onHandoff: () => void
}) {
  return (
    <div
      role="status"
      data-testid="instances-viewport-kept-pane-tunnel"
      className="absolute right-3 bottom-[15rem] sm:bottom-auto sm:top-[3.75rem] z-10 flex w-[min(22rem,calc(100%-1.5rem))] flex-col gap-2 rounded-lg border border-border bg-bg-elevated p-3 text-xs shadow-lg"
    >
      <div className="flex items-center gap-2">
        <AlertTriangle size={14} className="shrink-0 text-warn" aria-hidden="true" />
        <span className="min-w-0 flex-1 font-medium text-text">
          {name} · {i18nT(connecting ? 'components.instancesViewport.connecting' : 'components.offlineReading.tunnel_down')}
        </span>
        {/* Reconnects the tunnel only: the panel's Retry also reloads the pane,
            which would drop the page this card keeps readable. */}
        <Btn primary type="button" disabled={connecting} onClick={onReconnect} className="shrink-0 px-2.5 py-1 text-xs">
          <RefreshCw size={12} className={connecting ? 'animate-spin motion-reduce:animate-none' : ''} aria-hidden="true" /> {i18nT('components.offlineReading.reconnect')}
        </Btn>
      </div>
      {!connecting && error && (
        // Same hand-off as the panel. `onHandoff` shows Local, which hides the
        // pane without unmounting it, so its page and draft stay.
        <ErrorNotice
          variant="inline"
          className="max-h-24 overflow-auto text-left text-xs"
          message={error}
          report={report ?? undefined}
          askAgent={!!report}
          onHandoff={onHandoff}
          testId="instances-viewport-kept-pane-error"
        />
      )}
    </div>
  )
}
