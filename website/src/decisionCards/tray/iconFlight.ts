/**
 * The tray on its way to its icon in the top bar, and back out of it.
 *
 * The tray and the icon stand in two parts of the page, so neither can draw the way between them:
 * one plate over the page does, `position: fixed`, going from the box of the one to the box of the
 * other. The Bots' faces and the number are in both, so they are drawn once, each going from its
 * place in the one to its place in the other, and never across the cards' words: the still copy of
 * the row is drawn at the plate's width beside them and fades at the tray's end of the way. An open
 * card goes as itself (`realCard`): the rest of the tray fades where it stands, the card's words fade on the way,
 * and its own Bot's face becomes the icon's. The real tray and icon are not drawn meanwhile, and the one it goes
 * to is drawn before the plate goes.
 */
import { computerPace, type Pace } from './pace'
import { emptyFrames } from './liftShadows'
import type { RealCard } from './realCard'
import { countPlate } from './trayPaint'

/** The first frame drawn is one frame on its way already, so nothing on screen stands still after the press. */
const FRAME_MS = 1000 / 60
const clamp01 =(v: number) => Math.max(0, Math.min(1, v))
const lerp = (a: number, b: number, p: number) => a + (b - a) * p

export interface Box { left: number; top: number; width: number; height: number }
/** *p* is how far it is from the tray (0) to the icon (1); *rest* how much still shows of the tray an open card leaves. */
export interface FlightFrame { p: number; box: Box; radius: number; row: number; icon: number; plate: number; rest: number }
/** One thing both ends draw: the middle of its left edge from the plate's corner, and its size (a face's height, the number's type). */
export interface Part { x: number; y: number; size: number }
export type Parts = { faces?: Part; n?: Part; rider?: Part }

/** The plate at time share *u* of the way from the tray's box to the icon's (*toBar*), or from the icon's to the tray's. */
export function flightAt(tray: Box, icon: Box, u: number, toBar: boolean, card = false, curve: Pace['curve'] = computerPace(!toBar).curve): FlightFrame {
  const e = curve(clamp01(u)), p = toBar ? e : 1 - e // 0 the tray, 1 the icon
  const box = { left: lerp(tray.left, icon.left, p), top: lerp(tray.top, icon.top, p), width: lerp(tray.width, icon.width, p), height: lerp(tray.height, icon.height, p) }
  return {
    p, box, radius: lerp(card ? 14 : 18, 16, p),
    // An open card's words go by the curve itself, as the cards beside it do: at no time is it a plate with nothing on it.
    row: card ? 1 - p : 1 - clamp01(p / 0.55), icon: clamp01((p - 0.6) / 0.4), rest: 1 - clamp01(u / 0.2),
    // The bar's icon has a plate of its own, drawn as large as this one, which is gone as it gets there.
    plate: 1 - clamp01((p - 0.82) / 0.18),
  }
}

const DROP = ['id', 'data-testid', 'data-tray-face', 'data-tray-toggle', 'tabindex', 'role', 'aria-label', 'aria-labelledby', 'aria-describedby', 'aria-controls', 'aria-expanded', 'title']

/** Where *el* draws the faces, the number and an open card's own Bot, from its own corner. */
export function partsIn(el: HTMLElement): Parts {
  const at = el.getBoundingClientRect(), out: Parts = {}
  // An open card has one face, its rider; a tray has a rider on every card, and none of them goes.
  const own = el.matches('article') ? ['rider'] as const : ['faces', 'n'] as const
  for (const k of own) {
    const e = el.querySelector<HTMLElement>(`[data-fly=${k}]`), r = e?.getBoundingClientRect()
    if (e && r) out[k] = { x: k === 'n' ? (r.left + r.right) / 2 - at.left : r.left - at.left, y: (r.top + r.bottom) / 2 - at.top, size: k === 'n' ? parseFloat(getComputedStyle(e).fontSize) || 12 : r.height }
  }
  return out
}

/** A still copy of *el* as it is drawn now: it takes no press and names nothing. */
export function still(el: HTMLElement): HTMLElement {
  const c = el.cloneNode(true) as HTMLElement
  const src = el.querySelectorAll<HTMLElement>('*'), dst = c.querySelectorAll<HTMLElement>('*')
  for (const e of [c, ...dst]) for (const a of DROP) e.removeAttribute(a)
  src.forEach((s, i) => { if (s.scrollLeft && dst[i]) dst[i].dataset.at = String(s.scrollLeft) })
  emptyFrames(el, c)
  return c
}

