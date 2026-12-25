/**
 * The answered card's flight to the count, drawn over the whole window.
 *
 * Imperative on purpose: a picture of the card (a clone, inert and hidden from
 * assistive tech) moves along `flightPath` on Framer Motion's clock, with the glow,
 * the trail and the landing burst on one canvas, as the approved mock draws them
 * (strength 3). Nothing here decides anything: the tray says when to fly and does its
 * own landing (the count) on its own timer of the same length, so the count is right
 * even where nothing is drawn.
 */
import { animate } from 'framer-motion'
import { BURST_MS, FLIGHT_MS, POP_MS, POP_STEPS } from './constants'
import { uncutCover } from './liftShadows'
import { fitFlight, flightAt, keepInView, win, arcTop, type Flight, type FlightFrame } from './flightPath'
import { rgbCss, type FlightPalette } from './palette'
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

export function launchFlight({ card, target, palette: P, late, onDone }: LaunchOptions): FlightHandle {
  const box = card.getBoundingClientRect()
  const view = { w: window.innerWidth, h: window.innerHeight }
  const layer = document.createElement('div')
  layer.setAttribute('aria-hidden', 'true')
  layer.dataset.testid = 'decision-flight'
  Object.assign(layer.style, { position: 'fixed', inset: '0', pointerEvents: 'none', zIndex: '300', overflow: 'visible' })
  const cv = document.createElement('canvas')
  const dpr = Math.min(2, window.devicePixelRatio || 1)
  cv.width = view.w * dpr
  cv.height = view.h * dpr
  Object.assign(cv.style, { position: 'absolute', left: '0', top: '0', width: `${view.w}px`, height: `${view.h}px` })
  layer.appendChild(cv)
  for (const [k, c] of [['--fx-main', P.main], ['--fx-neighbour', P.neighbour], ['--fx-contrast', P.contrast], ['--fx-highlight', P.highlight]] as const) {
    layer.style.setProperty(k, rgbCss(c))
  }
  const cx = cv.getContext('2d')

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
  copy.inert = true
  Object.assign(copy.style, { position: 'absolute', left: '0', top: '0', bottom: 'auto', width: `${box.width}px`, height: `${box.height}px`, transform: 'none', margin: '0', visibility: 'visible', opacity: '1' })
  wrap.appendChild(copy)
  const glow = document.createElement('div')
  // Its look is in tray.css, in the layer's `--fx-*` colours set below.
  glow.className = 'decision-flight-glow'
  wrap.appendChild(glow)
  layer.appendChild(wrap)
  document.body.appendChild(layer)
  card.style.visibility = 'hidden'

  const to0 = target()
  const base = { from: { x: box.left + box.width / 2, y: box.top + box.height / 2 }, w: box.width, h: box.height, view, late }
  const f: Flight = fitFlight({ ...base, to: to0 ? center(to0) : base.from })
  const top = late ? arcTop(f) : TRAIL
  let t = 0
  let landed = false
  let landT = 0
  let landAt = f.to

  const path = (u: number): FlightFrame => flightAt(f, u)

  function ribbon(u0: number, u1: number) {
    if (!cx || u1 - u0 < 0.004) return
    const N = 24, pts: FlightFrame[] = []
    for (let i = 0; i <= N; i++) pts.push(path(u0 + ((u1 - u0) * i) / N))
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
      const g = path(ub), tt = age / 1000
      const x = g.x + (hash(i) - 0.5) * 60 * tt, y = g.y + (-20 - hash(i + 9) * 40) * tt + 160 * tt * tt
      const s = 1.5 + 2.5 * hash(i + 3)
      cx.globalAlpha = 1 - age / SPARK_LIFE_MS
      cx.fillStyle = i % 3 ? rgbCss(P.highlight) : rgbCss(P.main)
      cx.beginPath(); cx.moveTo(x, y - s * 2); cx.lineTo(x + s * 0.6, y); cx.lineTo(x, y + s * 2); cx.lineTo(x - s * 0.6, y); cx.closePath(); cx.fill()
      cx.beginPath(); cx.moveTo(x - s * 2, y); cx.lineTo(x, y + s * 0.6); cx.lineTo(x + s * 2, y); cx.lineTo(x, y - s * 0.6); cx.closePath(); cx.fill()
    }
    cx.globalAlpha = 1
  }

  function burst(b: number) {
    if (!cx) return
    const T = landAt
    const tail = clamp(b * 6, 0, 1)
    if (tail < 1) ribbon(1 - TRAIL * (1 - tail), 1)
    sparkles(b * BURST_MS)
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
    cx.setTransform(dpr, 0, 0, dpr, 0, 0)
    cx.clearRect(0, 0, view.w, view.h)
    if (!landed) { ribbon(Math.max(0.06, t - TRAIL), t); sparkles(0) } else burst(landT)
  }

  function frame(u: number) {
    t = u
    const el = target()
    if (el) f.to = center(el)
    const g = keepInView(f, path(u))
    wrap.style.transform = `translate(${(g.x - f.from.x).toFixed(2)}px, ${(g.y - f.from.y).toFixed(2)}px) rotate(${g.rot.toFixed(2)}deg) scale(${g.scale.toFixed(4)})`
    wrap.style.opacity = g.opacity < 1 ? g.opacity.toFixed(3) : ''
    glow.style.opacity = (0.85 * win(u, top, Math.min(1, top + 0.4))).toFixed(3)
    paint()
  }

  let done = false
  const finish = () => {
    if (done) return
    done = true
    flight.stop()
    burstAnim?.stop()
    layer.remove()
    // Give the canvas's memory back now rather than when the handle is collected.
    cv.width = cv.height = 0
    onDone?.()
  }
  let burstAnim: ReturnType<typeof animate> | null = null
  let unpop: (() => void) | null = null
  const flight = animate(0, 1, { duration: FLIGHT_MS / 1000, ease: 'linear', onUpdate: frame })
  void flight.then(() => {
    if (done) return
    landed = true
    landAt = f.to
    wrap.remove()
    const el = target()
    if (el instanceof HTMLElement) unpop = popCount(el, rgbCss(P.main))
    burstAnim = animate(0, 1, { duration: BURST_MS / 1000, ease: 'linear', onUpdate: b => { landT = b; paint() } })
    void burstAnim.then(finish)
  })
  return {
    cancel: () => {
      if (!done) unpop?.()
      finish()
    },
  }
}
