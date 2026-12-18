/**
 * The parent half of a remote-crew pane's readiness: the ack that ends the
 * pane's `mc-embedded-ready` re-announce (see EmbeddedHostBridge), and the lease
 * that keeps that readiness true only while the pane's document still answers.
 * Extracted from InstancesViewport so the viewport stays under the file-size cap.
 *
 * Without the lease, `ready` meant "was ready once": after the ack nothing
 * re-checked a still-mounted pane, and the load watchdog skips a ready pane, so
 * a pane whose document died later (a failed reload, a browser error page, a
 * module graph that never finishes, an HTTP error document) stayed blank with
 * no error panel and no Retry. The lease is a plain `postMessage` exchange, so
 * it works with or without the desktop bridge and for relayed panes alike:
 *
 *  - The parent posts `mc-embedded-ping {nonce}` after every iframe load that is
 *    not the initial about:blank, when the pane announces readiness, when it
 *    becomes the active pane, and every CHECK_INTERVAL_MS for the active pane
 *    while this document is visible. The pane answers `mc-embedded-alive` with
 *    the same nonce, synchronously, for its whole document lifetime.
 *  - A reply counts only from the pane iframe's own window and only with a nonce
 *    of the current generation. Each load starts a new generation and forgets
 *    every older nonce, so a late answer from the document being replaced cannot
 *    renew the one that replaced it.
 *  - After a load, one missed LOAD_DEADLINE_MS revokes the lease (a new document
 *    must boot). Otherwise CHECK_MISSES_TO_REVOKE consecutive missed
 *    CHECK_DEADLINE_MS deadlines do, so one long task in the pane is no verdict.
 *    Revoking clears readiness, so the load watchdog, its error panel and Retry
 *    take over. A load never clears readiness by itself: a new document can
 *    announce ready before its iframe `load` fires (see paneLoadFailure.ts).
 *  - A valid reply restores readiness without a remount and clears a stale
 *    `timedOut` verdict, so a later revocation starts a fresh watchdog instead
 *    of showing the old panel at once.
 *  - A revocation of a ready pane re-mints it once. The next automatic re-mint
 *    waits for a valid reply or a Retry, so a false miss cannot become a
 *    remount loop.
 */
import { useEffect, useRef, useState, type Dispatch, type MutableRefObject, type SetStateAction } from 'react'
import { useAppDispatch, useAppSelector, useAppStore } from '../store'
import { clearPaneReady, setPaneReady } from '../store/instancesSlice'
import { frameDocumentState, paneLog } from '../lib/paneLog'

const LOAD_DEADLINE_MS = 15_000
const CHECK_INTERVAL_MS = 10_000
const CHECK_DEADLINE_MS = 5_000
const CHECK_MISSES_TO_REVOKE = 2

interface Lease {
  nonces: Set<string>
  timer: number | undefined
  misses: number
}

export interface PaneLease {
  /** Tell the pane its readiness was recorded, so it stops re-announcing. */
  ack(id: string): void
  /** The pane's iframe fired `load`: start a new lease generation. */
  loaded(id: string, el: HTMLIFrameElement): void
  /** Ask the pane to prove it is alive; revoke after repeated misses. */
  check(id: string): void
  /** Consume an `mc-embedded-alive` message. True when `data` is one, valid or not. */
  accept(id: string, data: { type?: unknown; nonce?: unknown }, source: MessageEventSource | null): boolean
  /** Forget pending nonces, so no reply can revive a pane given up on elsewhere. */
  invalidate(id: string): void
  /** A user Retry: the pane may re-mint automatically again. */
  retried(id: string): void
}

let nonceSeq = 0

