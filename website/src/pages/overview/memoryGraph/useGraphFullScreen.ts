import { useCallback, useLayoutEffect, useState, type RefObject } from 'react'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../../../hooks/useEscapeLayer'
import { escapeFromAnotherDialog, escapeFromOpenMenu } from '../../../components/chat-input/escapeOwners'
import { isEditableTarget } from '../../../utils/editableTarget'

/** An open dialog that is not inside the card (the command bar, a Modal) holds Escape even when focus is not in it. */
const dialogOutside = (card: Element | null) => Array.from(document.querySelectorAll('[role="dialog"]:not([data-escape-passthrough])')).some(d => !card?.contains(d))

/** A key press the graph must leave alone: one an IME is composing (`isComposing`, or keyCode 229 where a
 *  browser reports it without the flag), or one another surface owns. */
export const imeKey = (e: { isComposing?: boolean; keyCode: number }) => !!e.isComposing || e.keyCode === 229

/** An Escape the graph's page-wide layers yield (full screen, the selection, the select switch, an opened
 *  memory): an IME's, a held key's repeats, one from a dialog (the command bar, a Modal, one in the card),
 *  an open menu or an editable field outside the card, and any while a dialog outside the card is open.
 *  Mirrors ArtifactPanel's panel layer. */
export function escapeOwnedElsewhere(e: KeyboardEvent, card: Element | null): boolean {
  if (imeKey(e) || e.repeat) return true
  const inCard = e.target instanceof Node && !!card?.contains(e.target)
  return escapeFromAnotherDialog(e, null) || escapeFromOpenMenu(e) || (!inCard && isEditableTarget(e)) || dialogOutside(card)
}

/** The page area's box on screen: `<main>`, the region under the top bar and beside the rail. */
type Box = { top: number; left: number; width: number; height: number }

/**
 * The memory graph's full screen: the graph's card covers the page area (`<main>`,
 * so the rail and the top bar stay) as a CSS overlay, never the browser's
 * Fullscreen API, which an iPhone does not offer for an element.
 * The card is laid over `<main>`'s measured box with `position: fixed`, so the
 * canvas is never remounted and keeps its view; the box follows `<main>` when the
 * window is resized or a phone is rotated. `hold` keeps the card's height in the
 * page under it, so the page does not scroll when it leaves.
 * Escape leaves it after everything opened inside it (the detail, a selection, the
 * select switch): it ranks with a docked panel, below them. A press another owner
 * answers passes: an IME's, a search box's that clears it, and `keep`'s (the canvas
 * dropping its focused memory).
 * The rest of `<main>` is inert while it is on, so focus never lands on the page
 * under it, from the card or from the rail and the top bar. A tab switch that
 * hides the card ends it.
 * `shown`: a graph is drawn; with none (no memories, a failed first read) it is off.
 */
export function useGraphFullScreen(card: RefObject<HTMLElement | null>, shown: boolean, keep: (e: KeyboardEvent) => boolean) {
  const [asked, setOn] = useState(false)
  const on = asked && shown
  const [box, setBox] = useState<Box | null>(null)
  const [held, setHeld] = useState(0)
  const toggle = useCallback(() => {
    if (!on) setHeld(card.current?.offsetHeight ?? 0)
    setOn(!on)
  }, [card, on])
  // A graph that goes away ends full screen, so it never comes back on by itself.
  useLayoutEffect(() => { if (!shown) setOn(false) }, [shown])
  useEscapeLayer(on, e => {
    // A dialog in front (the command bar, a Modal opened from the rail or top bar), an open menu, or a
    // field outside the card answers its own Escape, often after the stack: the press stays with it.
    if (escapeOwnedElsewhere(e, card.current)) return 'yield'
    const t = e.target
    if (t instanceof HTMLInputElement && t.value !== '') return 'pass'
    if (keep(e)) return 'pass'
    setOn(false)
  }, ESCAPE_PRIORITY.panel)
  useLayoutEffect(() => {
    if (!on) { setBox(null); return }
    const main = card.current?.closest('main') ?? document.getElementById('main-content')
    const measure = () => {
      const r = main ? main.getBoundingClientRect() : { top: 0, left: 0, width: window.innerWidth, height: window.innerHeight }
      setBox({ top: r.top, left: r.left, width: r.width, height: r.height })
    }
    measure()
    window.addEventListener('resize', measure)
    const observer = typeof ResizeObserver === 'undefined' || !main ? null : new ResizeObserver(measure)
    if (main) observer?.observe(main)
    // Everything in <main> beside the card's own branch, made inert, and what mounts there later too (a
    // connection banner's Retry); what was inert already stays as it was.
    const made: HTMLElement[] = []
    const shut = () => {
      for (let el = main?.contains(card.current) ? card.current : null; el && el !== main && el.parentElement; el = el.parentElement) {
        for (const sib of Array.from(el.parentElement.children)) {
          if (sib !== el && sib instanceof HTMLElement && !sib.inert) { sib.inert = true; made.push(sib) }
        }
        if (el.parentElement === main) break
      }
    }
    shut()
    // A tab switch hides the graph's panel (`hidden`; Show in Memories does it): full screen ends with it,
    // so the page it leaves for is not inert.
    const watch = typeof MutationObserver === 'undefined' || !main ? null : new MutationObserver(records => {
      if (card.current?.closest('[hidden]')) { setOn(false); return }
      if (records.some(r => r.type === 'childList' && r.addedNodes.length && !card.current?.contains(r.target))) shut()
    })
    if (watch && main) watch.observe(main, { subtree: true, childList: true, attributes: true, attributeFilter: ['hidden'] })
    return () => {
      window.removeEventListener('resize', measure); observer?.disconnect(); watch?.disconnect()
      for (const el of made) el.inert = false
    }
  }, [card, on])
  // Until the page area is measured (the first layout), the card stays where it was.
  const style = on && box ? { position: 'fixed' as const, top: box.top, left: box.left, width: box.width, height: box.height } : undefined
  const hold = on ? { height: held } : undefined
  return { on, toggle, style, hold }
}
