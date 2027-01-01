/**
 * The answered card's flight to the count, drawn over the whole window.
 *
 * Imperative on purpose: a picture of the card (a clone, inert and hidden from
 * assistive tech) moves along `flightPath`, written out beforehand and run by the browser,
 * so a busy page does not hold the card up. The trail and the landing burst follow it on one
 * canvas no larger than they are, as the approved mock draws them
 * (strength 3). Nothing here decides anything: the tray says when to fly and does its
 * own landing (the count) on its own timer of the same length, so the count is right
 * even where nothing is drawn.
 */
import { animate, cubicBezier } from 'framer-motion'
import { BURST_MS, DECLINE_OUT_MS, DECLINE_SCALE, EASE_GROW, FLIGHT_MS, POP_MS, POP_STEPS } from './constants'
import { emptyFrames, uncutCover } from './liftShadows'
import { fitFlight, flightAt, keepInView, win, arcTop, type Flight, type FlightFrame } from './flightPath'
import { rgbCss, type FlightPalette } from './palette'
import type { Pace } from './pace'
import { leaveFades, standsOver } from './trayMotion'
import './tray.css'

const TRAIL = 0.3
const SPARKS = 16
const SPARK_LIFE_MS = 340
const BITS = 24

function hash(i: number): number {
  const x = Math.sin(i * 127.1 + 311.7) * 43758.5453
  return x - Math.floor(x)
}
const eo = (t: number) => 1 - (1 - t) * (1 - t)
const clamp = (v: number, a: number, b: number) => Math.max(a, Math.min(b, v))

function center(el: Element) {
  const r = el.getBoundingClientRect()
  return { x: r.left + r.width / 2, y: r.top + r.height / 2 }
}

export interface FlightHandle { cancel: () => void }

export interface LaunchOptions {
  /** The card as it shows now: it is copied, and hidden while the copy flies. */
  card: HTMLElement
  /** Where the card lands: read every frame, since the count may move. */
  target: () => Element | null
  palette: FlightPalette
  /** Wide screens keep the card's size up to the top of the arc. */
  late: boolean
  /** A card the trail and its stars pass behind, read every frame: none of them is drawn over its words. */
  behind?: () => Element | null
  /** Called once the flight and its landing are over, or the flight was cancelled. */
  onDone?: () => void
}

/** The pop running on each count, and the one way back to the styles the count had before it. */
const pops = new WeakMap<HTMLElement, { anim: ReturnType<typeof animate>; restore: () => void }>()

/** The pop running on *el* ends now, its styles put back. */
function endPop(el: HTMLElement): void {
  const pop = pops.get(el)
  pop?.anim.stop()
  pop?.restore()
}

/**
 * The count's pop at a landing, lit in *main*. One pop per count: a landing during another's
 * pop ends that one first and puts back the styles it saved, so this pop never takes the
 * other's frame as the count's rest. When the pop ends the count gets back the colour and
 * scale it had (its own inline colour follows the theme), rather than keeping the pop's
 * last computed colour. Returns what ends this pop, and no newer one, early.
 */
export function popCount(el: HTMLElement, main: string): () => void {
  // The running pop's restore is the only writer of the count's resting styles: a new pop
  // stops it and has it put them back, and it acts once.
  endPop(el)
  const rest = getComputedStyle(el).color
  const lit = POP_STEPS.map((_, i) => (i > 0 && i < POP_STEPS.length - 1 ? main : rest))
  const inline = { color: el.style.color, transform: el.style.transform }
  const anim = animate(el, { scale: POP_STEPS.map(s => s[0]), color: lit }, {
    duration: POP_MS / 1000, times: POP_STEPS.map(s => s[1]), ease: 'easeOut',
  })
  let restored = false
  const restore = () => {
    if (restored) return
    restored = true
    if (pops.get(el)?.anim === anim) pops.delete(el)
    el.style.color = inline.color
    el.style.transform = inline.transform
  }
  pops.set(el, { anim, restore })
  // A pop stopped by a newer one has been restored already; its settle then does nothing.
  void anim.then(restore)
  return () => { if (pops.get(el)?.anim === anim) endPop(el) }
}

