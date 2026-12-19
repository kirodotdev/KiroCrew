/** The delivery-warning strip's state and exit, shared by both chat surfaces so neither spells
 *  them on its own. */
import { useCallback, useEffect, useRef } from 'react'
import { useAppDispatch, useAppSelector, useAppStore, type AppDispatch, type RootState } from '../store'
import { appendSlotMessage, confirmOptimisticSend, dropUnconfirmedRow, endLocalTurn, refreshSlot, retireRecoveredNotice, selectPendingTurn, selectSendAccepted, selectSlotMessages, selectSlotRunEpoch, selectSlotStreamState } from '../store/chatSlice'
import {
  adoptRecoveredSends, claimRecoveredSends, deliveryWarningsFor, dismissDeliveryWarnings, markSendUnrecorded, pruneDeliveryWarnings, releaseRecoveredSends, removedSendsFor,
  takeRemovedSend, useDeliveryWarnings, type DeliveryWarningSurface,
} from '../utils/deliveryWarning'
import { forgetSendRecovery } from '../utils/sendRecoveryStore'
import { acceptedInHistory, checkSlotHistory, type SlotHistoryCheck } from '../utils/recoveredSendHistory'
import { i18nT } from '../i18n/t'

/** Pending means the optimistic row is still on screen and no row anywhere confirms or queues
 *  the send: confirmed, queued, cleared and refetched-away sends have nothing left to hand back. */
const sendPending = (state: RootState, slot: string, sendId: string): boolean =>
  !selectSendAccepted(state, slot, sendId) &&
  selectSlotMessages(state, slot).some(m => m.role === 'user' && m.meta?.sendId === sendId && !!m.meta?.optimistic)

/** For the receipt paths: a removed send whose late receipt still lands must say so, because the
 *  composer now holds a copy of a delivered message. */
export function announceIfRemovedSendDelivered(dispatch: AppDispatch, slot: string, sendId: string): void {
  const how = takeRemovedSend(slot, sendId)
  if (how === 'recovered') dispatch(retireRecoveredNotice({ slot, sendId }))
  if (how) postNotice(dispatch, slot, how === 'recovered' ? 'pages.chatPage.delivery_recovered_delivered' : 'pages.chatPage.delivery_removed_delivered')
}

const postNotice = (dispatch: AppDispatch, slot: string, key: string, meta?: Record<string, unknown>) =>
  dispatch(appendSlotMessage({ slot, message: { role: 'notice', content: '\u26A0\uFE0F ' + i18nT(key), cls: '', ...(meta ? { meta } : {}) } }))

interface SlotStore { getState: () => RootState; dispatch: AppDispatch }

/** When, after a send's `response-late` receipt, an open page reads the chat's rows for it: 3 s and
 *  13 s after the deadline. Two reads, because a POST the gateway is still handling at the first one
 *  can write its row later. Each read may take up to `UNRECORDED_SEND_READ_TIMEOUT_MS`, so the
 *  second one can answer as late as 17 s after the deadline. */
export const UNRECORDED_SEND_READS_MS = [3_000, 13_000] as const
/** How long one read may take before it counts as failed. */
export const UNRECORDED_SEND_READ_TIMEOUT_MS = 4_000

/** For the receipt paths: after a send ends `response-late`, read the chat's rows for it, as a
 *  reload does, so an open page does not show a running turn for a send nothing will settle.
 *  - A read finds the row: the bubble is confirmed, as a late echo would. When that read also says
 *    the chat is not running, the local turn ends and the slot is refreshed once (`refreshSlot`),
 *    so the reply the tab missed shows.
 *  - A read finds the send only in the chat's queue: nothing is confirmed and the slot is refreshed
 *    once, so the queue card replaces the bubble as a `queue_push` would.
 *  - Both reads find no row and the later one says the chat is not running: only the local turn
 *    ends (Stop goes). The bubble, the strip and its Remove exit stay, and the strip says the chat
 *    has no record of the message yet. Nothing is dropped and no text moves: the gateway may still
 *    be inside the POST and write the row later, so the page must not invite a second send.
 *  - Anything else (a failed or timed-out read, a running chat) leaves today's state.
 *  The check stands down when `live()` turns false, the send settles some other way, Stop ends its
 *  turn or a newer turn starts on `slot`. Only `slot` is touched. `done` runs once when the check
 *  ends for any reason. Returns the cancel. */
