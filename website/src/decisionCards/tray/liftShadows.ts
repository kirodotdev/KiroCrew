import { ROW_BLEED_PX } from './constants'
import type { Lift } from './rowFade'
import { discImage } from './trayPaint'

/**
 * The ring and shadow of each card lifted over the row, drawn outside the row's mask (`rowFade`).
 *
 * The row's end fades are a mask on a box around the row, and a mask fades everything drawn
 * inside it: a lifted card's shadow falls on the cards it passes, and the fades must cut those
 * cards and not the shadow over them, which one mask cannot do. So while a card is lifted its
 * cover's own ring and shadow are cut away (a clip on the cover, its own rounded box) and a copy
 * of them is drawn in a layer laid over the mask box, in the same place: a box with the card's
 * layout, transform, clip and opacity holding a box with the cover's classes, transform, corner
 * radius and shadow, all copied from the styles this frame's motion wrote, so the copy is drawn
 * as the cover would be. Only its shadow shows (it has no background).
 *
 * The layer is over the whole row, so each copy is cut where something drawn above that shadow
 * stands: the card's own Bot (its rider, half over the card's top edge), and every card lifted
 * above it, with that card's Bot. The layer takes no taps, is hidden from screen readers, and is
 * there only while a card is lifted.
 */

interface Ghost { clip: HTMLDivElement; frame: HTMLDivElement; card: HTMLDivElement; cover: HTMLDivElement; real: HTMLElement; mask: string }
interface Layer { el: HTMLDivElement; ghosts: Map<HTMLElement, Ghost>; order: HTMLElement[] }

const layers = new WeakMap<HTMLElement, Layer>()
/** How far past a card its shadow can fall, for finding what stands over it. */
const REACH = 64
// Written as a style reads back (`12.5px`, not `12.50px`), so an unchanged value is not written again.
const px = (v: number) => `${+v.toFixed(2)}px`

const CARD_KEYS = ['left', 'top', 'width', 'height', 'transform', 'transformOrigin', 'clipPath', 'opacity'] as const
const COVER_KEYS = ['transform', 'transformOrigin', 'borderRadius', 'boxShadow'] as const

function div(parent: HTMLElement, style: Partial<CSSStyleDeclaration>): HTMLDivElement {
  const d = document.createElement('div')
  Object.assign(d.style, style)
  parent.appendChild(d)
  return d
}

/** The cover's corner radius as its own style gives it: written by a motion, or its class's. */
function radiusOf(cover: HTMLElement): string {
  if (cover.style.borderRadius) return cover.style.borderRadius
  // A card's own look has its own corners (`cardLook`).
  const look = cover.parentElement?.style.getPropertyValue('--card-radius')
  if (look) return look
  const m = /(?:^|\s)rounded-\[(?:var\(--card-radius,)?(\d+(?:\.\d+)?)px\)?\]/.exec(cover.className)
  return m ? `${m[1]}px` : '0px'
}
/** What a card's own look says of its edge, which its copy over the row draws. */
const EDGE_VARS = ['--card-radius', '--border'] as const

interface Shape { image: string; size: string; position: string }
const rect = (x: number, y: number, w: number, h: number): Shape => ({ image: 'linear-gradient(black, black)', size: `${px(w)} ${px(h)}`, position: `${px(x)} ${px(y)}` })
function disc(cx: number, cy: number, r: number): Shape {
  const s = r + 1
  return { image: discImage(px(r), px(s), px(r - 0.5), px(r + 0.5)), size: `${px(2 * s)} ${px(2 * s)}`, position: `${px(cx - s)} ${px(cy - s)}` }
}