/** The layer over the whole window that a leaving card is drawn on. */
function windowLayer(): HTMLDivElement {
  const layer = document.createElement('div')
  layer.setAttribute('aria-hidden', 'true')
  layer.dataset.testid = 'decision-flight'
  Object.assign(layer.style, { position: 'fixed', inset: '0', pointerEvents: 'none', zIndex: '300', overflow: 'visible' })
  return layer
}

/** A picture of *card* as it shows now, where it stands (*box*), inert. */
function pictureOf(card: HTMLElement, box: DOMRect): { wrap: HTMLDivElement; copy: HTMLElement } {
  const wrap = document.createElement('div')
  wrap.dataset.testid = 'decision-flight-card'
  Object.assign(wrap.style, {
    position: 'absolute', left: `${box.left}px`, top: `${box.top}px`, width: `${box.width}px`, height: `${box.height}px`,
    transformOrigin: '50% 50%', willChange: 'transform',
  })
  const copy = card.cloneNode(true) as HTMLElement
  copy.querySelectorAll('[id]').forEach(e => e.removeAttribute('id'))
  copy.removeAttribute('id')
  copy.removeAttribute('data-testid')
  uncutCover(copy)
  emptyFrames(card, copy)
  copy.inert = true
  Object.assign(copy.style, { position: 'absolute', left: '0', top: '0', bottom: 'auto', width: `${box.width}px`, height: `${box.height}px`, transform: 'none', margin: '0', visibility: 'visible', opacity: '1' })
  wrap.appendChild(copy)
  return { wrap, copy }
}

/** The steps a way is written in for the browser to run: between two of them it goes straight, which is under half a px off. */
const STEPS = 40
const steps = (at: (u: number) => Keyframe): Keyframe[] => Array.from({ length: STEPS + 1 }, (_, i) => at(i / STEPS))
/**
 * *el*'s own way, run by the browser off the page's thread: the next card opening and the chat drawing itself
 * again at the same time do not hold it up. Null where there is no such thing (a test).
 */
const run = (el: Element | null, ms: number, at: (u: number) => Keyframe): Animation | null => el?.animate?.(steps(at), { duration: ms, fill: 'both' }) ?? null

/** Every frame, how far *way* is (0 to 1), or without one how much of *ms* has gone. Returns what ends it. */
function eachFrame(way: Animation | null, ms: number, draw: (u: number) => void): () => void {
  const t0 = performance.now()
  const step = () => {
    raf = requestAnimationFrame(step)
    draw(clamp((way ? Number(way.currentTime ?? 0) : performance.now() - t0) / ms, 0, 1))
  }
  let raf = requestAnimationFrame(step)
  return () => cancelAnimationFrame(raf)
}

const GROW = cubicBezier(...EASE_GROW)

/** A card the owner will not answer goes where it stands: it shrinks a little and fades, with no trail and no landing, as the row closes its place (at *pace* on a computer). */
export function fadeAway(card: HTMLElement, onDone?: () => void, { ms, curve }: Pick<Pace, 'ms' | 'curve'> = { ms: DECLINE_OUT_MS, curve: GROW }): FlightHandle {
  const over = standsOver(card), layer = windowLayer(), { wrap, copy } = pictureOf(card, card.getBoundingClientRect())
  layer.appendChild(wrap)
  document.body.appendChild(layer)
  card.style.visibility = 'hidden'
  let done = false
  const finish = () => {
    if (done) return
    done = true
    stop()
    layer.remove()
    onDone?.()
  }
  const way = run(wrap, ms, u => ({ transform: `scale(${(1 - (1 - DECLINE_SCALE) * curve(u)).toFixed(4)})`, opacity: leaveFades(over, curve(u)).frame }))
  run(copy.querySelector('[data-card-layer]'), ms, u => ({ opacity: leaveFades(over, curve(u)).text }))
  const stop = eachFrame(way, ms, u => { if (u >= 1) finish() })
  return { cancel: finish }
}

/** How far the trail and its stars go from the path, and the fireworks from where the card lands: up and sideways, and down. */
const TRAIL_REACH = 36
const BURST_REACH = 150
const BURST_FALL = 235
/** The part of the path that still has something on it at the landing: its trail and the last stars. */
const LEFT_AT_LANDING = 1 - SPARK_LIFE_MS / FLIGHT_MS
/** Kept beside a trail whose landing place moves, so a small move does not size the canvas again. */
const SPARE = 64