export function usePaneLease(opts: {
  iframeRefs: MutableRefObject<Map<string, HTMLIFrameElement>>
  activeId: string | null
  paneTargetOrigin: (id: string, port: number) => string
  setTimedOut: Dispatch<SetStateAction<Record<string, boolean>>>
  remint: (id: string) => Promise<void>
}): PaneLease {
  const store = useAppStore()
  const dispatch = useAppDispatch()
  const optsRef = useRef(opts)
  optsRef.current = opts
  const leasesRef = useRef(new Map<string, Lease>())
  const remintedRef = useRef(new Set<string>())

  const [lease] = useState<PaneLease>(() => {
    const post = (id: string, msg: Record<string, unknown>): boolean => {
      const win = optsRef.current.iframeRefs.current.get(id)?.contentWindow
      const w = store.getState().instances.warm[id]
      if (!win || !w) return false
      try {
        win.postMessage(msg, optsRef.current.paneTargetOrigin(id, w.port))
        return true
      } catch {
        return false // frame mid-navigation: the deadline decides
      }
    }
    const leaseOf = (id: string): Lease => {
      let l = leasesRef.current.get(id)
      if (!l) {
        l = { nonces: new Set(), timer: undefined, misses: 0 }
        leasesRef.current.set(id, l)
      }
      return l
    }
    const ping = (id: string, l: Lease): boolean => {
      const nonce = `${++nonceSeq}`
      if (!post(id, { type: 'mc-embedded-ping', v: 1, nonce })) return false
      l.nonces.add(nonce)
      return true
    }
    const revoke = (id: string, after: 'load' | 'check') => {
      const wasReady = !!store.getState().instances.ready?.[id]
      paneLog('lease-lost', { id, after, wasReady })
      if (!wasReady) return
      dispatch(clearPaneReady(id))
      if (remintedRef.current.has(id)) return
      remintedRef.current.add(id)
      void optsRef.current.remint(id)
    }
    const stopTimer = (l: Lease) => {
      if (l.timer !== undefined) window.clearTimeout(l.timer)
      l.timer = undefined
    }
    return {
      ack: id => { post(id, { type: 'mc-embedded-ack', v: 1 }) },
      loaded: (id, el) => {
        if (frameDocumentState(el) === 'about:blank') return
        const l = leaseOf(id)
        stopTimer(l)
        l.nonces = new Set()
        l.misses = 0
        if (!ping(id, l)) return
        l.timer = window.setTimeout(() => {
          l.timer = undefined
          revoke(id, 'load')
        }, LOAD_DEADLINE_MS)
      },
      check: id => {
        const l = leaseOf(id)
        // A pending deadline (the load's, or a check's) already covers this ping.
        if (!ping(id, l) || l.timer !== undefined) return
        l.timer = window.setTimeout(() => {
          l.timer = undefined
          l.misses += 1
          if (l.misses < CHECK_MISSES_TO_REVOKE) return
          l.misses = 0
          revoke(id, 'check')
        }, CHECK_DEADLINE_MS)
      },
      accept: (id, data, source) => {
        if (data.type !== 'mc-embedded-alive') return false
        const l = leasesRef.current.get(id)
        const win = optsRef.current.iframeRefs.current.get(id)?.contentWindow
        if (!l || !win || source !== win || typeof data.nonce !== 'string' || !l.nonces.has(data.nonce)) return true
        stopTimer(l)
        l.nonces.clear()
        l.misses = 0
        remintedRef.current.delete(id)
        if (!store.getState().instances.ready?.[id]) {
          dispatch(setPaneReady(id))
          paneLog('lease-renewed', { id })
        }
        optsRef.current.setTimedOut(prev => (prev[id] ? { ...prev, [id]: false } : prev))
        return true
      },
      invalidate: id => {
        const l = leasesRef.current.get(id)
        if (!l) return
        stopTimer(l)
        l.nonces.clear()
        l.misses = 0
      },
      retried: id => { remintedRef.current.delete(id) },
    }
  })

  // The visible active pane is re-checked on activation and on a timer. Hidden
  // warm panes are checked only on load and readiness: a background pane may be
  // throttled, and the watchdog only ever watches the active pane anyway.
  const { activeId } = opts
  const activeReady = useAppSelector(s => !!activeId && !!s.instances.ready?.[activeId])
  useEffect(() => {
    if (!activeId || !activeReady) return
    lease.check(activeId)
    const t = window.setInterval(() => {
      if (document.visibilityState === 'visible') lease.check(activeId)
    }, CHECK_INTERVAL_MS)
    return () => window.clearInterval(t)
  }, [activeId, activeReady, lease])

  // A pane that is no longer warm takes its lease and re-mint budget with it.
  const warm = useAppSelector(s => s.instances.warm)
  useEffect(() => {
    for (const [id, l] of leasesRef.current) {
      if (warm[id]) continue
      if (l.timer !== undefined) window.clearTimeout(l.timer)
      leasesRef.current.delete(id)
      remintedRef.current.delete(id)
    }
  }, [warm])
  useEffect(() => () => {
    for (const l of leasesRef.current.values()) if (l.timer !== undefined) window.clearTimeout(l.timer)
  }, [])

  return lease
}