export function checkUnrecordedSendSoon(
  store: SlotStore,
  slot: string,
  surface: DeliveryWarningSurface,
  sendId: string,
  live: () => boolean = () => true,
  done: () => void = () => {},
): () => void {
  let cancelled = false
  const timers = new Set<ReturnType<typeof setTimeout>>()
  const reads = new Set<AbortController>()
  const cancel = () => {
    if (cancelled) return
    cancelled = true
    for (const t of timers) clearTimeout(t)
    timers.clear()
    for (const r of reads) r.abort()
    done()
  }
  const warned = () => !cancelled && live() && sendPending(store.getState(), slot, sendId)
    ? deliveryWarningsFor(slot).find(r => r.surface === surface && r.sendId === sendId)
    : undefined
  // Still this send's own turn: no Stop, no newer turn, no frames streaming.
  const current = () => {
    const rec = warned()
    const state = store.getState()
    return rec && selectSlotRunEpoch(state, slot) === rec.epoch && selectPendingTurn(state, slot) && selectSlotStreamState(state, slot) === 'idle' ? rec : undefined
  }
  const start = Date.now()
  const at = (ms: number, fn: () => void) => {
    const t = setTimeout(() => { timers.delete(t); fn() }, Math.max(0, ms - (Date.now() - start)))
    timers.add(t)
  }
  const read = (): Promise<SlotHistoryCheck | null> => {
    const ac = new AbortController()
    reads.add(ac)
    const deadline = setTimeout(() => ac.abort(), UNRECORDED_SEND_READ_TIMEOUT_MS)
    const aborted = new Promise<null>(resolve => ac.signal.addEventListener('abort', () => resolve(null), { once: true }))
    return Promise.race([checkSlotHistory(slot, [sendId], ac.signal), aborted]).finally(() => { clearTimeout(deadline); reads.delete(ac) })
  }
  /** A read that found the row: confirm, and end and refresh the turn it shows has stopped. A send
   *  found only in the queue is not confirmed: the slot refresh hydrates its queue card, which
   *  replaces the pending bubble, so a later cancel of that card leaves no bubble that looks sent.
   *  `true` once settled. */
  const confirmed = (seen: SlotHistoryCheck | null): boolean => {
    if (!seen?.found.has(sendId)) return false
    if (!warned()) return true
    if (seen.queuedOnly.has(sendId)) {
      void store.dispatch(refreshSlot(slot))
      return true
    }
    const ended = seen.running === false && !!current()
    store.dispatch(confirmOptimisticSend({ slot, sendId }))
    pruneDeliveryWarnings(slot, id => sendPending(store.getState(), slot, id))
    if (ended) {
      store.dispatch(endLocalTurn(slot))
      void store.dispatch(refreshSlot(slot))
    }
    return true
  }
  at(UNRECORDED_SEND_READS_MS[0], () => {
    if (!current()) return cancel()
    void read().then(first => {
      if (confirmed(first) || !current()) return cancel()
      at(UNRECORDED_SEND_READS_MS[1], () => {
        if (!current()) return cancel()
        void read().then(second => {
          if (!confirmed(second) && first && second && second.running === false && current()) {
            markSendUnrecorded(slot, sendId)
            store.dispatch(endLocalTurn(slot))
          }
          cancel()
        })
      })
    })
  })
  return cancel
}

export interface RecoveredSends {
  ids: readonly string[]
  /** Their text is already in the draft. */
  applied: boolean
}

export interface DeliveryWarningStripHost<P> {
  slot: string | null | undefined
  surface: DeliveryWarningSurface
  /** The slot at click time, which can differ from the last render's. */
  currentSlot: () => string | null | undefined
  /** The surface's own send-failure restore; `true` once its own write stored the text, which retires the records. */
  restore: (slot: string, sent: P, recovered?: RecoveredSends) => boolean | void
  /** Whether an earlier page load already merged this send into `slot`'s draft, so it is not appended twice. */
  applied?: (slot: string, sendId: string) => boolean
  merge: (earlier: P, later: P) => P
  /** A crewmate pane draws no notice rows, so it could not say a removed send arrived. */
  disabled?: boolean
  /** Whether `slot`'s transcript loaded; a recovered send is then checked against the server's history. */
  ready: boolean
  parse: (sent: unknown) => P | null
}

