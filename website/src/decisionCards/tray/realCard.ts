/**
 * An open card on its way to the pill or out of it: the card itself, moved where it stands.
 *
 * No picture of it can fly. What a Bot drew stands in a frame, and a frame that is copied, or put
 * under another parent, loads its page again: it would be empty all the way. So the card stays in
 * the row and keeps its place there, and its parts are drawn away from it. Its ground takes the box
 * of the flight, its content is scaled into that box, and the cards beside it go with it. The
 * tray round them is not drawn meanwhile, and the row's mask is off (`noRowMask`), since it would cut them.
 *
 * The parts are moved by `translate` and `scale`, which the row's own motions never write, and every
 * style is put back at the end.
 */
import type { Box, FlightFrame } from './iconFlight'
import { groundMix } from './trayPaint'

const px = (v: number) => `${v.toFixed(2)}px`
const boxAt = (el: Element): Box => { const r = el.getBoundingClientRect(); return { left: r.left, top: r.top, width: r.width, height: r.height } }
const put = (el: HTMLElement, styles: Record<string, string>) => { for (const k in styles) el.style.setProperty(k, styles[k]) }

/** Where *b*, beside the card at *tray*, is drawn while the card is at *now*: the gap between them and its size go with the card's, their bottoms on one line. */
export function besideAt(b: Box, tray: Box, now: Box): { left: number; top: number; scale: number } {
  const s = now.width / Math.max(1, tray.width), right = b.left + b.width / 2 > tray.left + tray.width / 2
  const left = right ? now.left + now.width + (b.left - tray.left - tray.width) * s : now.left - (tray.left - b.left) * s
  return { left, top: now.top + now.height + (b.top - tray.top - tray.height) * s, scale: s }
}

export interface RealCard {
  card: HTMLElement
  /** Its ground's own corners, in px. */
  corner: number
  draw: (f: FlightFrame, corner: number) => void
  /** Everything is as it was. */
  end: () => void
}

/**
 * *card* stands at *rest*, or comes to stand there, with *beside* it the cards that go with it and
 * *fades* what only fades. Nothing is drawn away from its place until `draw`.
 */
export function realCard({ card, rest, beside = [], fades = [] }: { card: HTMLElement; rest: Box; beside?: readonly HTMLElement[]; fades?: readonly HTMLElement[] }): RealCard {
  const undo: (() => void)[] = []
  /** *el* gets *styles* now, and what it had for them, and for what `draw` writes (*later*), back at the end. */
  const hold = (el: HTMLElement | null, styles: Record<string, string>, later: readonly string[] = []) => {
    if (!el) return
    const was = [...Object.keys(styles), ...later].map(k => [k, el.style.getPropertyValue(k)] as const)
    undo.push(() => { for (const [k, v] of was) if (v) el.style.setProperty(k, v); else el.style.removeProperty(k) })
    put(el, styles)
  }
  const start = boxAt(card)
  const cover = card.querySelector<HTMLElement>('[data-card-cover]'), layer = card.querySelector<HTMLElement>('[data-card-layer]')
  const own = cover && getComputedStyle(cover), ground = own?.backgroundColor ?? '', corner = parseFloat(own?.borderTopLeftRadius ?? '') || 14
  // Read off the page: a card with its own colours has the tray's under that name too.
  const page = getComputedStyle(document.documentElement), plate = page.getPropertyValue('--bg-elevated').trim() || ground
  // Its ring goes with its ground: one that kept a light card's colour would shine round the darkening ground.
  const ring = own?.getPropertyValue('--border').trim() ?? '', pageRing = page.getPropertyValue('--border').trim() || ring
  // Each card's own middle of scaling, as the page has it: half its size, it stands half as far from there.
  const near = beside.map(el => {
    const box = boxAt(el), was = el.style.scale
    el.style.scale = '0.5'
    const half = boxAt(el)
    el.style.scale = was
    return { el, box, x: 2 * half.left - box.left, y: 2 * half.top - box.top }
  }).filter(({ box }) => box.left < window.innerWidth && box.left + box.width > 0)
  hold(card, { visibility: 'visible', 'clip-path': 'none' })
  hold(card.querySelector('[data-fly=rider]'), { visibility: 'hidden' })
  hold(cover, { inset: '0 auto auto 0', 'clip-path': 'none' }, ['width', 'height', 'translate', 'opacity', 'border-radius', 'background-color', '--border'])
  // The bin's red line, while it fades (`TrayCard`), goes where its ground goes.
  const line = card.querySelector<HTMLElement>('[data-testid=decision-card-asked][data-lit]')
  hold(line, { inset: '0 auto auto 0' }, ['width', 'height', 'translate', 'border-radius'])
  hold(layer, { 'transform-origin': '0 0' }, ['translate', 'scale', 'opacity'])
  for (const { el } of near) hold(el, { visibility: 'visible' }, ['translate', 'scale', 'opacity'])
  for (const { el } of near) hold(el.querySelector('[data-card-cover]'), { 'clip-path': 'none' })
  for (const el of fades) hold(el, { visibility: 'visible' }, ['opacity'])
  return {
    card,
    corner,
    draw(f, radius) {
      // Where the row has it now: a keyboard that goes takes the row along.
      const R = card.getBoundingClientRect(), at = `${px(f.box.left - R.left)} ${px(f.box.top - R.top)}`
      if (cover) {
        put(cover, {
          translate: at, width: px(f.box.width), height: px(f.box.height), opacity: f.plate.toFixed(3), 'border-radius': `${radius.toFixed(1)}px`,
          'background-color': groundMix(ground, plate, 1 - f.p), ...(ring && { '--border': groundMix(ring, pageRing, 1 - f.p) }),
        })
      }
      if (line) put(line, { translate: at, width: px(f.box.width), height: px(f.box.height), 'border-radius': `${radius.toFixed(1)}px` })
      // Never taller than its ground: the content stays inside it with nothing clipped.
      if (layer) put(layer, { translate: at, scale: Math.min(f.box.width / Math.max(1, rest.width), f.box.height / Math.max(1, rest.height)).toFixed(4), opacity: f.row.toFixed(3) })
      const dx = R.left - start.left, dy = R.top - start.top
      for (const { el, box, x, y } of near) {
        const b = besideAt({ ...box, left: box.left + rest.left - start.left, top: box.top + rest.top - start.top }, rest, f.box)
        put(el, {
          translate: `${px(b.left - x - dx - b.scale * (box.left - x))} ${px(b.top - y - dy - b.scale * (box.top - y))}`,
          scale: b.scale.toFixed(4), opacity: (1 - f.p).toFixed(3),
        })
      }
      for (const el of fades) el.style.opacity = (1 - f.p).toFixed(3)
    },
    end() { for (const u of undo.splice(0).reverse()) u() },
  }
}
