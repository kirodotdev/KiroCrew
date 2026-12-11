/** Cross-window unread-badge sync: the read side of the relay.
 *
 * `markSlotUnread` reaches every window on its own (each holds a live WS and
 * badges any slot that is not ITS active slot), but `markSlotRead` was purely
 * window-local Redux + localStorage — reading a session in one dashboard
 * window left the bubble lit in every other one. This module carries the read
 * gesture to the gateway (`{type: 'slot_read', slot}`), which rebroadcasts it
 * to every owner window; each dispatches plain `markSlotRead` on receipt.
 *
 * The sender is a module-level indirection bound by `useWebSocket` while
 * mounted, for the same reason `emitSlotFocused` is one: read gestures happen
 * in code (chatSlice's `switchSlot`, the sidebar mark-as-read toggle, the
 * members surface) that has no access to the hook's socket. Before the hook
 * binds (or after it unmounts) the emitter is a no-op — the relay is a
 * best-effort optimization, never load-bearing: the local dispatch it rides
 * beside has already cleared THIS window.
 *
 * Emits are throttled per slot (leading + trailing edge). The arrival-branch
 * caller fires once per streamed row of a watched turn — tool events land
 * several per second — and dropping instead of coalescing would let a
 * final-row emit vanish inside the quiet window, leaving another window's
 * bubble lit until the next event. The trailing send makes the last read of
 * a burst always reach the wire.
 */
import type { ChatMessage } from '../types'
import { registerModuleStateReset } from './moduleStateReset'

const READ_RELAY_QUIET_MS = 1_000

type PendingEntry = { timer: ReturnType<typeof setTimeout>; again: boolean; ts?: string }

let sendSlotReadImpl: (slot: string, readTs?: string) => void = () => {}
const pending = new Map<string, PendingEntry>()
/** Newest ts of a row the gateway never saves (a permission row) that this
 *  window has received, per slot. The slot's `last_ts` skips those rows, so a
 *  read watermarked at `last_ts` alone could not cover the badge another
 *  window keeps for such a row. */
const unsavedRowTs = new Map<string, string>()

/** Record an unsaved row's server ts for `slot`. useWebSocket only. */
export function noteUnsavedRowTs(slot: string, ts: string | undefined): void {
  if (!slot || !ts) return
  const next = newerTs(unsavedRowTs.get(slot), ts)
  if (next !== undefined) unsavedRowTs.set(slot, next)
}

/** Newest row ts per slot this window counts as read before a saved read covers it: shown here, or relayed from another device. */
const shownHereTs = new Map<string, string>()

export function noteShownHere(slot: string, ts: string | undefined): void {
  if (slot && ts) shownHereTs.set(slot, newerTs(shownHereTs.get(slot), ts) as string)
}

export const shownHere = (slot: string): string | undefined => shownHereTs.get(slot)

let readCoverImpl: (slot: string) => string | undefined = () => undefined

/** Bind the newest row ts that a read of a slot also shows from other slots. */
export function bindReadCover(impl: (slot: string) => string | undefined): void { readCoverImpl = impl }

/** Bind (or unbind, by passing a no-op) the wire sender. useWebSocket only. */
export function bindSlotReadSender(impl: (slot: string, readTs?: string) => void): void {
  sendSlotReadImpl = impl
}

/** Chronologically newer of two timestamps, parsed as instants — lexical
 *  order lies for mixed-offset strings. A side that does not parse loses to
 *  one that does; undefined loses to anything. */
/** Chronologically newer of two parseable instants; a side that does not
 *  parse loses to one that does, and `undefined` loses to anything. Shared by
 *  the relay's coalescing buffer and the store's watermark retention. */
export const newerTs = (a?: string, b?: string): string | undefined => {
  if (a === undefined) return b
  if (b === undefined) return a
  const pa = Date.parse(a)
  const pb = Date.parse(b)
  if (!Number.isFinite(pa)) return Number.isFinite(pb) ? b : a
  if (!Number.isFinite(pb)) return a
  return pb > pa ? b : a
}

/** Newest ts among gateway-minted rows (`meta.mid`); a client-made row's time is never a read watermark. */
export const newestServerRowTs = (rows: readonly ChatMessage[]): string | undefined =>
  rows.reduce<string | undefined>((n, m) => (typeof m.meta?.mid === 'string' && m.meta.mid ? newerTs(n, m.ts) : n), undefined)

function queueSlotRead(slot: string, readTs: string | undefined): void {
  if (!slot) return
  const entry = pending.get(slot)
  if (entry) {
    entry.again = true  // coalesce into one trailing send at quiet-window end
    entry.ts = newerTs(entry.ts, readTs)
    return
  }
  sendSlotReadImpl(slot, readTs)
  pending.set(slot, {
    again: false,
    ts: readTs,
    timer: setTimeout(() => {
      const e = pending.get(slot)
      pending.delete(slot)
      // Trailing edge: a read arrived mid-window; send the coalesced one so
      // the LAST read of a burst is never dropped.
      if (e?.again) sendSlotReadImpl(slot, e.ts)
    }, READ_RELAY_QUIET_MS),
  })
}

/** Relay "this slot was read here" to every other open dashboard window.
 *
 *  `readTs` is the read WATERMARK: the newest message timestamp this window
 *  knows for the slot at the moment of the read. Receivers keep any badge
 *  their window recorded for a NEWER message, so an in-flight relay can never
 *  erase a message the reader had not seen (the classic race: A reads N and
 *  switches away, N+1 badges B, A's relay lands after). A coalesced burst
 *  carries the newest watermark seen during the window. */
export function emitSlotRead(slot: string, readTs?: string): void {
  if (!slot) return
  // Every caller reads the slot on screen, so it has also seen any unsaved row
  // this window received for it; carry that ts so the read covers it.
  readTs = newerTs(newerTs(readTs, unsavedRowTs.get(slot)), readCoverImpl(slot))
  queueSlotRead(slot, readTs)
}

/** Relay a displayed-row watermark without widening it, through the shared per-slot throttle. */
export function emitExactSlotRead(slot: string, readTs?: string): void {
  queueSlotRead(slot, readTs)
}

/** Send a kept read again as kept, adding no unsaved-row ts: a row that arrived after it was kept stays unread. */
export function resendSlotRead(slot: string, readTs?: string): void {
  if (slot) sendSlotReadImpl(slot, readTs)
}

/** Flush a slot's pending trailing relay NOW (every slot when omitted).
 *
 * Called when a slot stops being the visible active one (active-slot switch,
 * document hidden). A trailing timer that outlived that status could fire
 * AFTER a newer message re-badged the slot in other windows and wipe a badge
 * nobody read; flushing at the boundary sends "read up to the moment I left"
 * and can never cover anything that arrives after it. */
export function flushSlotRead(slot?: string): void {
  for (const [key, e] of [...pending]) {
    if (slot !== undefined && key !== slot) continue
    clearTimeout(e.timer)
    pending.delete(key)
    if (e.again) sendSlotReadImpl(key, e.ts)
  }
}

/** Test hook: clear throttle state so cases don't leak windows into each other. */
export function _resetSlotReadRelayForTest(): void {
  for (const e of pending.values()) clearTimeout(e.timer)
  pending.clear()
  unsavedRowTs.clear()
  shownHereTs.clear()
  sendSlotReadImpl = () => {}
}
registerModuleStateReset(_resetSlotReadRelayForTest)