export function useDeliveryWarningStrip<P>(host: DeliveryWarningStripHost<P>): { show: boolean; noRecord: boolean; onDismiss: () => void } {
  const { slot, surface, currentSlot, restore, merge, disabled, ready, parse, applied: wasApplied } = host
  const dispatch = useAppDispatch()
  const store = useAppStore()
  const records = useDeliveryWarnings(slot)
  // One selector, one primitive: 0 no pending send here, 1 pending, 2 pending and every such send
  // was read twice and found missing. A second selector would run on every store change.
  const warn = useAppSelector(state => {
    const live = slot ? records.filter(r => r.surface === surface && sendPending(state, slot, r.sendId)) : []
    return live.length === 0 ? 0 : live.every(r => r.unrecorded) ? 2 : 1
  })
  const pending = warn > 0
  const noRecord = warn === 2
  const removedIds = removedSendsFor(slot)
  const acceptedRemoved = useAppSelector(state =>
    slot ? removedIds.filter(id => selectSendAccepted(state, slot, id)).join('\n') : '')

  useEffect(() => {
    if (slot && records.length) pruneDeliveryWarnings(slot, id => sendPending(store.getState(), slot, id))
  }, [slot, records, pending, store])

  // Read through a ref: a host re-render must not cancel a history check already in flight.
  const recoverWith = useRef({ restore, merge, parse, wasApplied })
  recoverWith.current = { restore, merge, parse, wasApplied }

  useEffect(() => {
    if (!slot || disabled || !ready) return
    const claims = claimRecoveredSends(slot, surface)
    if (!claims.length) return
    const ids = claims.map(r => r.sendId)
    const wasIn = new Set(claims.filter(r => recoverWith.current.wasApplied?.(slot, r.sendId) === true).map(r => r.sendId))
    let live = true
    let adopted: string[] = []
    const sendIdsOf = (r: { sendId: string; resentAs?: string[] }) => [r.sendId, ...(r.resentAs ?? [])]
    void acceptedInHistory(slot, [...new Set(claims.flatMap(sendIdsOf))]).then(seen => {
      if (!live) return
      // Undecidable: hand nothing back and keep every record for the next load to check again.
      if (seen === null) { releaseRecoveredSends(slot, ids); return }
      const { restore: put, merge: fold, parse: read, wasApplied: already } = recoverWith.current
      const back: Array<{ sendId: string; sent: P }> = []
      const stay: string[] = []
      let delivered = false
      for (const rec of claims) {
        const accepted = sendIdsOf(rec).some(id => seen.has(id) || selectSendAccepted(store.getState(), slot, id))
        // The draft let go of it during the check (an edit cannot, a send or clear can): left for that exit to decide.
        if (!accepted && wasIn.has(rec.sendId) && already?.(slot, rec.sendId) !== true) { stay.push(rec.sendId); continue }
        const sent = accepted ? null : read(rec.sent)
        if (sent === null) { delivered ||= accepted && wasIn.has(rec.sendId); forgetSendRecovery(slot, rec.sendId); continue }
        back.push({ sendId: rec.sendId, sent })
      }
      if (delivered) postNotice(dispatch, slot, 'pages.chatPage.delivery_recovered_delivered')
      adopted = [...back.map(b => b.sendId), ...stay]
      releaseRecoveredSends(slot, ids.filter(id => !adopted.includes(id)))
      if (!back.length) return
      adoptRecoveredSends(slot, claims.filter(r => back.some(b => b.sendId === r.sendId)))
      const handBack = (group: Array<{ sendId: string; sent: P }>, isApplied: boolean) => {
        if (!group.length) return
        const groupIds = group.map(b => b.sendId)
        if (put(slot, group.map(b => b.sent).reduce(fold), { ids: groupIds, applied: isApplied }) === true) for (const id of groupIds) forgetSendRecovery(slot, id)
      }
      const inDraft = back.filter(b => wasIn.has(b.sendId))
      const putBack = back.filter(b => !inDraft.includes(b))
      handBack(putBack, false)
      handBack(inDraft, true)
      if (!putBack.length) return
      const recoveredNoticeFor = claims.filter(r => putBack.some(b => b.sendId === r.sendId)).map(sendIdsOf)
      postNotice(dispatch, slot, 'pages.chatPage.delivery_recovered_after_reload', { recoveredNoticeFor })
    })
    return () => {
      live = false
      releaseRecoveredSends(slot, ids.filter(id => !adopted.includes(id)))
    }
  }, [slot, disabled, ready, surface, store, dispatch])

  useEffect(() => {
    if (!slot || !acceptedRemoved) return
    for (const id of acceptedRemoved.split('\n')) announceIfRemovedSendDelivered(dispatch, slot, id)
  }, [slot, acceptedRemoved, dispatch])

  const onDismiss = useCallback(() => {
    const at = currentSlot()
    if (!at || disabled) return
    dismissDeliveryWarnings<P>(at, surface, {
      stillPending: sendId => sendPending(store.getState(), at, sendId),
      dropRow: (sendId, epoch) => {
        dispatch(dropUnconfirmedRow({ slot: at, sendId }))
        if (selectSlotRunEpoch(store.getState(), at) === epoch) dispatch(endLocalTurn(at))
      },
      restore: (sent, ids) => restore(at, sent, { ids, applied: false }),
      merge,
    })
  }, [currentSlot, disabled, surface, dispatch, store, restore, merge])

  return { show: pending && !disabled, noRecord, onDismiss }
}
