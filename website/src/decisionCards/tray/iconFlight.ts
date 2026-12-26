/**
 * The tray on its way to its icon in the top bar, and back out of it.
 *
 * The tray and the icon stand in two parts of the page, so neither can draw the way between them:
 * one plate over the page does, `position: fixed`, going from the box of the one to the box of the
 * other. It carries a still copy of the row, drawn at the plate's width, and a copy of the icon. The
 * row fades at the tray's end of the way and the icon is whole at its own, and one of them reads on
 * every frame, so no frame shows an empty plate. The real tray and icon are not drawn meanwhile, and
 * the one it goes to is drawn before the plate goes.
 */
import { cubicBezier } from 'framer-motion'
import { EASE_GROW, TO_BAR_MS } from './constants'

const ease = cubicBezier(...EASE_GROW)
const clamp01 = (v: number) => Math.max(0, Math.min(1, v))
const lerp = (a: number, b: number, p: number) => a + (b - a) * p

export interface Box { left: number; top: number; width: number; height: number }
export interface FlightFrame { box: Box; radius: number; row: number; icon: number; iconScale: number; plate: number }

/** The icon's copy while the plate is still a tray: this large, so it reads as the tray's own count. */
const ICON_FROM = 1.6

/** The plate at time share *u* of the way from the tray's box to the icon's (*toBar*), or from the icon's to the tray's. */
export function flightAt(tray: Box, icon: Box, u: number, toBar: boolean): FlightFrame {
  const e = ease(clamp01(u)), p = toBar ? e : 1 - e // 0 the tray, 1 the icon
  const box = { left: lerp(tray.left, icon.left, p), top: lerp(tray.top, icon.top, p), width: lerp(tray.width, icon.width, p), height: lerp(tray.height, icon.height, p) }
  return {
    box, radius: lerp(18, 8, p),
    row: 1 - clamp01(p / 0.55), icon: clamp01((p - 0.05) / 0.4), iconScale: lerp(ICON_FROM, 1, p),
    // The bar's icon has no plate of its own: this one is gone as it gets there.
    plate: 1 - clamp01((p - 0.82) / 0.18),
  }
}

const DROP = ['id', 'data-testid', 'data-tray-face', 'data-tray-toggle', 'tabindex', 'role', 'aria-label', 'aria-labelledby', 'aria-describedby', 'aria-controls', 'aria-expanded', 'title']

/** A still copy of *el* as it is drawn now: it takes no press and names nothing. */
export function still(el: HTMLElement): HTMLElement {
  const c = el.cloneNode(true) as HTMLElement
  const src = el.querySelectorAll<HTMLElement>('*'), dst = c.querySelectorAll<HTMLElement>('*')
  for (const e of [c, ...dst]) for (const a of DROP) e.removeAttribute(a)
  src.forEach((s, i) => { if (s.scrollLeft && dst[i]) dst[i].dataset.at = String(s.scrollLeft) })
  return c
}

export interface FlightParts {
  /** Copies (`still`) of the tray's face and of the icon. */
  face: HTMLElement
  icon: HTMLElement
  /** The tray's own ring and drop shadow, so neither goes or comes in one frame at the tray's end. */
  shadow: string
  tray: Box
  to: Box
  toBar: boolean
  /** Draws the one it went to, before the copies go. */
  onDone: () => void
}

export interface IconFlight { stop: () => void }

/** Where *el* stands on the page. */
export const boxOf = (el: Element): Box => { const r = el.getBoundingClientRect(); return { left: r.left, top: r.top, width: r.width, height: r.height } }

export function flyIcon({ face: row, shadow, icon: ic, tray, to, toBar, onDone }: FlightParts): IconFlight {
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
  Object.assign(row.style, { position: 'absolute', left: '0', top: '0', margin: '0', width: `${tray.width}px`, height: `${tray.height}px`, transformOrigin: '0 0', opacity: '1', visibility: 'visible' })
  Object.assign(ic.style, { position: 'absolute', left: '50%', top: '50%', margin: `${-to.height / 2}px 0 0 ${-to.width / 2}px`, width: `${to.width}px`, height: `${to.height}px`, visibility: 'visible' })
  root.append(back, row, ic)
  document.body.appendChild(root)
  row.querySelectorAll<HTMLElement>('[data-at]').forEach(e => { e.scrollLeft = Number(e.dataset.at) })
  const t0 = performance.now()
  let raf = 0
  const draw = (u: number) => {
    const f = flightAt(tray, to, u, toBar)
    Object.assign(root.style, { transform: `translate(${(f.box.left - at.left).toFixed(2)}px, ${(f.box.top - at.top).toFixed(2)}px)`, width: `${f.box.width.toFixed(2)}px`, height: `${f.box.height.toFixed(2)}px`, borderRadius: `${f.radius.toFixed(1)}px` })
    back.style.opacity = f.plate.toFixed(3)
    row.style.opacity = f.row.toFixed(3)
    // Never taller than the plate: the row stays inside it with nothing clipped.
    row.style.transform = `scale(${Math.min(f.box.width / Math.max(1, tray.width), f.box.height / Math.max(1, tray.height)).toFixed(4)})`
    ic.style.opacity = f.icon.toFixed(3)
    ic.style.transform = `scale(${f.iconScale.toFixed(4)})`
  }
  const stop = () => { cancelAnimationFrame(raf); root.remove() }
  const step = () => {
    const u = (performance.now() - t0) / TO_BAR_MS
    if (u >= 1) { onDone(); stop(); return }
    draw(u)
    raf = requestAnimationFrame(step)
  }
  draw(0)
  raf = requestAnimationFrame(step)
  return { stop }
}