export interface FlightParts {
  /** A copy (`still`) of the tray's face, or the open card itself. */
  face: HTMLElement | RealCard
  /** A copy of the icon. */
  icon: HTMLElement
  /** The tray's own ring and drop shadow, so neither goes or comes in one frame at the tray's end. */
  shadow: string
  tray: Box
  to: Box
  /** Where each end draws what both have (`partsIn`). */
  trayParts?: Parts
  toParts?: Parts
  /** What of the tray fades where it stands as an open card leaves it, put in *under*, which has it below the card. */
  rest?: { copy: HTMLElement; box: Box; under: HTMLElement }
  toBar: boolean
  /** The icon itself, where it is drawn already (an answered card landed on it): it fades before the card starts to become it, so there is never a second one. */
  stood?: HTMLElement | null
  /** Its time and curve. */
  pace?: Pace
  /** How far down the tray stands from *tray* now: a keyboard that comes or goes moves it on the way. */
  moved?: () => number
  /** Draws the one it went to, before the copies go. */
  onDone: () => void
}

export interface IconFlight { stop: () => void }

/** Where *el* stands on the page. */
export const boxOf = (el: Element): Box => { const r = el.getBoundingClientRect(); return { left: r.left, top: r.top, width: r.width, height: r.height } }

export function flyIcon({ face, shadow, icon: ic, tray, to, trayParts = {}, toParts = {}, rest, toBar, stood, pace = computerPace(!toBar), moved, onDone }: FlightParts): IconFlight {
  const real = 'draw' in face ? face : null, row = 'draw' in face ? face.card : face
  const root = document.createElement('div')
  root.setAttribute('aria-hidden', 'true')
  root.setAttribute('inert', '')
  root.dataset.testid = 'decision-icon-flight'
  // Over the top bar (`--z` of the shell's header) and everything the page draws beside it, standing where it leaves from.
  const at = toBar ? tray : to
  Object.assign(root.style, { position: 'fixed', left: `${at.left}px`, top: `${at.top}px`, zIndex: '70', pointerEvents: 'none' })
  const back = document.createElement('div')
  // Solid, where the tray's own lets a little through: this one passes over the page's words.
  Object.assign(back.style, { position: 'absolute', inset: '0', background: 'var(--bg-elevated)', borderRadius: 'inherit', boxShadow: shadow })
  if (!real) Object.assign(row.style, { position: 'absolute', left: '0', top: '0', margin: '0', width: `${tray.width}px`, height: `${tray.height}px`, transformOrigin: '0 0', opacity: '1', visibility: 'visible', zIndex: '0' })
  Object.assign(ic.style, { position: 'absolute', inset: '0', margin: '0', width: 'auto', height: 'auto', borderRadius: 'inherit', visibility: 'visible' })
  const pill = ic.querySelector<HTMLElement>('[data-bar-pill]')
  if (pill) Object.assign(pill.style, { width: '100%', height: '100%', borderRadius: 'inherit' })
  // An open card is its own ground, and stays where the row has it: only what the icon has too is drawn over the page.
  root.append(...(real ? [ic] : [back, row, ic]))
  root.style.setProperty('--count-fg', ic.style.getPropertyValue('--count-fg'))
  // Each is taken out of both copies and drawn once over them.
  const carry: { el: HTMLElement; a: Part; b: Part; k: keyof Parts }[] = []
  const take = (from: HTMLElement, k: keyof Parts, a?: Part, b?: Part) => {
    const e = from.querySelector<HTMLElement>(`[data-fly=${k}]`)
    if (!e || !a || !b) return
    const el = e.cloneNode(true) as HTMLElement, own = k === 'rider' ? a : b
    Object.assign(el.style, { position: 'absolute', left: '0', top: '0', margin: '0', zIndex: '4', transformOrigin: k === 'n' ? '50% 50%' : '0 50%' })
    // The card's own is out of sight already.
    if (k === 'rider') Object.assign(el.style, { width: `${own.size}px`, height: `${own.size}px`, visibility: 'visible' })
    carry.push({ el, a, b, k })
    for (const c of real ? [ic] : [row, ic]) for (const x of c.querySelectorAll<HTMLElement>(`[data-fly=${k}]`)) x.style.visibility = 'hidden'
    root.appendChild(el)
  }
  const { rider } = trayParts, there = toParts.faces
  if (rider && there) {
    take(row, 'rider', rider, there)
    take(ic, 'faces', rider, there)
    // The number has no place on a card: it comes beside the face.
    take(ic, 'n', toParts.n && { x: rider.x + toParts.n.x - there.x, y: rider.y, size: toParts.n.size }, toParts.n)
  } else {
    take(ic, 'faces', trayParts.faces, there)
    take(ic, 'n', trayParts.n, toParts.n)
  }
  if (rest) {
    rest.copy.dataset.testid = 'decision-icon-flight-rest'
    rest.copy.setAttribute('aria-hidden', 'true')
    rest.copy.setAttribute('inert', '')
    Object.assign(rest.copy.style, { position: 'fixed', left: `${rest.box.left}px`, top: `${rest.box.top}px`, width: `${rest.box.width}px`, height: `${rest.box.height}px`, margin: '0', transform: 'none', zIndex: '0', pointerEvents: 'none' })
    rest.under.prepend(rest.copy)
  }
  document.body.appendChild(root)
  for (const c of [...(real ? [] : [row]), ...(rest ? [rest.copy] : [])]) c.querySelectorAll<HTMLElement>('[data-at]').forEach(e => { e.scrollLeft = Number(e.dataset.at) })
  // Its own box once: `transform` below moves its middle (the number) or its left edge (a face) to the place.
  const size = carry.map(({ el }) => ({ w: el.offsetWidth, h: el.offsetHeight }))
  // Counted from the first frame that can be drawn: what the press took is not taken from the way.
  let t0: number | null = null
  let raf = 0
  const draw = (u: number) => {
    const down = moved?.() ?? 0, f = flightAt(down ? { ...tray, top: tray.top + down } : tray, to, u, toBar, !!real, pace.curve)
    const radius = real ? lerp(real.corner, 16, f.p) : f.radius
    // Before the writes below: it reads where the row has the card.
    real?.draw(f, radius)
    Object.assign(root.style, { transform: `translate(${(f.box.left - at.left).toFixed(2)}px, ${(f.box.top - at.top).toFixed(2)}px)`, width: `${f.box.width.toFixed(2)}px`, height: `${f.box.height.toFixed(2)}px`, borderRadius: `${radius.toFixed(1)}px` })
    if (!real) {
      back.style.opacity = f.plate.toFixed(3)
      row.style.opacity = f.row.toFixed(3)
      // Never taller than the plate: the row stays inside it with nothing clipped.
      row.style.transform = `scale(${Math.min(f.box.width / Math.max(1, tray.width), f.box.height / Math.max(1, tray.height)).toFixed(4)})`
    }
    ic.style.opacity = f.icon.toFixed(3)
    // Gone before the first of the icon's parts comes on the card (the faces, below).
    if (stood) stood.style.opacity = (1 - clamp01(f.p / 0.35)).toFixed(3)
    if (rest) rest.copy.style.opacity = f.rest.toFixed(3)
    carry.forEach(({ el, a, b, k }, i) => {
      const s = lerp(a.size, b.size, f.p) / (k === 'rider' ? a.size : b.size)
      const x = lerp(a.x, b.x, f.p) - (k === 'n' ? size[i].w / 2 : 0), y = lerp(a.y, b.y, f.p) - size[i].h / 2
      el.style.transform = `translate(${x.toFixed(2)}px, ${y.toFixed(2)}px) scale(${s.toFixed(4)})`
      // The number's own plate is the icon's.
      if (k === 'n') el.style.background = countPlate(f.p)
      // On a card the number stands where the title does: it shows only close to the icon.
      if (rider) el.style.opacity = (k === 'rider' ? 1 - clamp01((f.p - 0.65) / 0.2) : clamp01(k === 'n' ? (f.p - 0.75) / 0.2 : (f.p - 0.35) / 0.3)).toFixed(3)
    })
  }
  const stop = () => { cancelAnimationFrame(raf); real?.end(); if (stood) stood.style.opacity = ''; root.remove(); rest?.copy.remove() }
  const step = () => {
    t0 ??= performance.now() - FRAME_MS
    const u = (performance.now() - t0) / pace.ms
    // A real card is back in its place before anything reads or draws the row again.
    if (u >= 1) { real?.end(); onDone(); stop(); return }
    draw(u)
    raf = requestAnimationFrame(step)
  }
  draw(0)
  raf = requestAnimationFrame(step)
  return { stop }
}