/** A lifted card's cover as it stands this frame, from *B*: rounded, square where its own clip cuts it. */
function coverShapes(k: Lift, B: DOMRect): Shape[] {
  const { R } = k
  const x0 = k.l - B.left, x1 = k.r - B.left, y0 = R.top - B.top, y1 = R.bottom - B.top
  const laid = parseFloat(k.card.style.width) || R.width
  const r = Math.min(k.cover ? parseFloat(radiusOf(k.cover)) * (R.width / laid) : 0, (x1 - x0) / 2, (y1 - y0) / 2)
  if (!(r > 0.5)) return [rect(x0, y0, x1 - x0, y1 - y0)]
  const rl = k.l <= R.left + 0.5 ? r : 0, rr = k.r >= R.right - 0.5 ? r : 0
  const out = [rect(x0 + rl, y0, x1 - x0 - rl - rr, y1 - y0), rect(x0, y0 + r, x1 - x0, y1 - y0 - 2 * r)]
  if (rl) out.push(disc(x0 + r, y0 + r, r), disc(x0 + r, y1 - r, r))
  if (rr) out.push(disc(x1 - r, y0 + r, r), disc(x1 - r, y1 - r, r))
  return out
}

const riderDisc = (D: DOMRect, B: DOMRect) => disc(D.left + D.width / 2 - B.left, D.top + D.height / 2 - B.top, D.width / 2)
const meets = (a: DOMRect, b: DOMRect, m: number) => a.left - m < b.right && b.left < a.right + m && a.top - m < b.bottom && b.top < a.bottom + m

/** The mask of a copy: all of it, less the *cut* shapes. */
function cutMask(cut: readonly Shape[]): Shape & { composite: string; webkit: string } {
  const all = [{ image: 'linear-gradient(black, black)', size: '100% 100%', position: '0px 0px' }, ...cut]
  return {
    image: all.map(s => s.image).join(', '), size: all.map(s => s.size).join(', '), position: all.map(s => s.position).join(', '),
    composite: all.map((_, i) => (i ? 'add' : 'subtract')).join(', '), webkit: all.map((_, i) => (i ? 'source-over' : 'source-out')).join(', '),
  }
}

/** Give *copy* (a clone of a lifted card, drawn outside the row) back its cover's own ring and shadow. */
export function uncutCover(copy: HTMLElement): void {
  copy.querySelectorAll<HTMLElement>('[data-card-cover]').forEach(c => { c.style.clipPath = '' })
}

/** Every frame (`iframe`) in *copy*, a clone of *el*, gives way to an empty box of its size: a cloned frame loads its page anew, and that address opens once. */
export function emptyFrames(el: HTMLElement, copy: HTMLElement): void {
  const src = el.querySelectorAll('iframe')
  copy.querySelectorAll('iframe').forEach((f, i) => {
    const box = document.createElement('div')
    box.className = f.className
    box.style.cssText = f.style.cssText
    if (src[i]) Object.assign(box.style, { width: `${src[i].offsetWidth}px`, height: `${src[i].offsetHeight}px` })
    f.replaceWith(box)
  })
}

function setIf<K extends keyof CSSStyleDeclaration>(s: CSSStyleDeclaration, k: K, v: CSSStyleDeclaration[K]): void {
  if (s[k] !== v) s[k] = v
}

function drop(box: HTMLElement, L: Layer): void {
  for (const g of L.ghosts.values()) g.real.style.clipPath = ''
  L.el.remove()
  layers.delete(box)
}

/** The cards lifted over *box* have their own rings and shadows back, until `drawLiftShadows` runs again. */
export function dropLiftShadows(box: HTMLElement): void {
  const L = layers.get(box)
  if (L) drop(box, L)
}

/**
 * Draw the ring and shadow of each card of *lifts* (lowest first) in the layer over *box* (drawn
 * at *B*, reaching *side* past the row), and cut them from the cards' own covers. The layer is the
 * box's sibling in the box's parent (`data-row-wrap`), which is laid out as the box is.
 */
