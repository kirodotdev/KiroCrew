/**
 * A staged message quote lives only in the pane (`useMessageQuote`), while the
 * composer's text, files and pastes are parked per slot (`useChatPaneDraft`).
 * A host that swaps the pane out on its own (the Bot page's fallback chat,
 * replaced by the home channel once it opens) opts in here: the quote joins the
 * slot's parked draft as quoted text, and the slot is marked handed off, so the
 * surface that takes the pane's place can take that draft (`takeHandedOffDraft`).
 * Every other pane keeps today's drop.
 */
import { useLayoutEffect, useRef, type MutableRefObject } from 'react'
import { prependQuote, type MessageQuote } from '../chat-core/composer/messageQuote'
import { readPaneDraft, takePaneDraft, writePaneDraft, type PaneDraft } from '../utils/chatPaneDrafts'

// The slots whose opted-in pane unmounted, until the surface after it takes the draft.
const handedOff = new Set<string>()

/** The draft an opted-in pane of *slot* parked as it unmounted, taken out of
 *  the store, or null when no such pane left one. */
export function takeHandedOffDraft(slot: string): PaneDraft | null {
  if (!handedOff.delete(slot)) return null
  return takePaneDraft(slot)
}

export function __resetHandedOffForTests(): void {
  handedOff.clear()
}

export function useParkQuoteOnUnmount(on: boolean, quote: MessageQuote | null, slotKeyRef: MutableRefObject<string>): void {
  const onRef = useRef(on)
  onRef.current = on
  const quoteRef = useRef(quote)
  quoteRef.current = quote
  // Declared after `useChatPaneDraft`'s layout effect, so this cleanup runs
  // after the draft's own park and adds to what it parked.
  useLayoutEffect(() => () => {
    if (!onRef.current) return
    const slot = slotKeyRef.current
    handedOff.add(slot)
    const q = quoteRef.current
    if (!q) return
    const parked = readPaneDraft(slot)
    writePaneDraft(slot, { ...parked, text: prependQuote(parked.text, q) })
  }, [slotKeyRef])
}
