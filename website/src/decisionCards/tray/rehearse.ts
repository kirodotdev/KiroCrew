/**
 * A wide page's open and close run once ahead of the press, on a row that is on no page.
 *
 * A browser compiles a function the first time it is called. The first card a person opens called
 * all of the motion's at once, in the frame the press waits for: most of what made the first open
 * later than the second. Run here at an idle moment they are compiled by then. The row is made for
 * this and never joins the document, so nothing of it is laid out, drawn or read by anyone.
 */
import { useEffect } from 'react'
import { whenIdle } from '../../lib/whenIdle'
import { GAP, OPEN_W, SMALL_H, SMALL_W } from './constants'
import { drawRowMask } from './rowFade'
import { RowMotion, type RowHost } from './rowMotion'
import type { CardParts } from './trayMotion'

/** The longest it waits for an idle moment: long, so on a busy page it takes no frame from a press that comes first. */
const REHEARSE_IDLE_MS = 2000

const div = (parent: HTMLElement | null, data: Record<string, string> = {}): HTMLDivElement => {
  const d = document.createElement('div')
  Object.assign(d.dataset, data)
  parent?.appendChild(d)
  return d
}

function cardOf(tray: HTMLElement, strip: HTMLElement, content: HTMLElement): CardParts {
  const slot = div(content), card = div(slot, { testid: 'decision-card' }), cover = div(card, { cardCover: '' })
  const rider = div(card, { testid: 'decision-card-rider' }), layer = div(card), small = div(layer), large = div(layer), title = div(layer)
  slot.style.width = `${SMALL_W}px`
  for (const face of [small, large]) div(face, { titleSlot: '' }).textContent = '-'
  return { tray, strip, slot, card, small, large, rider, title, cover, layer }
}

/** Open a card of a row of its own and close it again, in one go. */
export function rehearse(): void {
  const tray = div(null), box = div(div(tray, { rowWrap: '' })), strip = div(box), content = div(strip)
  const order = ['a', 'b'].map(id => ({ id, parts: cardOf(tray, strip, content) }))
  const host: RowHost = { tray, strip, content, gap: GAP, order, w0: SMALL_W, narrow: false, reduced: false, fresh: id => order.find(o => o.id === id)?.parts ?? null }
  const row = new RowMotion()
  row.go(host, { id: 'a', W: OPEN_W, H: 2 * SMALL_H })
  drawRowMask(box, strip)
  // The frame the open asked for is let go; then in one step, so its end runs too.
  row.stopAll()
  row.go({ ...host, reduced: true }, null)
  row.stopAll()
}

/** Rehearse while *on*, once for each *what*: a browser lets go of what has not run for long. */
export function useRehearsal(on: boolean, what: string, run: () => void = rehearse): void {
  useEffect(() => (on ? whenIdle(run, REHEARSE_IDLE_MS) : undefined), [on, what, run])
}
