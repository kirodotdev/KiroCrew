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
 *    while this document is visible. A check while a deadline is pending sends
 *    nothing, and each ping replaces the last nonce, so at most one is ever
 *    outstanding. The pane answers `mc-embedded-alive` with the same nonce,
 *    synchronously, for its whole document lifetime.
 *  - A reply counts only from the pane iframe's own window and only with a nonce
 *    of the current generation. Each load starts a new generation and forgets
 *    every older nonce, so a late answer from the document being replaced cannot
 *    renew the one that replaced it.
 *  - After a load, one missed LOAD_DEADLINE_MS revokes the lease (a new document
 *    must boot). The deadline runs from the first load nobody has answered: a
 *    later load rotates the nonce but keeps it, so a document that keeps
 *    reloading itself faster than the deadline cannot stay ready. Otherwise
 *    CHECK_MISSES_TO_REVOKE consecutive missed CHECK_DEADLINE_MS deadlines do,
 *    so one long task in the pane is no verdict.
 *    Revoking clears readiness, so the load watchdog, its error panel and Retry
 *    take over. A load never clears readiness by itself: a new document can
 *    announce ready before its iframe `load` fires (see paneLoadFailure.ts).
 *  - A valid reply restores readiness without a remount, but only readiness the
 *    lease itself revoked: a pane cleared for any other reason (a reload) is
 *    ready only once its app announces `mc-embedded-ready`, because the answer
 *    comes from main.tsx before the app and its bridge mount. A restoring
 *    reply also clears a stale `timedOut` verdict, so a later revocation
 *    starts a fresh watchdog instead of showing the old panel at once.
 *  - A replacement can start while a revoked document's ping is still pending
 *    (a token re-mint or reconnect changes the pane's URL before its iframe
 *    `load` fires). Such a reply is from the document being replaced, so it
 *    restores nothing.
 *  - Only a pane that announced `lease: 1` in `mc-embedded-ready` is pinged or
 *    held to a deadline. A Remote Crew on an older version never answers, so it
 *    keeps the one-shot readiness it always had. Each announcement sets this
 *    afresh (a crew rolled back to an older version stops being pinged), and
 *    between announcements it carries over to later loads, so a dead
 *    replacement document, which announces nothing, is still caught.
 *  - A pane the viewport gave up on (its auth re-mint budget ran out) is not
 *    revived by a pending reply, and a lease-capable one keeps its panel and
 *    Retry through a later `mc-embedded-ready` until the user presses Retry.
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
  /** The one outstanding ping. A new ping replaces it, so at most one nonce is
   *  ever valid; it stays valid after its deadline so a late reply still counts. */
  nonce: string | undefined
  timer: number | undefined
  /** The pending timer is a load deadline (not a check's). */
  loadDeadline: boolean
  misses: number
  /** The pane announced lease support (see the file comment). */
  capable: boolean
  /** Given up on (see `invalidate`): readiness is held off until Retry. */
  givenUp: boolean
  /** Readiness was cleared by this lease, so a reply may restore it. */
  revoked: boolean
  /** The document the lease revoked (see `documentKey`): only it may be restored. */
  revokedDocument: string
}

// What `setWarm` reloads the pane on (instancesSlice): a relayed pane's URL holds
// only its capability, a direct pane's its port and token. A different key means
// a replacement document has started, even before its iframe `load` fires.
const documentKey = (w: { port: number; token: string; relayCapability?: string } | undefined): string =>
  JSON.stringify(!w ? [] : w.relayCapability ? [w.relayCapability] : [w.port, w.token])

export interface PaneLease {
  /** Tell the pane its readiness was recorded, so it stops re-announcing,
   *  and start its lease when it announced support. */
  ready(id: string, lease: boolean): void
  /** The pane's iframe fired `load`: start a new lease generation. */
  loaded(id: string, el: HTMLIFrameElement): void
  /** Ask the pane to prove it is alive; revoke after repeated misses. */
  check(id: string): void
  /** Consume an `mc-embedded-alive` message. True when `data` is one, valid or not. */
  accept(id: string, data: { type?: unknown; nonce?: unknown }, source: MessageEventSource | null): boolean
  /** The viewport gave up on this pane: forget the pending nonce and the restore
   *  permission, so no reply can revive it and hide Retry. */
  invalidate(id: string): void
  /** True when a lease-capable pane's ready announcement must not hide Retry,
   *  because the lease was given up on (see `invalidate`) and Retry has not
   *  reopened it. */
  holdsRetry(id: string, lease: boolean): boolean
  /** A user Retry: readiness may be recorded again. */
  retried(id: string): void
}

let nonceSeq = 0

