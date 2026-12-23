/**
 * A staged message quote lives only in the pane (`useMessageQuote`), while the
 * composer's text, files and pastes are parked per slot (`useChatPaneDraft`).
 * A host that swaps the pane out on its own (the Bot page's fallback chat,
 * replaced by the home channel once it opens) opts in here: the quote joins the
 * slot's parked draft as quoted text, and that very draft is marked handed off,
 * so the surface that takes the pane's place can take it (`takeHandedOffDraft`).
 * Every other pane keeps today's drop.
 */
import { useLayoutEffect, useRef, type MutableRefObject } from 'react'
import { quoteBlock, type MessageQuote } from '../chat-core/composer/messageQuote'
import { readPaneDraft, takePaneDraft, writePaneDraft, type PaneDraft } from '../utils/chatPaneDrafts'

// Per slot, the text an opted-in pane parked as it unmounted: a handed-off
// draft is that text only, so a later draft of the same slot is never taken.
const handedOff = new Map<string, string>()

/** The draft an opted-in pane of *slot* parked as it unmounted, taken out of
 *  the store, or null when no such pane left one or the slot's draft has
 *  changed since (taken back by its chat, or replaced). */
export function takeHandedOffDraft(slot: string): PaneDraft | null {
  const text = handedOff.get(slot)
  if (text === undefined) return null
  handedOff.delete(slot)
  if (readPaneDraft(slot).text !== text) return null
  return takePaneDraft(slot)
}

export function __resetHandedOffForTests(): void {
  handedOff.clear()
}

/** Whether the pane hands off is decided once, as it starts showing a slot
 *  (its mount, or a rebind to another slot), from *on* then: a later render
 *  (a Retry in flight) never changes it. */
export function useParkQuoteOnUnmount(on: boolean, quote: MessageQuote | null, slotKey: string, slotKeyRef: MutableRefObject<string>): void {
  const decided = useRef<{ slot: string; on: boolean } | null>(null)
  if (decided.current?.slot !== slotKey) decided.current = { slot: slotKey, on }
  const quoteRef = useRef(quote)
  quoteRef.current = quote
  // Declared after `useChatPaneDraft`'s layout effect, so this cleanup runs
  // after the draft's own park and adds to what it parked.
  useLayoutEffect(() => () => {
    const slot = slotKeyRef.current
    if (decided.current?.slot !== slot || !decided.current.on) return
    const parked = readPaneDraft(slot)
    const q = quoteRef.current
    // Joined as a send joins them, with the draft kept verbatim.
    const text = q ? [quoteBlock(q), ...(parked.text.trim() ? [parked.text] : [])].join('\n\n') : parked.text
    if (!text.trim()) return
    if (q) writePaneDraft(slot, { ...parked, text })
    handedOff.set(slot, text)
  }, [slotKeyRef])
}