export function launchFlight({ card, target, palette: P, late, behind, onDone }: LaunchOptions): FlightHandle {
  const box = card.getBoundingClientRect()
  const view = { w: window.innerWidth, h: window.innerHeight }
  const layer = windowLayer()
  const cv = document.createElement('canvas')
  const dpr = Math.min(2, window.devicePixelRatio || 1)
  cv.style.position = 'absolute'
  layer.appendChild(cv)
  for (const [k, c] of [['--fx-main', P.main], ['--fx-neighbour', P.neighbour], ['--fx-contrast', P.contrast], ['--fx-highlight', P.highlight]] as const) {
    layer.style.setProperty(k, rgbCss(c))
  }
  // Drawn in memory, not by the graphics card: there WebKit, on a screen of two pixels to one, shows each new frame's drawing at twice its place.
  const cx = cv.getContext('2d', { willReadFrequently: true })

  const { wrap } = pictureOf(card, box)
  const glow = document.createElement('div')
  // Its look is in tray.css, in the layer's `--fx-*` colours set below.
  glow.className = 'decision-flight-glow'
  // A card's own look has its own corners.
  glow.style.borderRadius = card.style.getPropertyValue('--card-radius')
  wrap.appendChild(glow)
  layer.appendChild(wrap)

  // Read before the picture is on the page, so the page is not laid out once more for it.
  const to0 = target()
  const base = { from: { x: box.left + box.width / 2, y: box.top + box.height / 2 }, w: box.width, h: box.height, view, late }
  const f: Flight = fitFlight({ ...base, to: to0 ? center(to0) : base.from })
  document.body.appendChild(layer)
  card.style.visibility = 'hidden'
  const top = late ? arcTop(f) : TRAIL
  let t = 0
  let landed = false
  let landT = 0
  let landAt = f.to
  /** Where the card stands that the trail passes behind, as this frame read it. */
  let clear: DOMRect | undefined

  const frameAt = (u: number): FlightFrame => flightAt(f, u)

  /** The part of the window the canvas is over. */
  let on = { l: 0, t: 0, r: 0, b: 0 }
  /** The canvas over what is drawn from now on and no more: each frame of it is cleared and sent to the screen whole. */
  function cover() {
    const need = { l: Infinity, t: Infinity, r: -Infinity, b: -Infinity }
    const take = (l: number, t: number, r: number, b: number) => { need.l = Math.min(need.l, l); need.t = Math.min(need.t, t); need.r = Math.max(need.r, r); need.b = Math.max(need.b, b) }
    for (let i = 0; i <= STEPS; i++) {
      const u = i / STEPS
      if (landed && u < LEFT_AT_LANDING) continue
      const g = frameAt(u)
      take(g.x - TRAIL_REACH, g.y - TRAIL_REACH, g.x + TRAIL_REACH, g.y + TRAIL_REACH)
    }
    if (landed) take(landAt.x - BURST_REACH, landAt.y - BURST_REACH, landAt.x + BURST_REACH, landAt.y + BURST_FALL)
    // In steps of 4 px, which are whole pixels of the screen at 1.25, 1.5 and 1.75 to one too: off them it would be drawn soft.
    const down = (v: number) => Math.floor(v / 4) * 4, up = (v: number) => Math.ceil(v / 4) * 4
    const inside = (b: typeof need) => ({ l: Math.max(0, down(b.l)), t: Math.max(0, down(b.t)), r: Math.min(view.w, up(b.r)), b: Math.min(view.h, up(b.b)) })
    const n = inside(need)
    if (!landed && n.l >= on.l && n.t >= on.t && n.r <= on.r && n.b <= on.b) return
    on = landed ? n : inside({ ...need, l: need.l - SPARE, r: need.r + SPARE })
    const w = Math.max(0, on.r - on.l), h = Math.max(0, on.b - on.t)
    cv.width = w * dpr
    cv.height = h * dpr
    Object.assign(cv.style, { left: `${on.l}px`, top: `${on.t}px`, width: `${w}px`, height: `${h}px` })
  }

  function ribbon(u0: number, u1: number) {
    if (!cx || u1 - u0 < 0.004) return
    const N = 24, pts: FlightFrame[] = []
    for (let i = 0; i <= N; i++) pts.push(frameAt(u0 + ((u1 - u0) * i) / N))
    const hw = clamp(Math.min(f.w, f.h) * pts[N].scale * 0.5, 4, 30)
    cx.lineCap = 'butt'
    cx.lineJoin = 'round'
    const passes: Array<[number, string, number]> = [[1, rgbCss(P.neighbour), 0.32], [0.38, rgbCss(P.glint), 0.85]]
    for (const [wk, colour, alpha] of passes) {
      cx.globalCompositeOperation = 'lighter'
      cx.strokeStyle = colour
      for (let i = 1; i <= N; i++) {
        const k = i / N
        cx.globalAlpha = alpha * k
        cx.lineWidth = Math.max(0.5, hw * wk * k)
        cx.beginPath()
        cx.moveTo(pts[i - 1].x, pts[i - 1].y)
        cx.lineTo(pts[i].x, pts[i].y)
        cx.stroke()
      }
    }
    cx.globalCompositeOperation = 'source-over'
    cx.globalAlpha = 1
  }

  function sparkles(ageEnd: number) {
    if (!cx) return
    for (let i = 0; i < SPARKS; i++) {
      const ub = 0.12 + (0.8 * i) / SPARKS
      if (t < ub && !landed) continue
      const age = (t - ub) * FLIGHT_MS + ageEnd
      if (age < 0 || age > SPARK_LIFE_MS) continue
      const g = frameAt(ub), tt = age / 1000
      const x = g.x + (hash(i) - 0.5) * 60 * tt, y = g.y + (-20 - hash(i + 9) * 40) * tt + 160 * tt * tt
      const s = 1.5 + 2.5 * hash(i + 3)
      cx.globalAlpha = 1 - age / SPARK_LIFE_MS
      cx.fillStyle = i % 3 ? rgbCss(P.highlight) : rgbCss(P.main)
      cx.beginPath(); cx.moveTo(x, y - s * 2); cx.lineTo(x + s * 0.6, y); cx.lineTo(x, y + s * 2); cx.lineTo(x - s * 0.6, y); cx.closePath(); cx.fill()
      cx.beginPath(); cx.moveTo(x - s * 2, y); cx.lineTo(x, y + s * 0.6); cx.lineTo(x + s * 2, y); cx.lineTo(x, y - s * 0.6); cx.closePath(); cx.fill()
    }
    cx.globalAlpha = 1
  }

  /** The trail from *u0* to *u1* and its stars, *ageEnd* ms after the landing: all of it but what is behind the next card. */
  function trail(u0: number, u1: number, ageEnd: number) {
    if (!cx) return
    const r = clear
    cx.save()
    if (r && r.width > 0) {
      cx.beginPath()
      cx.rect(0, 0, view.w, view.h)
      cx.rect(r.left - 1, r.top - 1, r.width + 2, r.height + 2)
      cx.clip('evenodd')
    }
    ribbon(u0, u1)
    sparkles(ageEnd)
    cx.restore()
  }

  function burst(b: number) {
    if (!cx) return
    const T = landAt
    const tail = clamp(b * 6, 0, 1)
    trail(1 - TRAIL * (1 - tail), 1, b * BURST_MS)
    const ring = clamp(b / 0.16, 0, 1)
    if (ring < 1) {
      const R1 = 16 + 26 * eo(ring)
      const gr = cx.createRadialGradient(T.x, T.y, R1 * 0.45, T.x, T.y, R1)
      gr.addColorStop(0, rgbCss(P.glint, 0))
      gr.addColorStop(0.35, rgbCss(P.highlight, 0.9))
      gr.addColorStop(1, rgbCss(P.neighbour, 0))
      cx.globalAlpha = 0.9 * (1 - ring)
      cx.fillStyle = gr
      cx.beginPath(); cx.arc(T.x, T.y, R1, 0, 7); cx.fill()
    }
    cx.lineCap = 'round'
    const rays = clamp(b / 0.45, 0, 1)
    if (rays < 1) {
      cx.strokeStyle = rgbCss(P.glint)
      cx.lineWidth = 2
      for (let j = 0; j < 8; j++) {
        const a = ((j * 45 + 22) * Math.PI) / 180, q0 = 6 + 14 * eo(rays), q1 = q0 + (j % 2 ? 14 : 26) * (1 - rays)
        cx.globalAlpha = 1 - rays
        cx.beginPath(); cx.moveTo(T.x + Math.cos(a) * q0, T.y + Math.sin(a) * q0); cx.lineTo(T.x + Math.cos(a) * q1, T.y + Math.sin(a) * q1); cx.stroke()
      }
    }
    for (let k = 0; k < BITS; k++) {
      const a = hash(k + 40) * Math.PI * 2, sp = 90 + 160 * hash(k + 70), tt = (b * BURST_MS) / 1000 + 0.06
      cx.globalAlpha = 1 - b
      cx.fillStyle = k % 2 ? rgbCss(P.neighbour) : rgbCss(P.contrast)
      cx.beginPath(); cx.arc(T.x + Math.cos(a) * sp * tt, T.y + Math.sin(a) * sp * tt + 260 * tt * tt, 1.2 + 1.6 * hash(k + 5) * (1 - b), 0, 7); cx.fill()
    }
    cx.strokeStyle = rgbCss(P.main)
    for (const dl of [0, 0.15]) {
      const u = clamp((b - dl) / (1 - dl), 0, 1)
      if (u <= 0 || u >= 1) continue
      cx.globalAlpha = 0.7 * (1 - u)
      cx.lineWidth = 0.5 + 3 * (1 - u)
      cx.beginPath(); cx.arc(T.x, T.y, 10 + (dl ? 60 : 44) * eo(u), 0, 7); cx.stroke()
    }
    cx.globalAlpha = 1
  }

  function paint() {
    if (!cx) return
    cx.setTransform(dpr, 0, 0, dpr, -on.l * dpr, -on.t * dpr)
    cx.clearRect(on.l, on.t, on.r - on.l, on.b - on.t)
    if (!landed) trail(Math.max(0.06, t - TRAIL), t, 0)
    else burst(landT)
  }

  const place = (u: number): Keyframe => {
    const g = keepInView(f, frameAt(u))
    return { transform: `translate(${(g.x - f.from.x).toFixed(2)}px, ${(g.y - f.from.y).toFixed(2)}px) rotate(${g.rot.toFixed(2)}deg) scale(${g.scale.toFixed(4)})`, opacity: g.opacity }
  }
  const way = run(wrap, FLIGHT_MS, place)
  run(glow, FLIGHT_MS, u => ({ opacity: 0.85 * win(u, top, Math.min(1, top + 0.4)) }))
  cover()

  function frame(u: number) {
    t = u
    // All that is read of the page, before anything is written.
    const el = target(), to = el ? center(el) : f.to
    clear = behind?.()?.getBoundingClientRect()
    // The count moves with a tray that closes the card's place: the rest of the way goes to where it is now.
    if (Math.hypot(to.x - f.to.x, to.y - f.to.y) > 0.5) {
      f.to = to
      ;(way?.effect as KeyframeEffect | null | undefined)?.setKeyframes(steps(place))
      cover()
    }
    if (u >= 1) land(el)
    paint()
  }

  function land(el: Element | null) {
    landed = true
    landAt = f.to
    wrap.remove()
    cover()
    if (el instanceof HTMLElement) unpop = popCount(el, rgbCss(P.main))
    stop()
    stop = eachFrame(null, BURST_MS, b => {
      if (b >= 1) { finish(); return }
      landT = b
      clear = behind?.()?.getBoundingClientRect()
      paint()
    })
  }

  let done = false
  const finish = () => {
    if (done) return
    done = true
    stop()
    layer.remove()
    // Give the canvas's memory back now rather than when the handle is collected.
    cv.width = cv.height = 0
    onDone?.()
  }
  let unpop: (() => void) | null = null
  let stop = eachFrame(way, FLIGHT_MS, frame)
  return {
    cancel: () => {
      if (!done) unpop?.()
      finish()
    },
  }
}
