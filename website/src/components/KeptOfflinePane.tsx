/**
 * A remote crew pane the hub keeps on screen while its tunnel is down (the page
 * announced `offlineReading`): its state, the reconnect that keeps its document,
 * and the card that offers the reconnect. InstancesViewport owns the panes; this
 * module holds what only a kept pane needs.
 */
import { useCallback, useEffect, useRef, useState, type MutableRefObject } from 'react'
import { AlertTriangle, RefreshCw, X } from 'lucide-react'
import { motion } from 'framer-motion'
import { useReducedMotion } from '../hooks/useReducedMotion'
import type { InstanceView } from '../api/client'
import { useAppSelector, type AppDispatch } from '../store'
import { useQueryClient } from '@tanstack/react-query'
import { setPaneReady } from '../store/instancesSlice'
import ErrorNotice from './ErrorNotice'
import { Btn, IconButton } from './ui'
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
  /** The src of a kept page: the next same-port mint for that page does not
   *  navigate it (`holdKeptSrc`). Armed while the pane is kept, and by the
   *  card's Reconnect. */
  hold: Record<string, string>
  /** When an armed hold lapses: HOLD_GRACE_MS after the outage ends, so the
   *  reconnect's mint (automatic or the card's) is held and a hold left by a
   *  tunnel that healed itself does not outlive it. */
  until: Record<string, number>
  /** A mint `holdKeptSrc` just held: its page never left, so it is still ready. */
  heldReady: Record<string, string>
  /** Panes whose card Reconnect has not settled: their hold does not lapse on
   *  `until`, since the same-port credential may arrive after it. */
  pending: Record<string, true>
  /** Panes waiting on an auth-recovery mint: no hold is armed for them until
   *  that credential has reached the document. `true` while the mint is asked
   *  for; the token it committed once it did (`settleRecoveryMint`), and only
   *  the load carrying that token is let through by `holdKeptSrc`. */
  recovering: Record<string, true | string>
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
  const refs = useRef<KeptRefs>({ hold: {}, until: {}, heldReady: {}, recovering: {}, pending: {} }).current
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
  warm: boolean; live: boolean; timedOut: boolean; ready: boolean; src: string | undefined
}, now: number = Date.now()): { keep: boolean; showCard: boolean } {
  const keep = id !== null && pane.warm && !pane.live && !pane.timedOut && pane.ready && !!kept.readsRef.current[id]
  const { hold, until } = kept.refs
  if (id !== null && keep && pane.src && !kept.refs.recovering[id]) { hold[id] = pane.src; delete until[id] }
  else if (id !== null && hold[id] && until[id] === undefined) until[id] = now + HOLD_GRACE_MS
  // The card: the tunnel is not connected and the pane does not yet say it is back.
  return { keep, showCard: keep && kept.paneOnline[id] !== true }
}

/** How long a hold outlives the outage it was armed in. */
export const HOLD_GRACE_MS = 15_000

/** The card's Reconnect: hold the next same-port mint for the page on screen.
 *  `disarm` runs once the connect settles, so a mint that never came (a failed
 *  connect, an unchanged token) leaves no hold behind. */
export function armHold(kept: KeptRefs, id: string, src: string | undefined): () => void {
  if (src) { kept.hold[id] = src; kept.pending[id] = true }
  return () => { delete kept.pending[id]; if (kept.hold[id] === src) delete kept.hold[id] }
}

/** srcFor's hold: a same-port mint for the kept page, with no Retry asked for,
 *  keeps that page's src while the load key moves on. Null when it does not
 *  apply. */
export function holdKeptSrc(
  kept: KeptRefs, id: string, cached: { load: string; src: string } | undefined,
  load: string, port: number, seq: number, relayed: boolean,
): { load: string; src: string } | null {
  // An auth-recovery mint navigates, whatever was armed since it was asked for:
  // the load carrying the token that mint committed, and no other one.
  const minted = kept.recovering[id]
  if (typeof minted === 'string' && cached && cached.load !== load && (relayed || load.split('|')[1] === minted)) {
    delete kept.recovering[id]; delete kept.hold[id]; delete kept.until[id]
    return null
  }
  const armed = kept.hold[id]
  if (armed && !kept.pending[id] && kept.until[id] !== undefined && Date.now() > kept.until[id]) { delete kept.hold[id]; delete kept.until[id] }
  if (!kept.hold[id] || !cached || relayed || cached.src !== armed) return null
  if (!cached.load.startsWith(`${port}|`) || !cached.load.endsWith(`||${seq}`)) return null
  // Left armed: this runs during render, which React may repeat, and the hold
  // lapses on its own HOLD_GRACE_MS after the outage.
  kept.heldReady[id] = cached.src
  return { load, src: cached.src }
}