export function drawLiftShadows(box: HTMLElement, B: DOMRect, lifts: readonly Lift[], side: number): void {
  const wrap = box.parentElement
  const shown = wrap?.hasAttribute('data-row-wrap') ? lifts.filter(k => k.cover) : []
  let L = layers.get(box)
  if (!shown.length) { if (L) drop(box, L); return }
  // Every read before any write: each Bot where it is drawn.
  const riders = shown.map(k => k.card.querySelector<HTMLElement>('[data-testid=decision-card-rider]')?.getBoundingClientRect() ?? null)
  const top = parseFloat(box.style.paddingTop) || 0
  if (!L || !L.el.isConnected || L.el.parentElement !== wrap) {
    if (L) drop(box, L)
    const el = document.createElement('div')
    el.setAttribute('aria-hidden', 'true')
    el.dataset.liftShadows = ''
    // Contained, so what is written in it each frame lays out and styles only it: the page's
    // next read of a position does not lay the row out again.
    Object.assign(el.style, { position: 'absolute', pointerEvents: 'none', contain: 'strict' })
    wrap!.appendChild(el)
    L = { el, ghosts: new Map(), order: [] }
    layers.set(box, L)
  }
  const layer = L
  const ls = layer.el.style
  setIf(ls, 'left', px(-side))
  setIf(ls, 'top', px(-top))
  setIf(ls, 'width', px(B.width))
  setIf(ls, 'height', px(B.height))
  const keep = new Set(shown.map(k => k.card))
  for (const [c, g] of layer.ghosts) if (!keep.has(c)) { g.clip.remove(); g.real.style.clipPath = ''; layer.ghosts.delete(c) }
  shown.forEach((k, i) => {
    const cover = k.cover as HTMLElement
    let g = layer.ghosts.get(k.card)
    if (!g) {
      const clip = div(layer.el, { position: 'absolute', left: '0px', top: '0px', width: '100%', height: '100%' })
      const frame = div(clip, { position: 'absolute' })
      const card = div(frame, { position: 'absolute' })
      const gc = div(card, { background: 'none' })
      g = { clip, frame, card, cover: gc, real: cover, mask: '' }
      layer.ghosts.set(k.card, g)
    }
    // The card's offset parent is the row's frame, which stands a bleed left of the box's content.
    setIf(g.frame.style, 'left', px(side - ROW_BLEED_PX))
    setIf(g.frame.style, 'top', px(top))
    for (const key of CARD_KEYS) setIf(g.card.style, key, k.card.style[key])
    for (const key of EDGE_VARS) {
      const v = k.card.style.getPropertyValue(key)
      if (g.card.style.getPropertyValue(key) !== v) g.card.style.setProperty(key, v)
    }
    if (g.cover.className !== cover.className) g.cover.className = cover.className
    for (const key of COVER_KEYS) setIf(g.cover.style, key, cover.style[key])
    // Cut one pixel out, at the end of its own ring: the copy lies on that, and the two may be put on the screen's
    // pixels apart, which would leave a line of the page between the card and its ring.
    setIf(cover.style, 'clipPath', `inset(-1px round ${px(parseFloat(radiusOf(cover)) + 1)})`)
    // Cut where the card's own Bot stands and where every card above it (and its Bot) does.
    const cut: Shape[] = []
    if (riders[i]) cut.push(riderDisc(riders[i] as DOMRect, B))
    for (let j = i + 1; j < shown.length; j++) {
      const a = shown[j], D = riders[j]
      if (meets(k.R, a.R, REACH)) cut.push(...coverShapes(a, B))
      if (D && meets(k.R, D, REACH)) cut.push(riderDisc(D, B))
    }
    const m = cutMask(cut)
    const key = `${m.image}|${m.size}|${m.position}`
    if (g.mask !== key) {
      g.mask = key
      const s = g.clip.style
      s.setProperty('-webkit-mask-composite', m.webkit)
      for (const pre of ['-webkit-', '']) {
        s.setProperty(`${pre}mask-image`, m.image)
        s.setProperty(`${pre}mask-size`, m.size)
        s.setProperty(`${pre}mask-position`, m.position)
        s.setProperty(`${pre}mask-repeat`, 'no-repeat')
      }
      s.setProperty('mask-composite', m.composite)
    }
  })
  // Painted as the row paints the cards: the lowest first.
  const order = shown.map(k => k.card)
  if (order.length !== layer.order.length || order.some((c, i) => c !== layer.order[i])) {
    for (const c of order) layer.el.appendChild((layer.ghosts.get(c) as Ghost).clip)
    layer.order = order
  }
}