export function usePaneLease(opts: {
  iframeRefs: MutableRefObject<Map<string, HTMLIFrameElement>>
  activeId: string | null
  paneTargetOrigin: (id: string, port: number) => string
  setTimedOut: Dispatch<SetStateAction<Record<string, boolean>>>
}): PaneLease {
  const store = useAppStore()
  const dispatch = useAppDispatch()
  const optsRef = useRef(opts)
  optsRef.current = opts
  const leasesRef = useRef(new Map<string, Lease>())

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
        l = { nonce: undefined, timer: undefined, loadDeadline: false, misses: 0, capable: false, givenUp: false, revoked: false, revokedDocument: '' }
        leasesRef.current.set(id, l)
      }
      return l
    }
    const ping = (id: string, l: Lease): boolean => {
      const nonce = `${++nonceSeq}`
      if (!post(id, { type: 'mc-embedded-ping', v: 1, nonce })) return false
      l.nonce = nonce
      return true
    }
    const revoke = (id: string, l: Lease, after: 'load' | 'check') => {
      const wasReady = !!store.getState().instances.ready?.[id]
      paneLog('lease-lost', { id, after, wasReady })
      if (!wasReady) return
      dispatch(clearPaneReady(id))
      l.revoked = true
      l.revokedDocument = documentKey(store.getState().instances.warm[id])
    }
    const stopTimer = (l: Lease) => {
      if (l.timer !== undefined) window.clearTimeout(l.timer)
      l.timer = undefined
      l.loadDeadline = false
    }
    const check = (id: string) => {
      const l = leaseOf(id)
      if (!l.capable) return
      // A pending deadline (the load's, or a check's) already covers this check:
      // no new nonce while one is outstanding.
      if (l.timer !== undefined || !ping(id, l)) return
      l.timer = window.setTimeout(() => {
        l.timer = undefined
        l.misses += 1
        if (l.misses < CHECK_MISSES_TO_REVOKE) return
        l.misses = 0
        revoke(id, l, 'check')
      }, CHECK_DEADLINE_MS)
    }
    return {
      ready: (id, capable) => {
        post(id, { type: 'mc-embedded-ack', v: 1 })
        const l = leaseOf(id)
        l.capable = capable
        if (!capable) {
          stopTimer(l)
          l.nonce = undefined
          l.misses = 0
        }
        // A challenge is pending, possibly sent to the document this one
        // replaced: send the same nonce to this document so it can answer
        // before the deadline. The deadline is not extended.
        if (capable && l.timer !== undefined && l.nonce !== undefined) {
          post(id, { type: 'mc-embedded-ping', v: 1, nonce: l.nonce })
          return
        }
        check(id)
      },
      loaded: (id, el) => {
        if (frameDocumentState(el) === 'about:blank') return
        const l = leaseOf(id)
        const unansweredLoad = l.capable && l.loadDeadline
        if (!unansweredLoad) stopTimer(l)
        l.nonce = undefined
        l.misses = 0
        l.revoked = false
        if (!l.capable || !ping(id, l) || unansweredLoad) return
        l.loadDeadline = true
        l.timer = window.setTimeout(() => {
          l.timer = undefined
          l.loadDeadline = false
          revoke(id, l, 'load')
        }, LOAD_DEADLINE_MS)
      },
      check,
      accept: (id, data, source) => {
        if (data.type !== 'mc-embedded-alive') return false
        const l = leasesRef.current.get(id)
        const win = optsRef.current.iframeRefs.current.get(id)?.contentWindow
        if (!l || !win || source !== win || typeof data.nonce !== 'string' || data.nonce !== l.nonce) return true
        stopTimer(l)
        l.nonce = undefined
        l.misses = 0
        // A replacement already started (a new token or capability): the reply
        // is from the document being replaced and must not mark its successor
        // ready. Drop the restore and the old nonce now, not at the next load.
        if (l.revoked && documentKey(store.getState().instances.warm[id]) !== l.revokedDocument) {
          l.revoked = false
          return true
        }
        if (l.revoked) {
          l.revoked = false
          dispatch(setPaneReady(id))
          paneLog('lease-renewed', { id })
          optsRef.current.setTimedOut(prev => (prev[id] ? { ...prev, [id]: false } : prev))
        }
        return true
      },
      invalidate: id => {
        const l = leaseOf(id)
        stopTimer(l)
        l.nonce = undefined
        l.misses = 0
        l.revoked = false
        l.givenUp = true
      },
      holdsRetry: (id, capable) => capable && !!leasesRef.current.get(id)?.givenUp,
      retried: id => {
        const l = leasesRef.current.get(id)
        if (l) l.givenUp = false
      },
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

  // A pane that is no longer warm takes its lease with it.
  const warm = useAppSelector(s => s.instances.warm)
  useEffect(() => {
    for (const [id, l] of leasesRef.current) {
      if (warm[id]) continue
      if (l.timer !== undefined) window.clearTimeout(l.timer)
      leasesRef.current.delete(id)
    }
  }, [warm])
  useEffect(() => () => {
    for (const l of leasesRef.current.values()) if (l.timer !== undefined) window.clearTimeout(l.timer)
  }, [])

  return lease
}