/** Drop any hold, so the next credential navigates the pane: an auth-recovery
 *  mint has to reach the document, which asks only once. */
export function releaseKept(kept: KeptRefs, id: string): void {
  delete kept.hold[id]
  delete kept.until[id]
  kept.recovering[id] = true
  delete kept.heldReady[id]
}

/** An auth-recovery mint finished: `token` is the credential it committed, or
 *  null when it committed none (refused, empty, or dropped). A mint that
 *  committed nothing leaves no recovery behind, so the next ordinary reconnect
 *  of a kept page is held as usual. */
export function settleRecoveryMint(kept: KeptRefs, id: string, token: string | null): void {
  if (kept.recovering[id] !== true) return
  if (token) kept.recovering[id] = token
  else delete kept.recovering[id]
}

/** The pane's iframe went away (evicted by the warm cap, or remounted): its
 *  page is gone, so nothing armed for it may hold or mark ready the next
 *  iframe, which has to load and announce for itself. */
export function forgetKept(kept: KeptRefs, id: string): void {
  delete kept.hold[id]
  delete kept.until[id]
  delete kept.pending[id]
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
  // The card sits over the pane's top-right controls (the side panel's tabs and
  // hide button), so the person can fold it into a small pill on the pane's
  // right edge, halfway down, where no control sits, and reach them. One node
  // moves between the two shapes (`layout`), and the pill keeps the card's
  // words, so it reads as the same card. A new outage mounts it unfolded.
  const [folded, setFolded] = useState(false)
  const reduce = useReducedMotion()
  const move = reduce ? { duration: 0 } : { type: 'spring', damping: 30, stiffness: 340, mass: 0.6 } as const
  const title = `${name} · ${i18nT(connecting ? 'components.instancesViewport.connecting' : 'components.offlineReading.tunnel_down')}`
  if (folded) {
    return (
      <motion.div
        layout
        transition={move}
        role="status"
        data-testid="instances-viewport-kept-pane-tunnel-folded"
        className="absolute right-1 top-[calc(50%_-_1rem)] z-10 rounded-full border border-border bg-bg-elevated shadow-lg"
      >
        <Btn
          type="button"
          onClick={() => setFolded(false)}
          title={i18nT('components.offlineReading.show_card')}
          className="h-8 max-w-[14rem] gap-1.5 rounded-full border-none px-2.5 py-0 text-[12px] font-medium"
        >
          <AlertTriangle size={14} className="shrink-0 text-warn" aria-hidden="true" />
          <span className="truncate">{title}</span>
        </Btn>
      </motion.div>
    )
  }
  return (
    // In a short pane the card rises from the bottom only as far as fits, so
    // Reconnect stays on screen.
    <motion.div
      layout
      transition={move}
      role="status"
      data-testid="instances-viewport-kept-pane-tunnel"
      className="absolute right-3 bottom-[min(15rem,max(0.75rem,calc(100%_-_9rem)))] sm:bottom-auto sm:top-[3.75rem] z-10 flex max-h-[calc(100%_-_1.5rem)] w-[min(22rem,calc(100%-1.5rem))] flex-col gap-2 overflow-auto rounded-lg border border-border bg-bg-elevated p-3 text-[12px] shadow-lg"
    >
      <div className="flex items-center gap-2">
        <AlertTriangle size={14} className="shrink-0 text-warn" aria-hidden="true" />
        <span className="min-w-0 flex-1 font-medium text-text">{title}</span>
        {/* Reconnects the tunnel only: the panel's Retry also reloads the pane,
            which would drop the page this card keeps readable. */}
        <Btn primary type="button" disabled={connecting} onClick={onReconnect} className="shrink-0 px-2.5 py-1 text-[12px]">
          <RefreshCw size={12} className={connecting ? 'animate-spin motion-reduce:animate-none' : ''} aria-hidden="true" /> {i18nT('components.offlineReading.reconnect')}
        </Btn>
        <IconButton
          data-testid="instances-viewport-kept-pane-tunnel-fold"
          onClick={() => setFolded(true)}
          title={i18nT('components.offlineReading.hide_card')}
          aria-label={i18nT('components.offlineReading.hide_card')}
          className="shrink-0"
        >
          <X size={14} aria-hidden="true" />
        </IconButton>
      </div>
      {!connecting && error && (
        // Same hand-off as the panel. `onHandoff` shows Local, which hides the
        // pane without unmounting it, so its page and draft stay.
        <ErrorNotice
          variant="inline"
          className="max-h-24 overflow-auto text-left text-[12px]"
          message={error}
          report={report ?? undefined}
          askAgent={!!report}
          onHandoff={onHandoff}
          testId="instances-viewport-kept-pane-error"
        />
      )}
    </motion.div>
  )
}
